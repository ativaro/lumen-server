"""Routine changes use native authorization and retain the existing stored format."""
import pytest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database")


def body(**changes):
    return {"name": "A useful check", "kind": "assistant", "prompt": "Summarize selected notes", **changes}


def test_native_routine_create_edit_and_revision_conflict(rust_server):
    owner, _ = account()
    saved = rust_server.post("/api/routines", headers=auth(owner), json=body())
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row["revision"] == 1 and not row["enabled"] and row["can_write"]
    assert "data_owner" not in row
    path = "/api/routines/" + row["id"]
    edited = rust_server.put(path, headers=auth(owner), json=body(name="Edited", revision=1))
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] == 2 and edited.json()["name"] == "Edited"
    assert rust_server.put(path, headers=auth(owner), json=body(revision=1)).status_code == 409
    assert rust_server.patch(path, headers=auth(owner), json={"enabled": True, "revision": 2}).status_code == 200
    assert rust_server.patch(path, headers=auth(owner), json={"enabled": False, "revision": 2}).status_code == 409
    assert rust_server.delete(path, headers=auth(owner)).status_code == 200


@pytest.mark.parametrize("changes", [
    {"name": ""}, {"name": "x" * 101}, {"kind": "unknown"}, {"prompt": "x" * 20001},
    {"trigger": "unknown"}, {"interval_minutes": 14}, {"interval_minutes": 525601},
    {"quiet_start": -1}, {"quiet_end": 24}, {"timezone": "No/Such_Zone"},
    {"cron": "invalid"}, {"cron": "0 0 * * * *"}, {"cron": "* * * * *", "trigger": "schedule"},
    {"source_ids": [str(uuid4()) for _ in range(21)]}, {"unknown": "value"},
    {"kind": "household_check", "source_ids": [str(uuid4())]},
    {"kind": "summary", "service_ids": [str(uuid4())]},
])
def test_native_invalid_routine_has_no_side_effect(rust_server, changes):
    owner, user = account()
    for path in ["/api/routines", "/api/routines/preview"]:
        result = rust_server.post(path, headers=auth(owner), json=body(**changes))
        assert result.status_code == 422, result.text
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM routines").fetchone()
        assert not db.execute("SELECT 1 FROM tasks").fetchone()


def test_native_preview_does_not_save_or_execute(rust_server):
    owner, user = account()
    result = rust_server.post("/api/routines/preview", headers=auth(owner), json=body(trigger="schedule", cron="0 9 * * MON-FRI"))
    assert result.status_code == 200, result.text
    value = result.json()
    dates = [datetime.fromisoformat(v) for v in value["next_runs"]]
    assert len(dates) == 3 and dates == sorted(dates) and dates[0] > datetime.now(timezone.utc)
    assert not value["writes"] and value["location"] == "server" and value["daily_budget"] > 0
    assert value["service_refs"] == [] and value["max_parallel"] == 1
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM routines").fetchone()
        assert not db.execute("SELECT 1 FROM tasks").fetchone()


def test_native_enable_rechecks_note_consent_and_owner(rust_server):
    owner, user = account()
    other, _ = account()
    note = owner.post("/api/documents", json={"kind": "note", "title": "Selected", "body": "Evidence", "ai_allowed": True}).json()
    args = body(source_ids=[note["id"]])
    saved = rust_server.post("/api/routines", headers=auth(owner), json=args)
    assert saved.status_code == 200, saved.text
    path = "/api/routines/" + saved.json()["id"]
    assert rust_server.post("/api/routines", headers=auth(other), json=args).status_code == 403
    assert rust_server.patch(path, headers=auth(other), json={"enabled": True, "revision": 1}).status_code == 404
    assert rust_server.delete(path, headers=auth(other)).status_code == 404
    with connection(user["id"]) as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
    assert rust_server.patch(path, headers=auth(owner), json={"enabled": True, "revision": 1}).status_code == 403
    assert rust_server.put(path, headers=auth(owner), json={**args, "revision": 1}).status_code == 403
    with connection(user["id"]) as db:
        row = db.execute("SELECT enabled,revision FROM routines WHERE id=%s", (saved.json()["id"],)).fetchone()
        assert row == {"enabled": False, "revision": 1}


def test_native_mobile_routine_needs_selected_source_area(rust_server):
    from test_mobile_scopes import paired_mobile
    owner, user, mobile, device = paired_mobile()
    note = owner.post("/api/documents", json={"kind": "note", "title": "Source", "body": "Allowed", "ai_allowed": True}).json()
    access = "/api/devices/" + device + "/data-access"
    revision = owner.get(access).json()["revision"]
    owner.put(access, json={"areas": ["tasks"], "revision": revision}).raise_for_status()
    result = rust_server.post("/api/routines", headers=auth(mobile), json=body(source_ids=[note["id"]]))
    assert result.status_code == 403, result.text
    result = rust_server.post("/api/routines", headers=auth(mobile), json=body(kind="household_check"))
    assert result.status_code == 403, result.text
    revision = owner.get(access).json()["revision"]
    owner.put(access, json={"areas": ["tasks", "notes"], "revision": revision}).raise_for_status()
    result = rust_server.post("/api/routines", headers=auth(mobile), json=body(source_ids=[note["id"]]))
    assert result.status_code == 200, result.text


def test_native_routine_concurrent_edit_preserves_one_revision(rust_server):
    owner, _ = account()
    saved = rust_server.post("/api/routines", headers=auth(owner), json=body()).json()
    path = "/api/routines/" + saved["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda name: rust_server.put(path, headers=auth(owner), json=body(name=name, revision=1)), ["First", "Second"]))
    assert sorted(v.status_code for v in results) == [200, 409], [v.text for v in results]
    assert rust_server.get("/api/routines", headers=auth(owner)).json()[0]["revision"] == 2


def test_native_enable_uses_current_permanent_service_revision(rust_server):
    from test_rust_service_grants import native_service
    owner, user, config, service = native_service(rust_server)
    args = body(service_ids=[service["id"]])
    denied = rust_server.post("/api/routines", headers=auth(owner), json=args)
    assert denied.status_code == 403, denied.text
    updated = rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 1, "always_on": True}).json()
    created = rust_server.post("/api/routines", headers=auth(owner), json=args)
    assert created.status_code == 200, created.text
    row = created.json()
    assert row["service_refs"] == [{"id": service["id"], "revision": updated["revision"]}]
    changed = rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 2, "always_on": True, "title": "Changed"})
    assert changed.status_code == 200, changed.text
    result = rust_server.patch("/api/routines/" + row["id"], headers=auth(owner), json={"enabled": True, "revision": 1})
    assert result.status_code == 409, result.text


def test_native_code_plan_requires_future_start_and_separate_editor(rust_server):
    from psycopg.types.json import Jsonb
    owner, user = account()
    row = rust_server.post("/api/routines", headers=auth(owner), json=body()).json()
    path = "/api/routines/" + row["id"]
    clock = {"kind": "once", "date": "2000-01-01", "time": "09:00", "days": [0], "month_day": 1, "minutes": 60}
    with connection(user["id"]) as db:
        db.execute("UPDATE routines SET code_plan=%s WHERE id=%s", (Jsonb({"clock": clock}), row["id"]))
    result = rust_server.patch(path, headers=auth(owner), json={"enabled": True, "revision": 1})
    assert result.status_code == 422, result.text
    assert rust_server.put(path, headers=auth(owner), json=body(revision=1)).status_code == 409
    with connection(user["id"]) as db:
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (row["id"],)).fetchone()["enabled"]


def test_native_project_watch_is_not_changed_by_routine_editor(rust_server):
    owner, user = account()
    row = rust_server.post("/api/routines", headers=auth(owner), json=body()).json()
    path = "/api/routines/" + row["id"]
    with connection(user["id"]) as db:
        db.execute("UPDATE routines SET watch_project=true WHERE id=%s", (row["id"],))
    assert rust_server.patch(path, headers=auth(owner), json={"enabled": True, "revision": 1}).status_code == 400
    assert rust_server.put(path, headers=auth(owner), json=body(revision=1)).status_code == 409
    assert rust_server.delete(path, headers=auth(owner)).status_code == 400
    with connection(user["id"]) as db:
        assert db.execute("SELECT revision FROM routines WHERE id=%s", (row["id"],)).fetchone()["revision"] == 1


def test_native_archived_code_binding_cannot_be_enabled(rust_server):
    from psycopg.types.json import Jsonb
    owner, user = account()
    row = rust_server.post("/api/routines", headers=auth(owner), json=body()).json()
    with connection(user["id"]) as db:
        db.execute("INSERT INTO code_library(owner_id,kind,title,definition,archived) VALUES(%s,'automation','Archived routine',%s,true)",
                   (user["id"], Jsonb({"routine_id": row["id"]})))
    result = rust_server.patch("/api/routines/" + row["id"], headers=auth(owner), json={"enabled": True, "revision": 1})
    assert result.status_code == 409, result.text
    with connection(user["id"]) as db:
        assert not db.execute("SELECT enabled FROM routines WHERE id=%s", (row["id"],)).fetchone()["enabled"]


def test_native_routine_writes_require_csrf_and_current_login(rust_server):
    owner, _ = account()
    headers = auth(owner)
    headers.pop("X-Lumen-CSRF")
    assert rust_server.post("/api/routines", headers=headers, json=body()).status_code == 403
    assert rust_server.post("/api/routines", headers={"Origin": "http://testserver"}, json=body()).status_code == 401
    row = rust_server.post("/api/routines", headers=auth(owner), json=body()).json()
    previous = auth(owner)
    owner.post("/api/auth/logout").raise_for_status()
    assert rust_server.delete("/api/routines/" + row["id"], headers=previous).status_code == 401


@pytest.mark.parametrize("scenario", [
    "test_preview_has_no_effect_and_edit_invalidates_old_revision",
    "test_dst_duplicate_slot_two_schedulers_and_pause_before_execution",
])
def test_existing_routine_contracts_through_native_controls(rust_server, monkeypatch, scenario):
    import httpx
    from starlette.testclient import TestClient
    import test_routine_recovery
    original = TestClient.request
    def route(client, method, url, **kwargs):
        if not str(url).startswith("/api/routines"):
            return original(client, method, url, **kwargs)
        headers = httpx.Headers(client.headers)
        if cookie := client.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + cookie
        headers.update(kwargs.get("headers") or {})
        return rust_server.request(method, url, headers=headers, **{k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content")})
    monkeypatch.setattr(TestClient, "request", route)
    getattr(test_routine_recovery, scenario)(None)
