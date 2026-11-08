"""Notification settings and reminder receipts through the native HTTP owner."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import time

import httpx
import pytest
from starlette.testclient import TestClient

import test_notification_delivery as cases
from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def native_settings(rust_server, monkeypatch):
    original = TestClient.request

    def request(client, method, url, **kwargs):
        if str(url).split("?")[0] in (
            "/api/notifications/delivery", "/api/notifications/preferences", "/api/notifications/reminders",
            "/bridge/notifications/reminders",
        ):
            headers = httpx.Headers(client.headers)
            if cookie := client.cookies.get("lumen_session"):
                headers["Cookie"] = "lumen_session=" + cookie
            headers.update(kwargs.get("headers") or {})
            return rust_server.request(method, url, headers=headers, **{
                k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content")
            })
        return original(client, method, url, **kwargs)

    monkeypatch.setattr(TestClient, "request", request)


def test_existing_delivery_contract(native_settings):
    cases.test_delivery_requires_explicit_choice_and_stale_changes_do_not_overwrite()


def test_existing_pending_delivery_contract(native_settings):
    cases.test_existing_pending_hints_follow_new_quiet_rules_without_resending_history()


def test_existing_reminder_and_proactive_contract(native_settings):
    cases.test_reminder_uses_its_due_time_and_legacy_proactive_switch_matches_delivery()


def test_native_settings_concurrent_and_cross_owner(rust_server):
    owner, user = account()
    stranger, _ = account()
    path = "/api/notifications/delivery"
    old = owner.get(path).json()
    actual = rust_server.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert actual.json() == old
    body = {**old, "timezone": "Europe/Zurich", "modes": {"question": "immediate"}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(lambda _: rust_server.put(path, headers=auth(owner), json=body), range(2)))
    assert sorted(r.status_code for r in result) == [200, 409]
    assert rust_server.get(path, headers=auth(stranger)).json() == old
    for change in ({"revision": True}, {"unknown": 1}, {"quiet_from": True}, {"timezone": "Missing/Zone"},
                   {"modes": {"unexpected": "immediate"}}, {"modes": {"question": "always"}}):
        response = rust_server.put(path, headers=auth(owner), json={**body, **change})
        assert response.status_code == 422, response.text
    assert rust_server.put(path, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json=body).status_code == 403
    assert rust_server.get(path).status_code == 401
    with connection(user["id"]) as db:
        assert db.execute("SELECT revision FROM notification_preferences").fetchone()["revision"] == 1


def test_native_pending_pages_and_retry_reminder(rust_server, record_property):
    owner, user = account()
    path = "/api/notifications/delivery"
    baseline = owner.get(path).json()
    with connection(user["id"]) as db:
        db.execute("""INSERT INTO notifications(user_id,data_owner,title,kind,push_pending)
            SELECT %s,%s,'Pending '||i,'result',true FROM generate_series(1,1001) i""",
                   (user["id"], user["data_owner"]))
    started = time.monotonic()
    response = rust_server.put(path, headers=auth(owner), json={**baseline, "modes": {"result": "inbox"}})
    elapsed = time.monotonic() - started
    record_property("pending_1001_seconds", elapsed)
    assert elapsed < 2, elapsed
    assert response.status_code == 200, response.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE push_pending").fetchone()["n"] == 0
    due = datetime.now(timezone.utc) + timedelta(hours=1)
    body = {"title": "Remember 🌿", "due": due.isoformat(), "idempotency_key": str(uuid4())}
    path = "/api/notifications/reminders"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: rust_server.post(path, headers=auth(owner), json=body), range(2)))
    assert all(r.status_code == 200 for r in results)
    assert results[0].json() == results[1].json()
    assert results[0].json() == owner.post(path, json=body).json()
    changed = rust_server.post(path, headers=auth(owner), json={**body, "title": "Different", "due": (due + timedelta(hours=1)).isoformat()})
    assert changed.json() == results[0].json()
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE reminder_key=%s", (body["idempotency_key"],)).fetchone()["n"] == 1


def test_native_notification_grants_and_revocation(rust_server):
    from server.app import app

    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Reminder test"}).json()
    client = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    headers = dict(client.headers)
    body = {"title": "Remember", "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), "idempotency_key": str(uuid4())}
    assert rust_server.post("/bridge/notifications/reminders", headers=headers, json=body).status_code == 200
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'notifications') WHERE id=%s", (device["id"],))
    assert rust_server.post("/bridge/notifications/reminders", headers=headers, json=body).status_code == 403
    assert rust_server.get("/api/notifications/preferences", headers=headers).status_code == 401
    owner.delete("/api/devices/" + device["id"]).raise_for_status()
    assert rust_server.post("/bridge/notifications/reminders", headers=headers, json=body).status_code == 401


@pytest.mark.parametrize("change", [
    {"title": ""}, {"title": "x" * 301}, {"title": "bad\0text"},
    {"due": "2027-01-01T12:00:00"}, {"due": "2026-01-01T00:00:00Z"},
    {"due": "2035-01-01T00:00:00Z"}, {"idempotency_key": "not-a-uuid"},
    {"owner_user_id": str(uuid4())},
])
def test_native_reminder_validation_has_no_partial_effect(rust_server, change):
    owner, user = account()
    body = {"title": "Remember", "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), "idempotency_key": str(uuid4())}
    result = rust_server.post("/api/notifications/reminders", headers=auth(owner), json={**body, **change})
    assert result.status_code == 422, result.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"] == 0
