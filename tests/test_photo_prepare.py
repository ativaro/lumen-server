from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
import pytest

from legacy_photo_fixtures import revoke, shared_library
from test_auth import account
from test_photo_import import scan, source, start as start_import
from test_photos import png, start, upload
from server.db import connection
from server.worker import execute


@pytest.fixture
def processor_available(monkeypatch):
    monkeypatch.setattr("server.photos.ready", lambda: True)


def prepare(client, photo, **body):
    return client.post(
        "/api/photos/" + photo["id"] + "/prepare",
        json={"revision": photo["revision"], **body},
    )


def preview_tasks(photo):
    with connection() as db:
        return db.execute(
            "SELECT * FROM tasks WHERE media_file=%s AND kind='photo_process' ORDER BY created,id",
            (photo["id"],),
        ).fetchall()


def test_prepare_creates_real_previews_once_and_preserves_original(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = upload(client, user["workspace_id"])
    assert not client.get("/api/photos/" + photo["id"]).json()["ready"]
    assert preview_tasks(photo) == []
    response = prepare(client, photo)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ready"] is False and set(result["task"]) == {"id", "state", "error"}
    assert result["task"]["state"] == "queued"
    assert prepare(client, photo).json() == result
    execute(result["task"]["id"])
    assert prepare(client, photo).json() == {"ready": True, "task": None}
    for kind in ("thumbnail", "preview"):
        image = client.get("/api/photos/" + photo["id"] + "/" + kind)
        assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
        assert image.content.startswith(b"\xff\xd8")
        (tmp_path / (kind + ".jpg")).write_bytes(image.content)
    original = client.get("/api/files/" + photo["id"] + "/content").content
    assert original == png()
    (tmp_path / "original.png").write_bytes(original)
    assert len(preview_tasks(photo)) == 1
    with connection() as db:
        assert db.execute(
            "SELECT count(*) AS n FROM files WHERE saved_from=%s AND purpose='photo_preview'",
            (photo["id"],),
        ).fetchone()["n"] == 2
        assert not db.execute(
            "SELECT 1 FROM tasks WHERE workspace_id=%s AND kind IN ('photo_analyze','photo_ocr','photo_edit')",
            (user["workspace_id"],),
        ).fetchone()
    again = start(client, photo)
    assert again.status_code == 200 and again.json()["id"] != result["task"]["id"]


@pytest.mark.parametrize("state", ["queued", "running", "paused", "pause_requested", "failed", "cancelled", "interrupted", "completed"])
def test_prepare_never_restarts_an_existing_attempt(monkeypatch, tmp_path, processor_available, state):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = upload(client, user["workspace_id"])
    task = start(client, photo).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state=%s,error='Existing attempt' WHERE id=%s", (state, task["id"]))
    for _ in range(2):
        response = prepare(client, photo)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "ready": False,
            "task": {"id": task["id"], "state": state, "error": "Existing attempt"},
        }
    assert len(preview_tasks(photo)) == 1


@pytest.mark.parametrize("manual", [False, True])
def test_prepare_and_manual_requests_share_one_active_task(monkeypatch, tmp_path, processor_available, manual):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    editor, person = account()
    shared_library(owner, person, personal=True)
    with connection() as db:
        db.execute("UPDATE memberships SET role='editor' WHERE workspace_id=%s AND user_id=%s", (user["workspace_id"], person["id"]))
    photo = upload(owner, user["workspace_id"])
    barrier = Barrier(2)

    def request(client, use_manual):
        barrier.wait(timeout=5)
        response = start(client, photo) if use_manual else prepare(client, photo)
        assert response.status_code == 200, response.text
        return response.json()["id"] if use_manual else response.json()["task"]["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request, owner, False)
        second = pool.submit(request, editor, manual)
        assert first.result(timeout=10) == second.result(timeout=10)
    assert len(preview_tasks(photo)) == 1


def test_active_import_owns_its_original_previews(source, monkeypatch):
    from server import photo_jobs

    client, _, _, _ = source
    manifest = scan(source)
    task = start_import(client, manifest)
    real_process = photo_jobs.process
    checked = []

    def overlapping(current, check, progress):
        photo = client.get("/api/photos/" + str(current["media_file"])).json()
        response = prepare(client, photo)
        assert response.status_code == 200, response.text
        assert response.json()["task"]["id"] == task["id"]
        manual = start(client, photo)
        assert manual.status_code == 200 and manual.json()["id"] == task["id"]
        assert preview_tasks(photo) == []
        checked.append(photo["id"])
        return real_process(current, check, progress)

    monkeypatch.setattr(photo_jobs, "process", overlapping)
    execute(task["id"])
    done = client.get("/api/tasks/" + task["id"]).json()
    assert done["state"] == "completed", done
    assert len(checked) == 2
    assert all(client.get("/api/photos/" + identity).json()["ready"] for identity in checked)


@pytest.mark.parametrize("kind", ["photo_analyze", "photo_ocr"])
def test_prepare_and_manual_reuse_other_original_preview_producers(monkeypatch, tmp_path, processor_available, kind):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = upload(client, user["workspace_id"])
    task = start(client, photo).json()
    with connection() as db:
        db.execute("UPDATE tasks SET kind=%s WHERE id=%s", (kind, task["id"]))
    assert prepare(client, photo).json()["task"]["id"] == task["id"]
    assert start(client, photo).json()["id"] == task["id"]


def test_prepare_checks_revision_scope_and_revocation(monkeypatch, tmp_path, processor_available):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    reader, person = account()
    photo = upload(owner, user["workspace_id"])
    assert prepare(reader, photo).status_code == 404
    shared_library(owner, person, personal=True)
    assert prepare(reader, photo).status_code == 403
    with connection() as db:
        db.execute("UPDATE memberships SET role='editor' WHERE workspace_id=%s AND user_id=%s", (user["workspace_id"], person["id"]))
        db.execute("UPDATE files SET revision=revision+1 WHERE id=%s", (photo["id"],))
    assert prepare(owner, photo).status_code == 409
    photo = owner.get("/api/photos/" + photo["id"]).json()
    revoke(user["workspace_id"], person)
    assert prepare(reader, photo).status_code == 404
    with connection() as db:
        db.execute("UPDATE files SET folder_id=NULL WHERE id=%s", (photo["id"],))
    assert prepare(owner, photo).status_code == 404
    assert preview_tasks(photo) == []


def test_prepare_keeps_central_task_budget(monkeypatch, tmp_path, processor_available):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = upload(client, user["workspace_id"])
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "0")
    assert prepare(client, photo).status_code == 429
    assert preview_tasks(photo) == []
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "20")
    assert prepare(client, photo).status_code == 200


def test_manual_replay_and_conflicting_request_keep_their_original_contract(monkeypatch, tmp_path, processor_available):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = upload(client, user["workspace_id"])
    request = {"request_id": str(uuid4())}
    route = "/api/photos/" + photo["id"] + "/process"
    first = client.post(route, json=request).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (first["id"],))
    assert start(client, photo).json()["id"] != first["id"]
    assert client.post(route, json=request).json()["id"] == first["id"]
    other = upload(client, user["workspace_id"], "Other.png")
    assert start(client, other).status_code == 200
    assert client.post("/api/photos/" + other["id"] + "/process", json=request).status_code == 409


def test_prepare_revalidates_the_locked_storage_boundary(monkeypatch, tmp_path, processor_available):
    from server import photos

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    photo = upload(client, user["workspace_id"])
    original = photos.original

    def stale_boundary(identity, user, workspace=None):
        return {**original(identity, user, workspace), "workspace_id": uuid4()}

    monkeypatch.setattr(photos, "original", stale_boundary)
    assert prepare(client, photo).status_code == 404
    assert start(client, photo).status_code == 404
    assert preview_tasks(photo) == []
