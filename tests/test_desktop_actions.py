from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def test_dismiss_unsuccessful_attempts_preserves_receipts_and_owner_boundary():
    owner, user = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Dismiss test", "capabilities": ["desktop"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    for state, expired, allowed in [
        ("failed", False, True), ("declined", False, True),
        ("pending", True, True), ("claimed", True, True),
        ("pending", False, False), ("claimed", False, False),
        ("completed", False, False), ("completed", True, False),
    ]:
        identity = str(uuid4())
        with connection() as db:
            db.execute(
                "INSERT INTO desktop_actions(id,user_id,device_id,app,state,expires) VALUES(%s,%s,%s,'companion',%s,now() + %s * interval '1 hour')",
                (identity, user["id"], device["id"], state, -1 if expired else 1),
            )
        path = "/api/desktop-actions/" + identity
        assert other.post(path + "/dismiss").status_code == 404
        assert native.post(path + "/dismiss").status_code == 403
        assert owner.post(path + "/dismiss").status_code == (200 if allowed else 409)
        if allowed:
            assert owner.post(path + "/dismiss").status_code == 200
        for query in ("", "?device_id=" + device["id"]):
            visible = {a["id"] for a in owner.get("/api/desktop-actions" + query).json()}
            assert (identity not in visible) == allowed
        assert owner.get(path).json()["state"] == state
        with connection() as db:
            assert db.execute("SELECT state FROM desktop_actions WHERE id=%s", (identity,)).fetchone()["state"] == state
    assert owner.post("/api/desktop-actions/" + str(uuid4()) + "/dismiss").status_code == 404


def test_one_file_target_expiry_claim_and_revocation(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Desktop"}).json()
    second = owner.post("/api/devices", json={"name": "Other desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    wrong = TestClient(app, headers={"Authorization": "Bearer " + second["token"]})
    file = owner.post(
        "/api/files",
        data={"workspace": str(user["workspace_id"])},
        files={"file": ("result.txt", b"Synthetic artifact", "text/plain")},
    ).json()
    url = "/api/devices/" + device["id"] + "/open-artifact"
    assert other.post(url, json={"file_id": file["id"]}).status_code == 404
    created = owner.post(url, json={"file_id": file["id"]})
    assert created.status_code == 200
    action = created.json()
    path = "/bridge/actions/" + action["id"]
    assert wrong.get(path).status_code == 404
    preview = native.get(path).json()
    assert preview["name"] == "result.txt" and preview["revision"] == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: native.post(path, json={"revision": 1, "state": "claimed"}).json(), range(2))
        )
    assert sum(bool(r.get("replayed")) for r in results) == 1
    assert native.get("/bridge/artifacts/" + file["id"]).content == b"Synthetic artifact"
    assert native.post(path, json={"revision": 2, "state": "completed"}).status_code == 200
    assert native.post(path, json={"revision": 2, "state": "completed"}).json()["replayed"]
    assert native.post(path, json={"revision": 2, "state": "failed"}).status_code == 409
    expired = owner.post(url, json={"file_id": file["id"]}).json()
    with connection() as db:
        db.execute(
            "UPDATE desktop_actions SET expires=now()-interval '1 second' WHERE id=%s", (expired["id"],)
        )
    assert native.get("/bridge/actions/" + expired["id"]).status_code == 410
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["backup"]})
    assert native.get(path).status_code == 403
    assert native.get("/bridge/artifacts/" + file["id"]).status_code == 403
    assert owner.post(url, json={"file_id": file["id"]}).status_code == 403
    assert native.get("/bridge/actions/" + str(uuid4())).status_code == 403


def test_native_app_requests_are_fixed_and_require_local_claim():
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Desktop", "capabilities": ["desktop"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    route = "/api/devices/" + device["id"] + "/launch"
    assert owner.post(route, json={"app": "/bin/sh"}).status_code == 422
    assert owner.post(route, json={"app": "companion"}).status_code == 422
    assert other.post(route, json={"app": "system"}).status_code == 403
    created = owner.post(route, json={"app": "system"})
    assert created.status_code == 200
    action = created.json()
    assert action["file_id"] is None
    pending = native.get("/bridge/actions").json()
    assert pending == [{"id": action["id"], "app": "system"}]
    path = "/bridge/actions/" + action["id"]
    assert native.get(path).json()["app"] == "system"
    assert native.post(path, json={"revision": 1, "state": "completed"}).status_code == 409
    claimed = native.post(path, json={"revision": 1, "state": "claimed"})
    assert claimed.status_code == 200
    assert native.post(path, json={"revision": 1, "state": "claimed"}).json()["replayed"]
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["backup"]})
    assert native.get(path).status_code == 403


def test_connection_receipts_are_revision_bound_and_capability_filtered():
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Receipt desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    snapshot = native.get("/bridge/sync").json()
    assert "memory" in snapshot["capabilities"]
    assert (
        native.post("/bridge/sync-complete", json={"version": snapshot["memory_version"]}).status_code == 200
    )
    status = native.get("/bridge/connection").json()
    assert status["memory"]["memory_synced_at"] and status["memory"]["memory_synced_count"] == 0
    assert not any("token" in key for key in status)
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["memory"]})
    assert (
        native.post("/bridge/sync-complete", json={"version": snapshot["memory_version"]}).status_code == 409
    )
    limited = native.get("/bridge/connection").json()
    assert limited["tasks"] == [] and limited["backup"] is None
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert (
        native.post("/bridge/sync-complete", json={"version": snapshot["memory_version"]}).status_code == 403
    )
    assert native.get("/bridge/connection").json()["memory"] is None
    owner.delete("/api/devices/" + device["id"])
    assert native.get("/bridge/connection").status_code == 401


def test_system_snapshot_is_explicit_bounded_and_device_scoped(isolated_database):
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Snapshot", "capabilities": ["desktop", "system_read"]}).json()
    second = owner.post("/api/devices", json={"name": "Other", "capabilities": ["desktop"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    wrong = TestClient(app, headers={"Authorization": "Bearer " + second["token"]})
    action = owner.post("/api/devices/" + device["id"] + "/launch", json={"app": "system_snapshot"}).json()
    route = "/bridge/actions/" + action["id"]
    result = {
        "measured": "2026-10-06T08:00:00Z",
        "cpu": 17.5,
        "cores": 8,
        "memory_total": 8 * 1024**3,
        "memory_used": 2 * 1024**3,
    }
    complete = {"state": "completed", "revision": 2, "result": result}
    assert wrong.get(route).status_code == 404
    assert other.get("/api/desktop-actions/" + action["id"]).status_code == 404
    assert native.post(route, json=complete).status_code == 409
    assert native.post(route, json={"state": "claimed", "revision": 1, "result": result}).status_code == 400
    assert native.post(route, json={"state": "claimed", "revision": 1}).status_code == 200
    assert native.post(route, json={**complete, "result": {**result, "cpu": 101}}).status_code == 422
    assert (
        native.post(route, json={**complete, "result": {**result, "processes": ["private"]}}).status_code
        == 422
    )
    assert native.post(route, json={"state": "completed", "revision": 2}).status_code == 400
    assert native.post(route, json=complete).status_code == 200
    assert native.post(route, json=complete).json()["replayed"]
    assert native.post(route, json={**complete, "result": {**result, "cpu": 22}}).status_code == 409
    stored = owner.get("/api/desktop-actions/" + action["id"]).json()
    assert stored["result"]["cpu"] == 17.5
    from server import mcp
    from server.devices import token_user
    from fastapi import HTTPException
    import pytest

    marker = mcp.caller.set(token_user(second["token"]))
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_desktop_request_status(action["id"])
        assert denied.value.status_code == 404
    finally:
        mcp.caller.reset(marker)
    pending = owner.post("/api/devices/" + device["id"] + "/launch", json={"app": "system_snapshot"}).json()
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert (
        native.post("/bridge/actions/" + pending["id"], json={"state": "claimed", "revision": 1}).status_code
        == 403
    )
