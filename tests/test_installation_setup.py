import os
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from server.app import app
from server.db import migrate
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
