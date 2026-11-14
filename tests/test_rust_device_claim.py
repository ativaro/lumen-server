import os
"""A paired executor receives only the selected, still-authorized source context."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_rust_api import auth
from test_rust_api import rust_server as rust_server
from test_rust_document_read import environment as environment
from test_rust_document_read import reader as reader
from test_rust_document_read import ready as ready
from test_rust_task_create import body

from server import context
from server.db import connection
from server.files import immutable_file


def destination(owner):
    device = owner.post("/api/devices", json={"name": "Native context receiver"}).json()
    return device, {"Authorization": "Bearer " + device["token"]}


def test_native_claim_is_single_winner_with_selected_note_and_file(reader):
    native, _, _, data = reader
    owner, user = data["owner"], data["user"]
    device, headers = destination(owner)
    note = owner.post(
        "/api/documents", json={"title": "Selected note", "body": "Only this note", "ai_allowed": True}
    ).json()
    file = immutable_file(uuid4(), user["data_owner"], user, "selected.txt", b"Only this file.", "text/plain")
    refs = [
        {"kind": "note", "id": note["id"], "revision": note["revision"]},
        {"kind": "file", "id": str(file["id"]), "revision": file["version"]},
    ]
    response = owner.post("/api/tasks", json=body(target=device["id"], attachments=refs))
    response.raise_for_status()
    task = response.json()
    with connection(user["id"]) as db:
        expected = context.text(db, task["attachments"], destination=user["data_owner"])
    path = "/bridge/tasks/" + task["id"] + "/claim"
    payload = {k: task[k] for k in ("generation", "revision")}
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(
            pool.map(lambda _: native.post(path, headers=headers, json=payload, timeout=20), range(2))
        )
    assert sorted(r.status_code for r in replies) == [200, 409], [(r.status_code, r.text) for r in replies]
    claim = next(r.json() for r in replies if r.status_code == 200)
    assert claim["context"] == expected
    assert claim["generation"] == 1 and claim["revision"] == task["revision"] + 1
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "device_running"


@pytest.mark.parametrize("mode", ["reference", "copy"])
def test_native_claim_rechecks_reference_but_retains_copy(reader, mode):
    native, _, _, data = reader
    owner = data["owner"]
    device, headers = destination(owner)
    note = owner.post(
        "/api/documents", json={"title": "Selected", "body": "Retained text", "ai_allowed": True}
    ).json()
    created = owner.post(
        "/api/tasks",
        json=body(
            target=device["id"],
            attachments=[{"kind": "note", "id": note["id"], "revision": note["revision"], "mode": mode}],
        ),
    )
    created.raise_for_status()
    task = created.json()
    owner.patch("/api/documents/" + note["id"], json={**note, "ai_allowed": False}).raise_for_status()
    response = native.post(
        "/bridge/tasks/" + task["id"] + "/claim",
        headers=headers,
        json={k: task[k] for k in ("generation", "revision")},
    )
    assert response.status_code == (403 if mode == "reference" else 200), response.text
    if mode == "copy":
        assert "Retained text" in response.json()["context"]


def test_native_claim_rejects_expired_request_without_changing_state(reader):
    native, _, _, data = reader
    owner = data["owner"]
    device, headers = destination(owner)
    task = owner.post("/api/tasks", json=body(target=device["id"])).json()
    with connection() as db:
        db.execute("UPDATE tasks SET expires=now()-interval '1 second' WHERE id=%s", (task["id"],))
    response = native.post(
        "/bridge/tasks/" + task["id"] + "/claim",
        headers=headers,
        json={k: task[k] for k in ("generation", "revision")},
    )
    assert response.status_code == 410, response.text
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "waiting_device"


def test_native_round_trip_keeps_old_artifacts_and_rejects_old_executor(reader):
    from test_rust_handoffs import transfer

    native, _, _, data = reader
    owner = data["owner"]
    device, headers = destination(owner)
    task = owner.post("/api/tasks", json=body(target=device["id"])).json()
    path = "/bridge/tasks/" + task["id"]
    claim = native.post(
        path + "/claim", headers=headers, json={k: task[k] for k in ("generation", "revision")}
    )
    claim.raise_for_status()
    first = {k: claim.json()[k] for k in ("generation", "revision")}
    response = native.post(
        path + "/complete", headers=headers, json={**first, "result": "First immutable result"}
    )
    response.raise_for_status()
    task = owner.get("/api/tasks/" + task["id"]).json()
    first_file = task["artifact_id"]
    handoff = native.post(
        "/api/tasks/" + task["id"] + "/handoff", headers=auth(owner), json=transfer(task, "server")
    )
    handoff.raise_for_status()
    assert (
        native.post(path + "/complete", headers=headers, json={**first, "result": "Late result"}).status_code
        == 409
    )
    with connection() as db:
        db.execute("UPDATE tasks SET state='paused' WHERE id=%s", (task["id"],))
    task = owner.get("/api/tasks/" + task["id"]).json()
    native.post(
        "/api/tasks/" + task["id"] + "/handoff", headers=auth(owner), json=transfer(task, device["id"])
    ).raise_for_status()
    task = owner.get("/api/tasks/" + task["id"]).json()
    claim = native.post(
        path + "/claim", headers=headers, json={k: task[k] for k in ("generation", "revision")}
    )
    claim.raise_for_status()
    third = {k: claim.json()[k] for k in ("generation", "revision")}
    assert third["generation"] == 3
    native.post(
        path + "/complete", headers=headers, json={**third, "result": "Third generation"}
    ).raise_for_status()
    final = owner.get("/api/tasks/" + task["id"]).json()
    assert final["artifact_id"] != first_file
    for identity, text in [
        (first_file, "First immutable result"),
        (final["artifact_id"], "Third generation"),
    ]:
        response = native.get("/api/files/" + identity + "/content", headers=auth(owner))
        assert response.status_code == 200, response.text
        assert response.content == text.encode()


def test_native_claim_releases_device_lock_during_file_read(ready, monkeypatch, request, tmp_path):
    import sys
    import time
    from pathlib import Path

    owner, user = ready["owner"], ready["user"]
    device, headers = destination(owner)
    file = immutable_file(
        uuid4(), user["data_owner"], user, "Delayed claim.txt", b"Private selected content.", "text/plain"
    )
    task = owner.post(
        "/api/tasks",
        json=body(
            target=device["id"],
            attachments=[{"kind": "file", "id": str(file["id"]), "revision": file["version"]}],
        ),
    ).json()
    entered, release = tmp_path / "entered", tmp_path / "release"
    original = Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py"
    barrier = tmp_path / "barrier.py"
    barrier.write_text(
        "import os,runpy,time\nfrom pathlib import Path\nassert not any(k.startswith('LUMEN_') for k in os.environ)\n"
        + f"Path({str(entered)!r}).touch()\nwhile not Path({str(release)!r}).exists():time.sleep(.01)\nrunpy.run_path({str(original)!r},run_name='__main__')\n"
    )
    monkeypatch.setenv("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python"))
    monkeypatch.setenv("LUMEN_READER_WORKER", str(barrier))
    native = request.getfixturevalue("rust_server")
    # Pairing already started the native owner; it reads its document reader at start.
    native.rust_env.update(LUMEN_READER_PYTHON=os.environ["LUMEN_READER_PYTHON"], LUMEN_READER_WORKER=str(barrier))
    native.rust_restart()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            native.post,
            "/bridge/tasks/" + task["id"] + "/claim",
            headers=headers,
            json={k: task[k] for k in ("generation", "revision")},
            timeout=20,
        )
        try:
            deadline = time.monotonic() + 5
            while not entered.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert entered.exists(), "Native decoder did not run"
            owner.delete("/api/devices/" + device["id"]).raise_for_status()
        finally:
            release.touch()
        response = pending.result(timeout=10)
    assert response.status_code == 401, response.text
    assert "Private selected content" not in response.text
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "waiting_device"
