"""Native short-lived service grants use existing account hashes and credentials."""
from time import monotonic

import pytest
from argon2 import PasswordHasher, Type

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_service_access import setup_service, SECRET

pytestmark = pytest.mark.usefixtures("isolated_database")
PASSWORD = "a sufficiently long test phrase"


def test_native_temporary_grant_expires_at_process_restart(rust_server, monkeypatch):
    owner, _, config = setup_service(monkeypatch)
    path = "/api/services/" + config["id"] + "/unlock"
    denied = rust_server.post(path, headers=auth(owner), json={"password": "wrong"})
    assert denied.status_code == 403, denied.text
    accepted = rust_server.post(path, headers=auth(owner), json={"password": PASSWORD})
    assert accepted.status_code == 200, accepted.text
    listing = rust_server.get("/api/services", headers=auth(owner))
    assert listing.json()[0]["unlocked"] is True
    assert SECRET not in listing.text and PASSWORD not in listing.text and "password_hash" not in listing.text
    rust_server.rust_restart()
    assert rust_server.get("/api/services", headers=auth(owner)).json()[0]["unlocked"] is False


def test_native_revoke_clears_only_owned_grant(rust_server, monkeypatch):
    owner, _, config = setup_service(monkeypatch)
    other, _ = account()
    path = "/api/services/" + config["id"]
    assert rust_server.post(path + "/unlock", headers=auth(other), json={"password": PASSWORD}).status_code == 404
    rust_server.post(path + "/unlock", headers=auth(owner), json={"password": PASSWORD}).raise_for_status()
    rust_server.delete(path, headers=auth(other)).raise_for_status()
    assert rust_server.get("/api/services", headers=auth(owner)).json()[0]["unlocked"] is True
    rust_server.delete(path, headers=auth(owner)).raise_for_status()
    assert rust_server.get("/api/services", headers=auth(owner)).json() == []
    assert rust_server.post(path + "/unlock", headers=auth(owner), json={"password": PASSWORD}).status_code == 404


def test_native_unlock_rate_limit_and_session_are_independent(rust_server, monkeypatch):
    owner, _, config = setup_service(monkeypatch)
    path = "/api/services/" + config["id"] + "/unlock"
    for _ in range(10):
        assert rust_server.post(path, headers=auth(owner), json={"password": "wrong"}).status_code == 403
    assert rust_server.post(path, headers=auth(owner), json={"password": PASSWORD}).status_code == 429
    before = auth(owner)
    owner.post("/api/auth/logout").raise_for_status()
    assert rust_server.post(path, headers=before, json={"password": PASSWORD}).status_code == 401


@pytest.mark.parametrize("algorithm", [Type.ID, Type.I, Type.D])
def test_native_unlock_reads_the_existing_argon2_variant(rust_server, monkeypatch, algorithm):
    owner, user, config = setup_service(monkeypatch)
    encoded = PasswordHasher(time_cost=2, memory_cost=1024, parallelism=1, type=algorithm).hash(PASSWORD)
    with connection() as db:
        db.execute("UPDATE users SET password_hash=%s WHERE id=%s", (encoded, user["id"]))
    response = rust_server.post("/api/services/" + config["id"] + "/unlock", headers=auth(owner), json={"password": PASSWORD})
    assert response.status_code == 200, response.text
    with connection() as db:
        assert db.execute("SELECT password_hash FROM users WHERE id=%s", (user["id"],)).fetchone()["password_hash"] == encoded


def test_native_unlock_rejects_excessive_hash_work_without_allocating_it(rust_server, monkeypatch):
    owner, user, config = setup_service(monkeypatch)
    with connection() as db:
        original = db.execute("SELECT password_hash FROM users WHERE id=%s", (user["id"],)).fetchone()["password_hash"]
        fields = original.split("$")
        fields[3] = "m=4294967295,t=4294967295,p=4"
        db.execute("UPDATE users SET password_hash=%s WHERE id=%s", ("$".join(fields), user["id"]))
    started = monotonic()
    response = rust_server.post("/api/services/" + config["id"] + "/unlock", headers=auth(owner), json={"password": PASSWORD})
    assert response.status_code == 403 and monotonic() - started < 1
