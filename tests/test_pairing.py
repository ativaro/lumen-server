from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def test_remove_device_preserves_visible_orphan_revokes_keys_and_keeps_backup_recovery():
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Unsuccessful pairing"}).json()
    path = "/api/devices/" + device["id"]
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    assert other.delete(path + "?remove=true").status_code == 404
    assert native.get("/bridge/me").status_code == 200
    assert owner.delete(path).status_code == 200
    assert len(owner.get("/api/devices").json()) == 1
    assert owner.delete(path + "?remove=true").status_code == 200
    assert owner.delete(path + "?remove=true").status_code == 200
    assert owner.get("/api/devices").json()[0]["revoked"]
    assert native.get("/bridge/me").status_code == 401
    saved = owner.get("/api/devices?include_removed=true").json()
    assert len(saved) == 1 and saved[0]["id"] == device["id"] and saved[0]["revoked"]
    assert other.get("/api/devices?include_removed=true").json() == []
    with connection() as db:
        row = db.execute("SELECT backup_hash,revoked,removed FROM devices WHERE id=%s", (device["id"],)).fetchone()
        assert row["backup_hash"] and row["revoked"] and not row["removed"]
    from server.devices import token_user
    from fastapi import HTTPException
    import pytest

    with pytest.raises(HTTPException) as denied:
        token_user(device["backup_token"], backup=True)
    assert denied.value.status_code == 401


def invitation(client):
    response = client.post("/api/device-pairings", json={"name": "My desktop"})
    assert response.status_code == 200
    return response.json()


def test_pairing_requires_desktop_confirmation_and_is_single_use():
    owner, user = account()
    other, _ = account()
    request = invitation(owner)
    body = {"id": request["id"], "code": request["code"]}
    native = TestClient(app)
    assert owner.get("/api/devices").json() == []
    preview = native.post("/bridge/pairings/preview", json=body)
    assert preview.status_code == 200 and preview.json()["email"] == user["email"]
    assert "token" not in preview.json()
    assert other.get("/api/device-pairings/" + request["id"]).status_code == 404
    assert native.post("/bridge/pairings/approve", json={**body, "code": "x" * 48}).status_code == 410
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda _: TestClient(app).post("/bridge/pairings/approve", json=body), range(2))
        )
    assert sorted(r.status_code for r in responses) == [200, 410]
    connection = next(r.json() for r in responses if r.status_code == 200)
    assert connection["token"] != connection["backup_token"]
    native.headers["Authorization"] = "Bearer " + connection["token"]
    assert native.get("/bridge/me").json()["id"] == str(user["id"])
    assert owner.get("/api/device-pairings/" + request["id"]).json()["state"] == "connected"
    assert len(owner.get("/api/devices").json()) == 1


def test_expired_declined_and_disabled_requests_cannot_connect():
    owner, user = account()
    native = TestClient(app)
    for reason in ("expired", "declined", "disabled"):
        request = invitation(owner)
        body = {"id": request["id"], "code": request["code"]}
        if reason == "declined":
            assert native.post("/bridge/pairings/decline", json=body).status_code == 200
        else:
            with connection() as db:
                if reason == "expired":
                    db.execute(
                        "UPDATE device_pairings SET expires=now()-interval '1 second' WHERE id=%s",
                        (request["id"],),
                    )
                else:
                    db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        assert native.post("/bridge/pairings/approve", json=body).status_code == 410
    assert (
        native.post("/bridge/pairings/preview", json={"id": str(uuid4()), "code": "x" * 48}).status_code
        == 410
    )


def test_owner_can_cancel_pending_pairing_before_client_accepts():
    owner, _ = account()
    other, _ = account()
    pairing = invitation(owner)
    path = "/api/device-pairings/" + pairing["id"]
    assert other.delete(path).status_code == 409
    assert owner.delete(path).status_code == 200
    assert owner.get(path).json()["state"] == "declined"
    assert (
        TestClient(app)
        .post("/bridge/pairings/approve", json={"id": pairing["id"], "code": pairing["code"]})
        .status_code
        == 410
    )
    assert owner.get("/api/devices").json() == []


def test_new_pairing_defaults_all_features_and_desktop_can_only_reduce_them():
    from server.devices import CAPABILITIES
    owner, _ = account()
    native = TestClient(app)
    request = invitation(owner)
    body = {"id": request["id"], "code": request["code"]}
    assert set(native.post('/bridge/pairings/preview', json=body).json()['capabilities']) == set(CAPABILITIES)
    accepted = native.post('/bridge/pairings/approve', json={**body, 'capabilities':['notes','memory_sync']})
    assert accepted.status_code == 200
    assert accepted.json()['capabilities'] == ['notes','memory_sync']
    limited = owner.post('/api/device-pairings', json={'name':'Limited','capabilities':['notes']}).json()
    denied = native.post('/bridge/pairings/approve', json={**limited,'capabilities':['notes','memory_sync']})
    assert denied.status_code == 403
    assert native.post('/bridge/pairings/approve', json={**limited,'capabilities':[]}).json()['capabilities'] == []
