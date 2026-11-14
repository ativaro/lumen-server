from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from test_auth import account


def test_batch_receipt_partial_results_expiry_revocation_and_ownership(isolated_database):
    owner, _ = account()
    other, _ = account()
    devices = [
        owner.post("/api/devices", json={"name": name, "capabilities": ["desktop", "system_read"]}).json()
        for name in ("Online", "Failed", "Offline")
    ]
    payload = dict(request_id=str(uuid4()), devices=[d["id"] for d in devices])
    response = owner.post("/api/device-diagnostics", json=payload)
    assert response.status_code == 200, response.text
    batch = response.json()
    assert len(batch["actions"]) == 3
    again = owner.post("/api/device-diagnostics", json=payload).json()
    assert [a["id"] for a in again["actions"]] == [a["id"] for a in batch["actions"]]
    assert (
        owner.post("/api/device-diagnostics", json={**payload, "devices": payload["devices"][:1]}).status_code
        == 409
    )
    assert other.get("/api/device-diagnostics/" + batch["id"]).status_code == 404
    for device, state in zip(devices[:2], ("completed", "failed")):
        native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
        row = next(a for a in batch["actions"] if a["device_id"] == device["id"])
        route = "/bridge/actions/" + row["id"]
        assert native.post(route, json=dict(state="claimed", revision=1)).status_code == 200
        body = dict(state=state, revision=2)
        if state == "completed":
            body["result"] = dict(measured="2026-10-06T12:00:00Z", cores=4, cpu=12)
        assert native.post(route, json=body).status_code == 200
        assert native.post(route, json=body).json()["replayed"]
    with connection() as db:
        db.execute(
            "UPDATE desktop_actions SET expires=now()-interval '1 second' WHERE batch_id=%s AND device_id=%s",
            (batch["id"], devices[2]["id"]),
        )
    status = owner.get("/api/device-diagnostics/" + batch["id"]).json()["actions"]
    assert {a["state"] for a in status} == {"completed", "failed", "pending"}
    assert next(a for a in status if a["state"] == "pending")["expired"]
    retry = owner.post(
        "/api/device-diagnostics",
        json=dict(request_id=str(uuid4()), devices=[devices[1]["id"], devices[2]["id"]]),
    ).json()
    assert len(retry["actions"]) == 2 and devices[0]["id"] not in [a["device_id"] for a in retry["actions"]]
    owner.put("/api/devices/" + devices[1]["id"] + "/permissions", json={"capabilities": []})
    native = TestClient(app, headers={"Authorization": "Bearer " + devices[1]["token"]})
    row = next(a for a in retry["actions"] if a["device_id"] == devices[1]["id"])
    assert (
        native.post("/bridge/actions/" + row["id"], json=dict(state="claimed", revision=1)).status_code == 403
    )
    # Foreign targets and duplicate IDs cannot leave half a batch behind.
    foreign = other.post(
        "/api/devices", json={"name": "Foreign", "capabilities": ["desktop", "system_read"]}
    ).json()
    key = str(uuid4())
    assert (
        owner.post(
            "/api/device-diagnostics", json=dict(request_id=key, devices=[devices[0]["id"], foreign["id"]])
        ).status_code
        == 403
    )
    assert owner.get("/api/device-diagnostics/" + key).status_code == 404
    assert (
        owner.post(
            "/api/device-diagnostics", json=dict(request_id=key, devices=[devices[0]["id"]] * 2)
        ).status_code
        == 422
    )


def test_inventory_groups_are_owned_validated_and_revocable(isolated_database):
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Test"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    inventory = dict(connector="1.1", os="Linux", architecture="x86_64", lumen="unknown", supported=["wake"])
    assert native.post("/bridge/inventory", json=inventory).status_code == 200
    assert owner.get("/api/devices").json()[0]["inventory"] == inventory
    assert native.post("/bridge/inventory", json={**inventory, "secret": "forbidden"}).status_code == 422
    path = "/api/device-groups/" + str(uuid4())
    body = dict(name="Office", devices=[device["id"]])
    assert owner.put(path, json=body).status_code == 200
    assert other.put(path, json=body).status_code == 404
    assert other.get("/api/device-groups").json() == []
    assert owner.put(path, json=body).status_code == 200
    assert len(owner.get("/api/device-groups").json()) == 1
    assert owner.put(path, json={**body, "devices": [device["id"]] * 2}).status_code == 422
    owner.delete("/api/devices/" + device["id"])
    assert native.post("/bridge/inventory", json=inventory).status_code == 401
    assert owner.put(path, json=body).status_code == 403
    owner.delete(path)
    assert owner.get("/api/device-groups").json() == []


def test_system_read_upgrade_and_revocation_are_device_scoped(isolated_database):
    owner, _ = account()
    first, second = [
        owner.post("/api/devices", json={"name": name, "capabilities": ["desktop"]}).json()
        for name in ("First", "Second")
    ]
    native = TestClient(app, headers={"Authorization": "Bearer " + first["token"]})
    route = "/api/devices/" + first["id"] + "/launch"
    assert owner.post(route, json={"app": "system_snapshot"}).status_code == 403
    assert native.post("/bridge/system-access", json={"enabled": True}).status_code == 200
    rows = {row["id"]: row for row in owner.get("/api/devices").json()}
    assert "system_read" in rows[first["id"]]["capabilities"]
    assert "system_read" not in rows[second["id"]]["capabilities"]
    action = owner.post(route, json={"app": "system_snapshot"}).json()
    assert (
        native.post("/bridge/actions/" + action["id"], json={"state": "claimed", "revision": 1}).status_code
        == 200
    )
    assert native.post("/bridge/system-access", json={"enabled": False}).status_code == 200
    assert (
        native.post(
            "/bridge/actions/" + action["id"],
            json={
                "state": "completed",
                "revision": 2,
                "result": {"cores": 4, "measured": "2026-10-06T12:00:00Z"},
            },
        ).status_code
        == 403
    )
