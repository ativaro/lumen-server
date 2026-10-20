from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def test_native_history_receipts_scope_and_revocation():
    owner, user = account()
    other, stranger = account()
    device = owner.post("/api/devices", json={"name": "Conversation test"}).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    foreign_device = other.post("/api/devices", json={"name": "Foreign"}).json()
    foreign = TestClient(app, headers={"Authorization": "Bearer " + foreign_device["token"]})
    key = str(uuid4())
    assert client.get("/bridge/task-receipts/" + key).json() is None
    body = dict(workspace_id=str(user["workspace_id"]), prompt="Synthetic 日本語", idempotency_key=key)
    created = client.post("/bridge/tasks", json=body)
    assert created.status_code == 200, created.text
    task = created.json()
    identity = task["id"]
    assert client.post("/bridge/tasks", json=body).json()["id"] == identity
    assert client.get("/bridge/task-receipts/" + key).json()["id"] == identity
    assert foreign.get("/bridge/task-receipts/" + key).json() is None
    assert foreign.get("/bridge/tasks/" + identity + "/history").status_code == 404
    assert client.get("/bridge/conversations").json()["items"][0]["id"] == identity
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Answer' WHERE id=%s", (identity,))
    child = client.post(
        "/bridge/tasks", json={**body, "parent_id": identity, "idempotency_key": str(uuid4())}
    ).json()
    rows = client.get("/bridge/tasks/" + child["id"] + "/history").json()
    assert [row["id"] for row in rows] == [identity, child["id"]]
    assert rows[0]["result"] == "Answer"
    assert client.post("/bridge/tasks/" + child["id"] + "/cancel", json={}).json()["state"] == "cancelled"
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device["id"],))
    for path in [
        "/bridge/conversations",
        "/bridge/task-receipts/" + key,
        "/bridge/tasks/" + identity + "/history",
    ]:
        assert client.get(path).status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert client.get("/bridge/conversations").status_code == 401


def test_native_context_receipts_limits_and_model_scope(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    device = owner.post("/api/devices", json=dict(name="Native", capabilities=["tasks", "artifacts"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    path = "/bridge/context-files/" + str(uuid4())
    body = dict(name="notes.md", text="Selected content")
    result = native.post(path, json=body)
    assert result.status_code == 200, result.text
    file = result.json()
    assert native.post(path, json=body).json()["id"] == file["id"]
    assert native.post(path, json={**body, "text": "Different"}).status_code == 409
    assert (
        native.post(
            "/bridge/context-files/" + str(uuid4()), json=dict(name="../secret", text="No")
        ).status_code
        == 422
    )
    assert (
        native.post(
            "/bridge/context-files/" + str(uuid4()), json=dict(name="large", text="ä" * 40000)
        ).status_code
        == 413
    )
    monkeypatch.setattr("server.engine.models", lambda *args, **kwargs: [{"id": "synthetic/test", "name": "Test"}])
    payload = dict(
        workspace_id=str(user["workspace_id"]),
        prompt="Summarize",
        model="synthetic/test",
        idempotency_key=str(uuid4()),
        attachments=[dict(id=file["id"], kind="file", revision=1)],
    )
    task = native.post("/bridge/tasks", json=payload)
    assert task.status_code == 200, task.text
    assert task.json()["model"] == "synthetic/test"
    assert native.post("/bridge/tasks", json={**payload, "model": "foreign/unavailable"}).status_code == 400
    assert other.get("/api/files/" + file["id"] + "/content").status_code == 404
    owner.put("/api/devices/" + device["id"] + "/permissions", json=dict(capabilities=["tasks"]))
    assert native.post(path, json=body).status_code == 403


def test_native_approval_needs_separate_capability_and_exact_task(isolated_database):
    from test_proposals import proposal

    owner, user = account()
    other, _ = account()
    change = proposal(owner, user)
    device = owner.post("/api/devices", json=dict(name="Native", capabilities=["tasks"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    task_id = str(change["task_id"])
    path = "/bridge/tasks/" + task_id + "/approvals/proposal/" + str(change["id"])
    assert native.post(path, json={"allow": True}).status_code == 403
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks", "approvals"]})
    preview = native.get("/bridge/tasks/" + task_id + "/approvals").json()
    assert preview[0]["body"] == change["body"]
    assert other.post("/api/proposals/" + str(change["id"]) + "/approve", json={}).status_code == 404
    assert native.post(path, json={"allow": True}).status_code == 200
    assert native.post(path, json={"allow": True}).status_code == 409
    assert native.get("/bridge/tasks/" + task_id + "/approvals").json() == []
