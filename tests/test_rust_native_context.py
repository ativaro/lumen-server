"""Paired context files and task receipts use the same immutable user boundary."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4, uuid5

import pytest

from database import connection
from test_rust_provider_models import runtime as runtime
from test_auth import account
from test_rust_api import rust_server as rust_server


def setup(capabilities):
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Native context", "capabilities": capabilities}).json()
    return owner, user, device, {"Authorization": "Bearer " + device["token"]}


def test_native_context_file_receipt_and_task_roundtrip(rust_server):
    owner, user, device, headers = setup(["tasks", "artifacts"])
    request = str(uuid4())
    path = "/bridge/context-files/" + request
    body = {"name": "Résumé.txt", "text": "Selected content 世界"}
    answer = rust_server.post(path, headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    row = answer.json()
    assert row["id"] == str(uuid5(user["id"], "context-file:" + request))
    assert row["purpose"] == "context"
    assert rust_server.post(path, headers=headers, json=body).json() == row
    assert rust_server.post(path, headers=headers, json={**body, "text": "Changed"}).status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM files WHERE id=%s", (row["id"],)).fetchone()["n"] == 1
    payload = {
        "prompt": "Summarize",
        "idempotency_key": str(uuid4()),
        "attachments": [{"id": row["id"], "kind": "file", "revision": 1}],
    }
    created = rust_server.post("/bridge/tasks", headers=headers, json=payload)
    assert created.status_code == 200, created.text
    from fastapi.testclient import TestClient
    from gateway_app import app

    with TestClient(app, headers=headers) as oracle:
        repeated = oracle.post("/bridge/tasks", json=payload)
    assert repeated.status_code == 200, repeated.text
    assert created.json() == repeated.json()
    assert (
        rust_server.post("/bridge/tasks", headers=headers, json=payload).json()["id"] == created.json()["id"]
    )
    assert (
        rust_server.get("/bridge/task-receipts/" + payload["idempotency_key"], headers=headers).json()["id"]
        == created.json()["id"]
    )
    foreign, _, _, other = setup(["tasks", "artifacts"])
    assert rust_server.get("/bridge/tasks/" + created.json()["id"], headers=other).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(lambda _: rust_server.post(path, headers=headers, json=body), range(2)))
    assert all(a.status_code == 200 and a.json() == row for a in answers)


@pytest.mark.parametrize(
    "body,status",
    [
        ({"name": "../escape", "text": "No"}, 422),
        ({"name": "a", "text": "x" * (8 * 1024 * 1024)}, 413),
        ({"name": "a", "text": "x", "extra": True}, 422),
    ],
)
def test_native_context_file_limits(rust_server, body, status):
    _, user, _, headers = setup(["tasks", "artifacts"])
    result = rust_server.post("/bridge/context-files/" + str(uuid4()), headers=headers, json=body)
    assert result.status_code == status, result.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE author_id=%s", (user["id"],)).fetchone()


def test_a_context_file_has_no_length_of_its_own(rust_server):
    _, user, _, headers = setup(["tasks", "artifacts"])
    path = "/bridge/context-files/" + str(uuid4())
    body = {"name": "lang.md", "text": "Zeile mit Umlaut ä\n" * 20000}
    saved = rust_server.post(path, headers=headers, json=body)
    assert saved.status_code == 200, saved.text[:500]
    assert saved.json()["size"] == len(body["text"].encode())
    # Sent again it is the same file; other words under the same name are refused.
    again = rust_server.post(path, headers=headers, json=body)
    assert (again.status_code, again.json()["id"]) == (200, saved.json()["id"]), again.text[:500]
    other = {**body, "text": body["text"][:-2] + "!\n"}
    assert rust_server.post(path, headers=headers, json=other).status_code == 409


def test_native_context_capability_requires_drive_and_current_source(rust_server):
    owner, user, device, headers = setup(["tasks", "artifacts"])
    file = owner.post("/api/files", files={"file": ("a.txt", b"actual", "text/plain")}).json()
    ref = {"kind": "file", "id": file["id"], "revision": 1}
    assert rust_server.post("/bridge/context/capability", headers=headers, json=ref).status_code == 403
    owner.put(
        "/api/devices/" + device["id"] + "/permissions",
        json={"capabilities": ["tasks", "artifacts", "drive"]},
    ).raise_for_status()
    actual = rust_server.post("/bridge/context/capability", headers=headers, json=ref)
    assert actual.status_code == 200, actual.text
    assert actual.json()["supported"] and actual.json()["format"] == "text"
    assert (
        rust_server.post(
            "/bridge/context/capability", headers=headers, json={**ref, "revision": 2}
        ).status_code
        == 409
    )
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (file["id"],))
    assert rust_server.post("/bridge/context/capability", headers=headers, json=ref).status_code == 404


def test_native_task_submit_rejects_device_targets_and_copies(rust_server):
    owner, user, device, headers = setup(["tasks", "artifacts", "desktop"])
    for changes in (
        {"target": device["id"]},
        {"attachments": [{"kind": "note", "id": str(uuid4()), "revision": 1, "mode": "copy"}]},
    ):
        answer = rust_server.post(
            "/bridge/tasks",
            headers=headers,
            json={"prompt": "No", "idempotency_key": str(uuid4()), **changes},
        )
        assert answer.status_code == 403, answer.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM tasks WHERE actor_id=%s", (user["id"],)).fetchone()


def test_native_paired_model_selection_uses_saved_provider(runtime):
    from test_rust_provider_models import configured

    native, _ = runtime
    owner, user = configured()
    device = owner.post("/api/devices", json={"name": "Model test", "capabilities": ["tasks"]}).json()
    headers = {"Authorization": "Bearer " + device["token"]}
    payload = {"prompt": "Synthetic model selection", "idempotency_key": str(uuid4()), "model": "fixture/one"}
    result = native.post("/bridge/tasks", headers=headers, json=payload)
    assert result.status_code == 200, result.text
    assert result.json()["model"] == "fixture/one"
    invalid = native.post(
        "/bridge/tasks",
        headers=headers,
        json={**payload, "idempotency_key": str(uuid4()), "model": "fixture/missing"},
    )
    assert invalid.status_code == 400, invalid.text
