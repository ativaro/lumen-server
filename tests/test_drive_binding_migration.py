"""Real RLS and transactional coverage for old desktop binding conversion."""

import hashlib
import pytest
from uuid import uuid4, UUID
from test_auth import account
from test_project_sync import paired
from server.db import connection

BASE = "/bridge/drive/migrations"


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "objects"))
    owner, user = account()
    client, device = paired(owner, ["drive"])
    file = ok(
        client.post(
            "/bridge/drive/upload",
            data=dict(request_id=str(uuid4()), sha256=hashlib.sha256(b"original").hexdigest()),
            files={"file": ("original.txt", b"original", "text/plain")},
        )
    )
    return owner, user, client, device, file


def plan(user, file, **extra):
    return dict(
        binding_fingerprint="a" * 64,
        legacy_target=str(user["workspace_id"]),
        folder=str(uuid4()),
        new_name="Converted",
        files=[file["id"]],
        folders=[],
        uploads=[],
        **extra,
    )


def preview(client, body):
    return ok(client.post(BASE + "/preview", json=body))


def apply(client, body, view, identity=None):
    return client.post(
        BASE + "/" + (identity or str(uuid4())), json=dict(plan=body, fingerprint=view["fingerprint"])
    )


def upload_body(user, payload=b"queued", **extra):
    return dict(
        workspace=str(user["workspace_id"]),
        name="queued.txt",
        size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
        **extra,
    )


def test_move_receipt_cancel_rights_and_revisions(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    folder = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Nested")))
    nested = ok(
        client.post(
            "/bridge/drive/upload",
            data=dict(
                folder=folder["id"], request_id=str(uuid4()), sha256=hashlib.sha256(b"nested").hexdigest()
            ),
            files={"file": ("nested.txt", b"nested", "text/plain")},
        )
    )
    body = plan(user, file)
    body["folders"] = [folder["id"]]
    view = preview(client, body)
    assert len(view["files"]) == 2
    identity = str(uuid4())
    result = ok(apply(client, body, view, identity))
    assert ok(apply(client, body, view, identity)) == result
    assert ok(client.get(BASE + "/" + identity)) == result
    assert ok(client.delete(BASE + "/" + identity)) == result
    assert result["files"][0]["id"] == file["id"] and result["files"][0]["family"] == file["family"]
    assert client.get("/bridge/drive/files/" + file["id"] + "/content").content == b"original"
    with connection() as db:
        assert (
            db.execute("SELECT workspace_id FROM files WHERE id=%s", (file["id"],)).fetchone()["workspace_id"]
            == user["workspace_id"]
        )
        assert db.execute("SELECT parent_id FROM file_folders WHERE id=%s", (folder["id"],)).fetchone()[
            "parent_id"
        ] == UUID(body["folder"])
        assert (
            db.execute("SELECT revision FROM files WHERE id=%s", (nested["id"],)).fetchone()["revision"]
            == nested["revision"]
        )
    cancelled = str(uuid4())
    assert ok(client.delete(BASE + "/" + cancelled)) == {"cancelled": True}
    assert apply(client, body, view, cancelled).status_code == 409
    stranger, _ = paired(account()[0], ["drive"])
    assert stranger.get(BASE + "/" + identity).status_code == 404
    assert stranger.delete(BASE + "/" + identity).status_code == 409
    assert apply(client, {**body, "binding_fingerprint": "b" * 64}, view, identity).status_code == 409
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert client.get(BASE + "/" + identity).status_code in (401, 403)


def test_pending_real_rls_late_begin_multipart_and_replay(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    request = str(uuid4())
    original = upload_body(user)
    body = plan(user, file)
    body["uploads"] = [dict(request_id=request, body=original)]
    view = preview(client, body)
    assert view["uploads"][0]["state"] == "not_started"
    result = ok(apply(client, body, view))
    item = result["uploads"][0]
    # A delayed original begin AFTER apply must not reserve the old body.
    assert client.post("/bridge/drive/uploads/" + request, json=original).status_code == 409
    with connection() as db:
        assert not db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (item["id"],)).fetchone()
    assert (
        client.post(
            "/bridge/drive/upload",
            data=dict(workspace=str(user["workspace_id"]), request_id=request, sha256=original["sha256"]),
            files={"file": ("queued.txt", b"queued", "text/plain")},
        ).status_code
        == 409
    )
    session = ok(client.post("/bridge/drive/uploads/" + request, json=item["next_body"]))
    assert session["id"] == item["id"]
    ok(client.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    assert saved["folder_id"] == body["folder"]
    assert ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["id"] == saved["id"]


def test_pending_upload_completion_and_lost_original_reply(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    request = str(uuid4())
    original = upload_body(user)
    session = ok(client.post("/bridge/drive/uploads/" + request, json=original))
    body = plan(user, file)
    body["uploads"] = [dict(request_id=request, body=original)]
    view = preview(client, body)
    assert not view["ready"]
    assert apply(client, body, view).status_code == 409
    ok(client.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    completed = preview(client, body)
    assert completed["uploads"][0]["state"] == "completed"
    assert apply(client, body, view).status_code == 409
    result = ok(apply(client, body, completed))
    assert {r["id"] for r in result["files"]} == {saved["id"], file["id"]}
    # Original immutable body still replays its original receipt after the move.
    assert ok(client.post("/bridge/drive/uploads/" + request, json=original))["completed"]
    assert ok(client.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["id"] == saved["id"]


def test_destination_trash_after_preview_and_at_lock(isolated_database, monkeypatch, tmp_path):
    from server import drive_binding_migration as migration

    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    folder = ok(client.post("/bridge/drive/folders", json=dict(id=str(uuid4()), name="Target")))
    body = plan(user, file)
    body.update(folder=folder["id"], new_name=None)
    view = preview(client, body)
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    waiting = Event()
    real_connection = migration.connection

    class Observed:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock(hashtextextended(%s,0))" in sql:
                waiting.set()
            return self.db.execute(sql, params)

    @contextmanager
    def observed(user_id=None):
        with real_connection(user_id) as db:
            yield Observed(db)

    monkeypatch.setattr(migration, "connection", observed)
    with ThreadPoolExecutor() as pool:
        with connection() as concurrent:
            concurrent.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(user["workspace_id"]),)
            )
            future = pool.submit(apply, client, body, view)
            assert waiting.wait(3)
            concurrent.execute(
                "UPDATE file_folders SET trashed=true,revision=revision+1 WHERE id=%s", (folder["id"],)
            )
        assert future.result(timeout=5).status_code == 404
    with connection() as db:
        assert (
            db.execute("SELECT folder_id FROM files WHERE id=%s", (file["id"],)).fetchone()["folder_id"]
            is None
        )


def test_second_device_adopts_same_ids_and_rebases_only_proven_move(isolated_database, monkeypatch, tmp_path):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, _ = paired(owner, ["drive"])
    body = plan(user, file)
    ok(apply(a, body, preview(a, body)))
    adopted = {
        **body,
        "new_name": None,
        "adopt": True,
        "uploads": [
            dict(
                request_id=str(uuid4()),
                body=upload_body(user, replaces=file["id"], revision=file["revision"]),
            )
        ],
    }
    view = preview(b, adopted)
    assert view["adopt"] and view["uploads"][0]["replacement_revision"] == file["revision"] + 1
    result = ok(apply(b, adopted, view))
    assert result["files"] == [] and result["folders"] == []
    assert result["uploads"][0]["next_body"]["revision"] == file["revision"] + 1
    with connection() as db:
        db.execute("UPDATE files SET revision=revision+1 WHERE id=%s", (file["id"],))
    assert b.post(BASE + "/preview", json=adopted).status_code == 409


def test_stale_preview_and_wrong_acl_empty_target(isolated_database, monkeypatch, tmp_path):
    owner, user, client, device, file = setup(monkeypatch, tmp_path)
    body = plan(user, file)
    view = preview(client, body)
    with connection() as db:
        db.execute("UPDATE files SET revision=revision+1 WHERE id=%s", (file["id"],))
    assert apply(client, body, view).status_code == 409
    other, person = account()
    folder = ok(other.post("/api/file-folders", json=dict(id=str(uuid4()), name="Other")))
    with connection() as db:
        db.execute(
            "INSERT INTO memberships(workspace_id,user_id,role) VALUES(%s,%s,'editor')",
            (person["workspace_id"], user["id"]),
        )
    body.update(folder=folder["id"], new_name=None)
    assert client.post(BASE + "/preview", json=body).status_code == 409


def test_shared_acl_and_all_versions_keep_original_identity(isolated_database, monkeypatch, tmp_path):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    member, person = account()
    b, _ = paired(member, ["drive"])
    with connection() as db:
        db.execute(
            "INSERT INTO memberships(workspace_id,user_id,role) VALUES(%s,%s,'reader')",
            (user["workspace_id"], person["id"]),
        )
    body = plan(user, file)
    assert b.post(BASE + "/preview", json=body).status_code == 403
    newer = ok(
        a.post(
            "/bridge/drive/upload",
            data=dict(
                replaces=file["id"],
                revision=file["revision"],
                request_id=str(uuid4()),
                sha256=hashlib.sha256(b"newer").hexdigest(),
            ),
            files={"file": ("original.txt", b"newer", "text/plain")},
        )
    )
    body["files"] = [newer["id"]]
    with connection() as db:
        db.execute(
            "UPDATE memberships SET role='editor' WHERE workspace_id=%s AND user_id=%s",
            (user["workspace_id"], person["id"]),
        )
        versions = db.execute(
            "SELECT id,sha256,workspace_id,family FROM files WHERE family=%s ORDER BY id", (file["family"],)
        ).fetchall()
    view = preview(b, body)
    with connection() as db:
        db.execute(
            "UPDATE memberships SET role='reader' WHERE workspace_id=%s AND user_id=%s",
            (user["workspace_id"], person["id"]),
        )
    assert apply(b, body, view).status_code == 403
    with connection() as db:
        db.execute(
            "UPDATE memberships SET role='editor' WHERE workspace_id=%s AND user_id=%s",
            (user["workspace_id"], person["id"]),
        )
    ok(apply(b, body, preview(b, body)))
    with connection() as db:
        after = db.execute(
            "SELECT id,sha256,workspace_id,family FROM files WHERE family=%s ORDER BY id", (file["family"],)
        ).fetchall()
        assert after == versions
        assert {
            r["folder_id"]
            for r in db.execute("SELECT folder_id FROM files WHERE family=%s", (file["family"],)).fetchall()
        } == {UUID(body["folder"])}
        assert (
            db.execute("SELECT workspace_id FROM file_folders WHERE id=%s", (body["folder"],)).fetchone()[
                "workspace_id"
            ]
            == user["workspace_id"]
        )
    assert a.get("/bridge/drive/files/" + file["id"] + "/content").content == b"original"
    assert b.get("/bridge/drive/files/" + newer["id"] + "/content").content == b"newer"


def test_started_other_device_upload_blocks_move_and_original_finishes(
    isolated_database, monkeypatch, tmp_path
):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, _ = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    original = upload_body(user, replaces=file["id"], revision=file["revision"])
    original["name"] = file["name"]
    request = str(uuid4())
    session = ok(b.post("/bridge/drive/uploads/" + request, json=original))
    assert apply(a, body, view).status_code == 409
    with connection() as db:
        unchanged = db.execute("SELECT folder_id,revision FROM files WHERE id=%s", (file["id"],)).fetchone()
        assert unchanged["folder_id"] is None and unchanged["revision"] == file["revision"]
    ok(b.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    assert saved["id"] == session["id"] and saved["family"] == file["family"]
    # A refreshes the current family version and requests fresh consent.
    body["files"] = [saved["id"]]
    ok(apply(a, body, preview(a, body)))
    assert ok(b.post("/bridge/drive/uploads/" + request, json=original))["completed"]
    assert ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["id"] == saved["id"]
    adopted = {**body, "new_name": None, "adopt": True, "uploads": [dict(request_id=request, body=original)]}
    assert preview(b, adopted)["uploads"][0]["state"] == "completed"
    ok(apply(b, adopted, preview(b, adopted)))


@pytest.mark.parametrize("replacement", [True, False])
def test_begin_waiting_on_move_lock_rejects_stale_original_without_session(
    isolated_database, monkeypatch, tmp_path, replacement
):
    from server import drive_binding_migration as migration, drive_uploads
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from threading import Event

    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, second = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    original = upload_body(
        user, **(dict(replaces=file["id"], revision=file["revision"]) if replacement else {})
    )
    if replacement:
        original["name"] = file["name"]
    request = str(uuid4())
    locked = Event()
    begin_waiting = Event()
    release = Event()
    real_inspect = migration.inspect

    def pause_after_inspect(db, body, user):
        result = real_inspect(db, body, user)
        locked.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(migration, "inspect", pause_after_inspect)
    real_connection = drive_uploads.connection

    class Observed:
        def __init__(self, db):
            self.db = db

        def execute(self, sql, params=None):
            if "pg_advisory_xact_lock(hashtextextended(%s,0))" in sql:
                begin_waiting.set()
            return self.db.execute(sql, params)

    @contextmanager
    def observed(user_id=None):
        with real_connection(user_id) as db:
            yield Observed(db)

    monkeypatch.setattr(drive_uploads, "connection", observed)
    with ThreadPoolExecutor() as pool:
        moved = pool.submit(apply, a, body, view)
        assert locked.wait(3)
        begun = pool.submit(b.post, "/bridge/drive/uploads/" + request, json=original)
        assert begin_waiting.wait(3)
        release.set()
        assert moved.result(timeout=5).status_code == 200
        assert begun.result(timeout=5).status_code == 409
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM drive_uploads WHERE device_id=%s AND metadata->>'request_id'=%s",
            (second["id"], request),
        ).fetchone()

    adopted = {**body, "new_name": None, "adopt": True, "uploads": [dict(request_id=request, body=original)]}
    proposal = preview(b, adopted)
    result = ok(apply(b, adopted, proposal))
    approved = result["uploads"][0]
    session = ok(b.post("/bridge/drive/uploads/" + request, json=approved["next_body"]))
    assert session["id"] == approved["id"]
    ok(b.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    saved = ok(b.post("/bridge/drive/uploads/" + session["id"] + "/finish"))
    assert saved["folder_id"] == body["folder"]
    assert ok(b.post("/bridge/drive/uploads/" + request, json=approved["next_body"]))["completed"]


def test_legacy_root_guard_preserves_receipts_and_normal_account_upload(
    isolated_database, monkeypatch, tmp_path
):
    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    request = str(uuid4())
    legacy = dict(
        workspace=str(user["workspace_id"]), request_id=request, sha256=hashlib.sha256(b"old").hexdigest()
    )
    prior = ok(
        a.post("/bridge/drive/upload", data=legacy, files={"file": ("receipt.txt", b"old", "text/plain")})
    )
    body = plan(user, file)
    body["files"].append(prior["id"])
    ok(apply(a, body, preview(a, body)))
    assert (
        ok(
            a.post("/bridge/drive/upload", data=legacy, files={"file": ("receipt.txt", b"old", "text/plain")})
        )["id"]
        == prior["id"]
    )
    assert (
        a.post(
            "/bridge/drive/upload",
            data={**legacy, "request_id": str(uuid4())},
            files={"file": ("new.txt", b"old", "text/plain")},
        ).status_code
        == 409
    )
    normal = ok(
        a.post(
            "/bridge/drive/upload",
            data=dict(request_id=str(uuid4()), sha256=legacy["sha256"]),
            files={"file": ("normal.txt", b"old", "text/plain")},
        )
    )
    assert normal["folder_id"] is None
    resumable = upload_body(user)
    resumable.pop("workspace")
    session = ok(a.post("/bridge/drive/uploads/" + str(uuid4()), json=resumable))
    ok(a.put("/bridge/drive/uploads/" + session["id"], params={"offset": 0}, content=b"queued"))
    assert ok(a.post("/bridge/drive/uploads/" + session["id"] + "/finish"))["folder_id"] is None


def test_multipart_legacy_root_rechecks_after_object_put(isolated_database, monkeypatch, tmp_path):
    from server import files
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    owner, user, a, device, file = setup(monkeypatch, tmp_path)
    b, _ = paired(owner, ["drive"])
    body = plan(user, file)
    view = preview(a, body)
    uploaded = Event()
    release = Event()
    real = files.Objects.put

    def paused_put(store, *args, **kwargs):
        result = real(store, *args, **kwargs)
        uploaded.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(files.Objects, "put", paused_put)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(
            b.post,
            "/bridge/drive/upload",
            data=dict(
                workspace=str(user["workspace_id"]),
                request_id=str(uuid4()),
                sha256=hashlib.sha256(b"late").hexdigest(),
            ),
            files={"file": ("late.txt", b"late", "text/plain")},
        )
        assert uploaded.wait(3)
        try:
            ok(apply(a, body, view))
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 409
    assert len(a.get("/bridge/drive/inventory").json()["items"]) == 1
