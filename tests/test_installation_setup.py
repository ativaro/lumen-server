import os
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection, migrate
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_new_owner_setup_resumes_and_rejects_stale_or_unauthorized_changes(monkeypatch):
    monkeypatch.setenv("LUMEN_GUIDED_SETUP", "1")
    migrate()
    client = TestClient(app)
    client.headers["Origin"] = "http://testserver"
    assert client.get("/api/installation").status_code == 401
    body = dict(
        email="owner-" + uuid4().hex + "@test.invalid",
        name="Lumen Installation",
        password="A synthetic long passphrase 2026",
        token="wrong",
    )
    assert client.post("/api/auth/setup", json=body).status_code == 403
    body["token"] = os.environ["LUMEN_SETUP_TOKEN"]
    response = client.post("/api/auth/setup", json=body)
    assert response.status_code == 200
    client.headers["X-Lumen-CSRF"] = response.json()["csrf"]
    me = client.get("/api/me").json()
    assert me["installation_pending"]
    progress = client.get("/api/installation").json()
    assert progress["step"] == 0
    change = dict(revision=progress["revision"], step=1, complete=False)
    assert client.put("/api/installation", json=change).status_code == 200
    assert client.put("/api/installation", json=change).status_code == 409
    assert client.get("/api/installation").json()["step"] == 1
    assert client.post("/api/auth/setup", json=body).status_code == 409
    other, _ = account()
    assert other.get("/api/installation").status_code == 403
    assert not other.get("/api/me").json()["installation_pending"]
    p = client.get("/api/installation").json()
    assert (
        client.put("/api/installation", json=dict(revision=p["revision"], step=1, complete=True)).status_code
        == 409
    )
    response = client.put("/api/installation", json=dict(revision=p["revision"], step=2, complete=False))
    assert response.status_code == 200
    p = response.json()
    missing = TestClient(app)
    missing.cookies.update(client.cookies)
    assert (
        missing.put("/api/installation", json=dict(revision=p["revision"], step=2, complete=True)).status_code
        == 403
    )
    assert (
        client.put("/api/installation", json=dict(revision=p["revision"], step=2, complete=True)).status_code
        == 200
    )
    assert not client.get("/api/me").json()["installation_pending"]


def test_existing_installation_does_not_gain_an_onboarding_flow(monkeypatch):
    monkeypatch.delenv("LUMEN_GUIDED_SETUP", raising=False)
    migrate()
    client = TestClient(app)
    client.headers["Origin"] = "http://testserver"
    body = dict(
        email="old-" + uuid4().hex + "@test.invalid",
        name="Existing",
        password="A synthetic long passphrase 2026",
        token=os.environ["LUMEN_SETUP_TOKEN"],
    )
    assert client.post("/api/auth/setup", json=body).status_code == 200
    assert not client.get("/api/me").json()["installation_pending"]
    assert client.get("/api/installation").status_code == 404


@pytest.mark.parametrize("admin", [False, True])
def test_device_identity_does_not_inherit_installation_setup_status(admin):
    owner, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=%s WHERE id=%s", (admin, user["id"]))
        db.execute("INSERT INTO installation_setup(user_id) VALUES(%s)", (user["id"],))
    assert owner.get("/api/me").json()["installation_pending"] is admin
    paired = owner.post("/api/devices", json={"name": "Pending setup desktop", "capabilities": []})
    assert paired.status_code == 200, paired.text
    device = TestClient(app, headers={"Authorization": "Bearer " + paired.json()["token"]})
    identity = device.get("/bridge/me")
    assert identity.status_code == 200, identity.text
    payload = identity.json()
    assert payload["id"] == str(user["id"])
    assert payload["device_id"] == paired.json()["id"]
    assert payload["capabilities"] == []
    assert payload["can_create"] is True
    assert "admin" not in payload
    assert "installation_pending" not in payload
    assert "workspace_id" not in payload
