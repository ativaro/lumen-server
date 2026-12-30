"""Real TLS discovery with native account edits, bindings and revocation."""
from uuid import uuid4, UUID, uuid5
from concurrent.futures import ThreadPoolExecutor

import pytest

from database import connection
from test_auth import account
from test_calendar import dav_server as dav_server
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account, initial_read


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def test_native_calendar_account_lifecycle_preserves_credentials_and_provider_ids(calendar_account, rust_server):
    owner, user, existing, peer = calendar_account
    body = {"id": str(uuid4()), "title": "Second calendar", "target_id": existing["target_id"], **peer["cfg"], "store_credentials": True}
    created = rust_server.post("/api/calendar/accounts", headers=auth(owner), json=body)
    assert created.status_code == 200, created.text
    saved = created.json()
    assert peer["cfg"]["password"] not in created.text
    initial_read(rust_server, owner, existing["id"])
    initial_read(rust_server, owner, saved["id"])
    repeated = rust_server.post("/api/calendar/accounts", headers=auth(owner), json=body).json()
    assert repeated["checked_at"] and repeated == saved | {"checked_at": repeated["checked_at"]}
    assert rust_server.get("/api/calendar/accounts", headers=auth(owner)).json() == owner.get("/api/calendar/accounts").json()
    path = "/api/calendar/accounts/" + saved["id"]
    settings = rust_server.get(path + "/settings", headers=auth(owner))
    assert settings.status_code == 200, settings.text
    assert settings.json() == owner.get(path + "/settings").json()
    changed = {key: settings.json()[key] for key in ("revision", "title", "target_id", "path", "username")}
    response = rust_server.patch(path + "/settings", headers=auth(owner), json={**changed, "title": "Renamed"})
    assert response.status_code == 200, response.text
    assert response.json()["revision"] == 2 and response.json()["title"] == "Renamed"
    assert rust_server.patch(path + "/settings", headers=auth(owner), json=changed).status_code == 409
    checked = rust_server.post(path + "/check", headers=auth(owner), json={})
    assert checked.status_code == 200, checked.text
    assert checked.json()["connected"] is True
    synced = rust_server.post(path + "/sync", headers=auth(owner), json={})
    assert synced.status_code == 200, synced.text
    overview = rust_server.get("/api/calendar/overview", headers=auth(owner)).json()
    selected = [row for row in overview if row.get("account_id") == saved["id"]]
    assert len(selected) == synced.json()["calendars"] and selected
    with connection(user["id"]) as db:
        rows = db.execute("SELECT id,path FROM calendar_external_collections WHERE account_id=%s", (saved["id"],)).fetchall()
        assert all(row["id"] == uuid5(UUID(saved["id"]), row["path"]) for row in rows)
    first = [row["id"] for row in selected]
    assert rust_server.post(path + "/sync", headers=auth(owner), json={}).status_code == 200
    assert [row["id"] for row in rust_server.get("/api/calendar/overview", headers=auth(owner)).json() if row.get("account_id") == saved["id"]] == first
    foreign, _ = account()
    assert rust_server.get(path + "/settings", headers=auth(foreign)).status_code == 404
    assert rust_server.delete(path, headers=auth(foreign)).status_code == 404
    assert rust_server.delete(path, headers=auth(owner)).json() == {"ok": True}
    assert rust_server.get(path + "/settings", headers=auth(owner)).status_code == 404
    with connection(user["id"]) as db:
        assert db.execute("SELECT config_cipher FROM calendar_accounts WHERE id=%s", (saved["id"],)).fetchone()["config_cipher"] == ""
        assert not db.execute("SELECT 1 FROM calendar_external_collections WHERE account_id=%s AND active", (saved["id"],)).fetchone()
    assert not peer["writes"]


def test_native_changed_calendar_binding_requires_new_secret(calendar_account, rust_server):
    owner, user, saved, peer = calendar_account
    initial_read(rust_server, owner, saved["id"])
    path = "/api/calendar/accounts/" + saved["id"]
    details = owner.get(path + "/settings").json()
    body = {key: details[key] for key in ("title", "revision", "target_id", "path", "username")}
    before = len(peer["data"]["requests"])
    response = rust_server.patch(path + "/settings", headers=auth(owner), json={**body, "path": "/other"})
    assert response.status_code == 422, response.text
    assert owner.get(path + "/settings").json() == details
    response = rust_server.patch(path + "/settings", headers=auth(owner), json={**body, "path": "https://outside.invalid/private", "password": "replacement"})
    assert response.status_code == 422, response.text
    assert len(peer["data"]["requests"]) == before
    response = rust_server.patch(path + "/settings", headers=auth(owner), json={**body, "path": "/other", "password": "replacement"})
    assert response.status_code == 200, response.text
    assert response.json()["revision"] == 2
    assert response.json()["path"] == "/other"
    with connection(user["id"]) as db:
        from service_keys import service_config as credentials
        row = db.execute("SELECT * FROM calendar_accounts WHERE id=%s", (saved["id"],)).fetchone()
        assert credentials(row)["password"] == "replacement"


def test_native_calendar_read_cannot_publish_after_credential_rotation(calendar_account, rust_server):
    owner, _, saved, peer = calendar_account
    initial_read(rust_server, owner, saved["id"])
    path = "/api/calendar/accounts/" + saved["id"]
    details = owner.get(path + "/settings").json()
    body = {key: details[key] for key in ("title", "revision", "target_id", "path", "username")}
    peer["data"]["blocked"] = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(rust_server.get, path + "/events", headers=auth(owner), params={
            "calendar": "/cal/", "start": "2026-10-01", "end": "2026-11-01"})
        try:
            assert peer["data"]["ready"].wait(2)
            response = rust_server.patch(path + "/settings", headers=auth(owner), json={**body, "password": "rotated-secret"})
            assert response.status_code == 200, response.text
        finally:
            peer["data"]["release"].set()
        response = pending.result(timeout=4)
    assert response.status_code == 409, response.text
