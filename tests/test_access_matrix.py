"""Every resource stays private even from an unrelated server administrator."""

from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def test_private_resource_matrix_including_unrelated_admin(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SOURCE_ROOTS", '{"fixture":{"path":"' + str(tmp_path) + '","title":"Fixture"}}')
    owner, u = account()
    member, _ = account()
    admin, c = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=ANY(%s)", ([u["id"], c["id"]],))
    workspace = str(u["workspace_id"])
    note = owner.post(
        "/api/documents", json=dict(title="Private marker", body="not shared")
    ).json()
    file = owner.post(
        "/api/files", files={"file": ("private.txt", b"private", "text/plain")}
    ).json()
    task = owner.post(
        "/api/tasks", json=dict(prompt="private", idempotency_key=str(uuid4()))
    ).json()
    source = owner.post("/api/sources", json=dict(root_key="fixture")).json()
    for other in (member, admin):
        for path in (
            "/documents/" + note["id"],
            "/files/" + file["id"] + "/content",
            "/files/" + file["id"] + "/content?preview=true",
            "/files/" + file["id"] + "/versions",
            "/tasks/" + task["id"],
            "/tasks/" + task["id"] + "/history",
            "/sources/" + source["id"] + "/browse",
        ):
            assert other.get("/api" + path).status_code == 404, path
        for path in ("documents", "files", "events", "conversations", "routines", "sources", "search"):
            response = other.get("/api/" + path, params={"q":"Private"})
            assert response.status_code == 200, (path,response.text)
            assert response.json() == ({"items":[],"next":None} if path == "conversations" else []), path
            # Old client parameters cannot select another account's content.
            legacy = other.get("/api/" + path, params=dict(workspace=workspace,q="Private"))
            assert legacy.status_code == 403 or (legacy.status_code == 200 and legacy.json() == response.json()), path
        device = other.post("/api/devices", json={"name": "Private client"}).json()
        native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
        assert native.get("/bridge/tasks/" + task["id"]).status_code == 404
        assert native.get("/bridge/artifacts/" + file["id"]).status_code == 404
        assert native.get("/bridge/sync").json()["memories"] == []


def test_disabled_account_stops_running_steps_and_offline_device(monkeypatch, tmp_path):
    from server.worker import execute

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Offline desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    task = owner.post(
        "/api/tasks",
        json=dict(prompt="Revocation", idempotency_key=str(uuid4())),
    ).json()

    def respond(task, context, check, progress):
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        check()
        raise AssertionError("Execution continued after revocation")

    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setattr("server.worker.respond", respond)
    execute(task["id"])
    with connection() as db:
        row = db.execute("SELECT state,result,artifact_id FROM tasks WHERE id=%s", (task["id"],)).fetchone()
    assert row["state"] == "failed" and not row["artifact_id"] and not row["result"]
    assert native.get("/bridge/sync").status_code == 401
    assert owner.get("/api/tasks/" + task["id"]).status_code == 401
