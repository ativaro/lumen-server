"""Native short-lived service grants use existing account hashes and credentials."""
from time import monotonic
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path

import pytest
from argon2 import PasswordHasher, Type

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_service_access import setup_service, SECRET

pytestmark = pytest.mark.usefixtures("isolated_database")
PASSWORD = "a sufficiently long test phrase"


def test_retired_generic_services_and_bridge_approvals_have_no_python_http_owner():
    from scripts.backend_inventory import effective_routes
    from gateway_app import app
    assert not any(
        route.endpoint.__module__ == "server.service_access"
        or route.path.startswith("/bridge/tasks/") and "/approvals" in route.path
        for route in effective_routes(app.routes) if hasattr(route, "endpoint")
    )


def test_native_service_proxy_does_not_capture_other_service_apis():
    import re
    config = (Path(__file__).parents[1] / "deploy/Caddyfile").read_text()
    match = re.search(r"path_regexp native_services (\S+)", config)
    assert match, "Native generic service proxy is missing"
    pattern = re.compile(match[1])
    identity = str(uuid4())
    for path in ("/api/services", "/api/services/origins", "/api/services/calls", "/api/services/" + identity,
                 "/api/services/" + identity + "/unlock", "/api/services/" + identity + "/calls",
                 "/api/services/calls/" + identity + "/approve", "/api/services/calls/" + identity + "/decline"):
        assert pattern.fullmatch(path), path
    for path in ("/api/services/mcp", "/api/services/mcp/requests/" + identity + "/approve",
                 "/api/services/browser", "/api/services/ssh", "/api/services/" + identity + "/unknown"):
        assert not pattern.fullmatch(path), path


def native_service(rust_server):
    owner, user = account()
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by) VALUES(%s,%s) ON CONFLICT DO NOTHING", ("https://service.test", user["id"]))
    body = {"id": str(uuid4()), "title": "Native test service", "origin": "https://service.test", "token_secret": SECRET,
            "operations": [{"id": "status", "title": "Read status", "path": "/api/status"}]}
    saved = rust_server.post("/api/services", headers=auth(owner), json=body)
    assert saved.status_code == 200, saved.text
    assert SECRET not in saved.text
    return owner, user, body, saved.json()


def test_native_save_preserves_encryption_and_unlocks_current_revision(rust_server):
    from server.service_access import config as decrypt
    owner, user, body, saved = native_service(rust_server)
    assert saved["revision"] == 1 and saved["unlocked"] is True
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM service_access WHERE id=%s", (body["id"],)).fetchone()
        assert SECRET not in row["config_cipher"]
        cfg = decrypt(row)
        assert cfg["token_secret"] == SECRET and cfg["operations"][0]["method"] == "GET"
        assert cfg["user_id"] == str(user["id"])
    rust_server.rust_restart()
    assert rust_server.get("/api/services", headers=auth(owner)).json()[0]["unlocked"] is False


def test_native_save_retains_token_only_for_same_authentication(rust_server):
    from server.service_access import config as decrypt
    owner, user, body, _ = native_service(rust_server)
    changed = {**body, "revision": 1, "title": "Renamed", "token_secret": ""}
    result = rust_server.post("/api/services", headers=auth(owner), json=changed)
    assert result.status_code == 200, result.text
    assert result.json()["revision"] == 2 and result.json()["unlocked"] is True
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM service_access WHERE id=%s", (body["id"],)).fetchone()
        cipher = row["config_cipher"]
        assert decrypt(row)["token_secret"] == SECRET
    rejected = rust_server.post("/api/services", headers=auth(owner), json={**changed, "revision": 2, "auth": "api_key"})
    assert rejected.status_code == 400
    with connection(user["id"]) as db:
        assert db.execute("SELECT config_cipher FROM service_access WHERE id=%s", (body["id"],)).fetchone()["config_cipher"] == cipher
    accepted = rust_server.post("/api/services", headers=auth(owner), json={**changed, "revision": 2, "auth": "token_pair", "token_id": "native-id", "token_secret": SECRET})
    assert accepted.status_code == 200, accepted.text


def test_native_save_current_owner_revision_and_concurrent_updates(rust_server):
    owner, user, body, _ = native_service(rust_server)
    other, _ = account()
    denied = rust_server.post("/api/services", headers=auth(other), json=body)
    assert denied.status_code in (403, 409), denied.text
    assert rust_server.get("/api/services", headers=auth(other)).json() == []
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda title: rust_server.post("/api/services", headers=auth(owner), json={**body, "revision": 1, "title": title}), ["First", "Second"]))
    assert sorted(r.status_code for r in responses) == [200, 409], [r.text for r in responses]
    listing = rust_server.get("/api/services", headers=auth(owner)).json()
    assert len(listing) == 1 and listing[0]["revision"] == 2
    rust_server.delete("/api/services/" + body["id"], headers=auth(owner)).raise_for_status()
    restored = rust_server.post("/api/services", headers=auth(owner), json={**body, "revision": 2})
    assert restored.status_code == 200 and restored.json()["revision"] == 3


@pytest.mark.parametrize("change", [
    {"revision": True}, {"revision": -1}, {"revision": 2147483647}, {"title": ""},
    {"origin": "https://service.test/path"}, {"origin": "https://unapproved.test"},
    {"header": "Authorization\r\nInjected: bad"}, {"token_secret": "short"}, {"token_secret": "bad\n" * 10},
    {"unknown": SECRET}, {"operations": []}, {"operations": [{"id": "status", "title": "Status", "path": "/api/%2e%2e/admin"}]},
    {"operations": [{"id": "status", "title": "Status", "path": "/%2fother.test"}]},
    {"operations": [{"id": "status", "title": "Status", "path": "/api/%00"}]},
])
def test_native_service_invalid_input_has_no_side_effect(rust_server, change):
    owner, user, body, _ = native_service(rust_server)
    with connection(user["id"]) as db:
        before = db.execute("SELECT config_cipher FROM service_access WHERE id=%s", (body["id"],)).fetchone()["config_cipher"]
    response = rust_server.post("/api/services", headers=auth(owner), json={**body, "revision": 1, **change})
    assert response.status_code in (400, 403, 422), response.text
    assert SECRET not in response.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT config_cipher FROM service_access WHERE id=%s", (body["id"],)).fetchone()["config_cipher"] == before


def test_native_save_counts_reactivation_against_quota(rust_server):
    owner, _, body, _ = native_service(rust_server)
    for _ in range(49):
        rust_server.post("/api/services", headers=auth(owner), json={**body, "id": str(uuid4())}).raise_for_status()
    assert rust_server.post("/api/services", headers=auth(owner), json={**body, "id": str(uuid4())}).status_code == 429
    rust_server.delete("/api/services/" + body["id"], headers=auth(owner)).raise_for_status()
    rust_server.post("/api/services", headers=auth(owner), json={**body, "id": str(uuid4())}).raise_for_status()
    assert rust_server.post("/api/services", headers=auth(owner), json={**body, "revision": 1}).status_code == 429
    assert len(rust_server.get("/api/services", headers=auth(owner)).json()) == 50


def test_missing_key_with_foreign_ciphertext_is_not_replaced(rust_server):
    owner, _, body, _ = native_service(rust_server)
    other, _ = account()
    path = Path(os.environ["LUMEN_SERVICE_KEY_FILE"])
    held = path.with_suffix(".held-test")
    path.rename(held)
    try:
        response = rust_server.post("/api/services", headers=auth(other), json={**body, "id": str(uuid4())})
        assert response.status_code == 423, response.text
        assert not path.exists()
    finally:
        held.rename(path)
    assert rust_server.get("/api/services", headers=auth(owner)).status_code == 200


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
