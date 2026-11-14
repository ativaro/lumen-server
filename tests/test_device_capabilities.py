from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from server import mcp
from test_auth import account


def test_device_rights_are_independent_and_revoked_live():
    owner, user = account()
    other, _ = account()
    pair = owner.post("/api/devices", json={"name": "Backup only", "capabilities": ["backup"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + pair["token"]})
    backup = TestClient(app, headers={"Authorization": "Bearer " + pair["backup_token"]})
    assert backup.get("/bridge/me").status_code == 401
    assert native.post("/mcp/", json={}).status_code == 403
    assert native.get("/bridge/sync").json()["memories"] == []
    body = dict(

        prompt="Test report",
        kind="summary",
        idempotency_key=str(uuid4()),
    )
    assert native.post("/bridge/tasks", json=body).status_code == 403
    endpoint = "/api/devices/" + pair["id"] + "/permissions"
    assert other.put(endpoint, json={"capabilities": ["tasks"]}).status_code == 404
    assert owner.put(endpoint, json={"capabilities": ["shell"]}).status_code == 422
    assert owner.put(endpoint, json={"protocol": 2}).status_code == 422
    assert owner.put(endpoint, json={"capabilities": ["tasks"]}).status_code == 200
    task = native.post("/bridge/tasks", json=body).json()
    assert native.post("/bridge/tasks", json=body).json()["id"] == task["id"]
    assert native.post("/bridge/tasks", json={**body, "prompt": "Changed"}).status_code == 409
    assert native.post("/bridge/tasks/" + task["id"] + "/cancel").json()["state"] == "cancelled"
    from server.devices import token_user

    marker = mcp.caller.set(token_user(pair["token"]))
    credential = mcp._bearer.set(pair["token"])
    try:
        assert mcp.lumen_server_cancel(task["id"])["state"] == "cancelled"
        owner.put(endpoint, json={"capabilities": []})
        import pytest
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as denied:
            mcp.lumen_server_task(task["id"])
        assert denied.value.status_code == 403
    finally:
        mcp._bearer.reset(credential)
        mcp.caller.reset(marker)
    assert native.get("/bridge/tasks/" + task["id"]).status_code == 403
    assert native.post("/bridge/backup-complete").status_code == 403


def test_pairing_preserves_selected_rights_and_protocol():
    owner, _ = account()
    assert owner.post("/api/device-pairings", json={"name": "future", "protocol": 2}).status_code == 422
    request = owner.post(
        "/api/device-pairings", json={"name": "Minimal", "capabilities": ["artifacts"]}
    ).json()
    body = dict(id=request["id"], code=request["code"])
    native = TestClient(app)
    preview = native.post("/bridge/pairings/preview", json=body).json()
    assert preview["capabilities"] == ["artifacts"] and preview["protocol"] == 1
    pair = native.post("/bridge/pairings/approve", json=body).json()
    with connection() as db:
        assert db.execute("SELECT capabilities FROM devices WHERE id=%s", (pair["device_id"],)).fetchone()[
            "capabilities"
        ] == ["artifacts"]


def test_memory_snapshot_version_rejects_changes_between_pages():
    owner, user = account()
    pair = owner.post("/api/devices", json={"name": "Mirror"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + pair["token"]})
    first = native.get("/bridge/sync").json()
    saved = owner.post(
        "/api/documents",
        json=dict(
            kind="memory",
            title="Confirmed",
            body="日本語",
            confirmed=True,
        ),
    )
    assert saved.status_code == 200, saved.text
    assert native.get("/bridge/sync", params={"memory_version": first["memory_version"]}).status_code == 409
    second = native.get("/bridge/sync").json()
    assert len(second["memories"]) == 1
    owner.put("/api/devices/" + pair["id"] + "/permissions", json={"capabilities": ["backup"]})
    assert native.get("/bridge/sync", params={"memory_version": second["memory_version"]}).status_code == 409
    assert native.get("/bridge/sync").json()["memories"] == []
