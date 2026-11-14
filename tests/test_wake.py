from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from test_auth import account


def test_wake_is_scoped_opt_in_idempotent_and_revocable(isolated_database):
    owner, _ = account()
    stranger, _ = account()
    target = owner.post("/api/devices", json={"name": "Sleeper", "capabilities": []}).json()
    relay = owner.post("/api/devices", json={"name": "Relay", "capabilities": ["desktop", "wake"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + relay["token"]})
    route = "/api/devices/" + target["id"] + "/wake"
    profile = dict(relay=relay["id"], mac="02:11:22:33:44:55", broadcast="192.168.150.255")
    assert owner.put(route, json=profile).status_code == 200
    key = dict(request_id=str(uuid4()))
    assert owner.post(route, json=key).status_code == 409  # Relay not yet connected.
    assert native.get("/bridge/me").status_code == 200
    action = owner.post(route, json=key)
    assert action.status_code == 200, action.text
    action = action.json()
    assert owner.post(route, json=key).json()["id"] == action["id"]
    assert owner.post(route, json=dict(request_id=str(uuid4()))).status_code == 429
    assert stranger.post(route, json=key).status_code == 409
    assert stranger.put(route, json=profile).status_code == 403
    path = "/bridge/actions/" + action["id"]
    assert native.get(path).json()["wake_profile"] == profile
    assert native.post(path, json=dict(state="claimed", revision=1)).status_code == 200
    assert native.post(path, json=dict(state="completed", revision=2)).status_code == 200
    assert native.post(path, json=dict(state="completed", revision=2)).json()["replayed"]
    owner.delete(route)
    assert native.get(path).status_code == 403
    for bad in ["ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00", "not a mac"]:
        assert owner.put(route, json={**profile, "mac": bad}).status_code == 422
    assert owner.put(route, json={**profile, "relay": target["id"]}).status_code == 422
    owner.put("/api/devices/" + relay["id"] + "/permissions", json={"capabilities": ["desktop"]})
    assert owner.put(route, json=profile).status_code == 403
    assert native.get("/bridge/actions").json() == []


def test_wake_revocation_and_profile_changes_stop_queued_action(isolated_database):
    owner, _ = account()
    target = owner.post("/api/devices", json={"name": "Target"}).json()
    relay = owner.post("/api/devices", json={"name": "Relay", "capabilities": ["desktop", "wake"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + relay["token"]})
    native.get("/bridge/me")
    route = "/api/devices/" + target["id"] + "/wake"
    profile = dict(relay=relay["id"], mac="02:11:22:33:44:55", broadcast="192.168.150.255")
    owner.put(route, json=profile)
    action = owner.post(route, json=dict(request_id=str(uuid4()))).json()
    path = "/bridge/actions/" + action["id"]
    owner.put(route, json={**profile, "mac": "02:11:22:33:44:66"})
    assert native.get(path).status_code == 403
    owner.put(route, json=profile)
    owner.delete("/api/devices/" + target["id"])
    assert native.post(path, json=dict(state="claimed", revision=1)).status_code == 403
    with connection() as db:
        assert (
            db.execute("SELECT state FROM desktop_actions WHERE id=%s", (action["id"],)).fetchone()["state"]
            == "pending"
        )
