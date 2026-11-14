"""Notification run links revalidate stored input references for both reader and origin."""
import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import notification_fixtures as notifications
from database import connection
from test_auth import account
from test_code_blocks import make
from test_desktop_code_tool_runs import note
from test_rust_api import auth, rust_server as rust_server
from test_code_runtime_v3 import entry
from code_plans import node, plan
from test_rust_code_events import event_account as event_account

pytestmark = pytest.mark.usefixtures("isolated_database")


def saved_result(owner, user, item, client=None):
    client = client or owner
    run = client.post("/api/code-library/" + item["id"] + "/block-runs", json={
        "revision": item["revision"], "testing": False, "idempotency_key": str(uuid4()),
        "input": "" if json.loads(item["definition"]["flow"])["version"] == 3 else "Chosen input",
    })
    assert run.status_code == 200, run.text
    run = run.json()
    value = {**run["value"], "text": "Visible result 2819"}
    with connection(user["id"]) as db:
        db.execute("UPDATE code_block_runs SET state='completed',value=%s WHERE id=%s", (Jsonb(value), run["id"]))
        identifier = notifications.publish(db, user["id"], user["data_owner"], "Code result", kind="result",
                                          origin={"kind": "code_run", "id": run["id"]})
    return run, "/api/notifications/" + str(identifier) + "/run"


def test_native_notification_run_uses_actual_result_and_owner(rust_server):
    owner, user = account()
    item = make(owner, [("manual", ""), ("notify", "")])
    run, path = saved_result(owner, user, item)
    response = rust_server.get(path, headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json() == {"id": run["id"], "entry_id": item["id"], "state": "completed", "updated": response.json()["updated"], "result": "Visible result 2819"}
    assert response.json() == owner.get(path).json()
    other, _ = account()
    assert rust_server.get(path, headers=auth(other)).status_code == 404


def test_native_notification_run_hides_revoked_note_source(rust_server):
    owner, user = account()
    source = note(owner)
    ref = {"kind": "note", "id": source["id"], "revision": source["revision"], "mode": "reference"}
    item = make(owner, [("manual", ""), ("read_file", json.dumps(ref)), ("notify", "")])
    _, path = saved_result(owner, user, item)
    assert rust_server.get(path, headers=auth(owner)).status_code == 200
    owner.patch("/api/documents/" + source["id"], json={**source, "ai_allowed": False}).raise_for_status()
    response = rust_server.get(path, headers=auth(owner))
    assert response.status_code == 403 and "Visible result" not in response.text


def test_typed_note_reference_rechecks_source_and_keeps_stored_result(rust_server):
    owner, user = account()
    source = note(owner)
    item = entry(owner, plan({"kind": "file", "ref": {"kind": "note", "id": source["id"], "revision": source["revision"], "mode": "reference"}}, node("notify")))
    run, path = saved_result(owner, user, item)
    assert rust_server.get(path, headers=auth(owner)).json()["result"] == "Visible result 2819"
    owner.patch("/api/documents/" + source["id"], json={**source, "ai_allowed": False}).raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).status_code == 403
    with connection(user["id"]) as db:
        assert db.execute("SELECT value->>'text' AS text FROM code_block_runs WHERE id=%s", (run["id"],)).fetchone()["text"] == "Visible result 2819"


def test_current_mobile_grants_control_result_visibility(rust_server):
    from code_fixtures import credential, grant_native
    owner, user = account()
    source = note(owner)
    item = make(owner, [("manual", ""), ("read_file", json.dumps({"kind": "note", "id": source["id"], "revision": 1, "mode": "reference"})), ("notify", "")])
    _, path = saved_result(owner, user, item)
    phone, profile, _ = credential((owner, user), "mobile", ["notifications", "code", "tasks", "notes"])
    response = rust_server.get(path, headers=auth(phone))
    assert response.status_code == 200, response.text
    grant_native(owner, profile["device_id"], ["notifications", "code", "tasks"])
    assert rust_server.get(path, headers=auth(phone)).status_code == 403
    grant_native(owner, profile["device_id"], ["notifications", "tasks", "notes"])
    assert rust_server.get(path, headers=auth(phone)).status_code == 403
    assert rust_server.get(path, headers=auth(owner)).status_code == 200


@pytest.mark.parametrize("null_revision", [False, True])
def test_original_device_revision_cannot_be_recaptured(rust_server, null_revision):
    from test_desktop_code_delegation import environment, revoke_and_regrant
    owner, user, device, _, code, _ = environment()
    item = make(owner, [("manual", ""), ("notify", "")])
    run, path = saved_result(owner, user, item, code)
    assert rust_server.get(path, headers=auth(owner)).status_code == 200
    if null_revision:
        with connection(user["id"]) as db:
            db.execute("UPDATE code_block_runs SET value=jsonb_set(value,'{desktop_code_revision}','null') WHERE id=%s", (run["id"],))
    revoke_and_regrant(owner, device)
    response = rust_server.get(path, headers=auth(owner))
    assert response.status_code == 403 and "Visible result" not in response.text


def test_saved_content_window_rejects_changed_selection(rust_server):
    owner, user = account()
    source = note(owner)
    selected = {"kind": "sources", "scope": "selected", "refs": [{"kind": "note", "id": source["id"]}]}
    item = entry(owner, plan({"kind": "text", "blocks": [selected]}, node("notify")))
    _, path = saved_result(owner, user, item)
    response = rust_server.get(path, headers=auth(owner))
    assert response.status_code == 200, response.text
    owner.patch("/api/documents/" + source["id"], json={**source, "body": "Changed since snapshot"}).raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).status_code == 403


def test_saved_result_does_not_require_retaining_output_write_permission(rust_server):
    from test_projects import collection
    owner, user = account()
    project = collection(owner)["id"]
    item = entry(owner, plan({"kind": "text", "text": "Chosen input"}, node("project_note", {"project_id": project, "revision": 1})))
    _, path = saved_result(owner, user, item)
    assert rust_server.get(path, headers=auth(owner)).status_code == 200
    with connection() as db:
        db.execute("UPDATE project_collections SET archived=true WHERE id=%s", (project,))
    assert rust_server.get(path, headers=auth(owner)).status_code == 200


def test_entry_edit_does_not_rewrite_the_saved_result(rust_server):
    owner, user = account()
    item = make(owner, [("manual", ""), ("notify", "")])
    _, path = saved_result(owner, user, item)
    changed = owner.put("/api/code-library/" + item["id"], json={**{k:item[k] for k in ("kind", "title", "description", "definition", "project_id", "revision")}, "title": "Renamed"})
    changed.raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).json()["result"] == "Visible result 2819"


def test_calendar_event_snapshot_is_rechecked(event_account, rust_server):
    from datetime import datetime, timedelta, timezone
    from test_calendar_sharing import event_body
    owner, user, _ = event_account
    calendar = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Result source"}).json()
    stamp = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=15, minute=0, second=0, microsecond=0)
    body = {**event_body(), "start": stamp.isoformat(), "end": (stamp + timedelta(minutes=30)).isoformat(), "repeat": "none", "timezone": "UTC"}
    events = "/api/calendar/local/" + calendar["id"] + "/events"
    event = owner.post(events, json=body)
    event.raise_for_status()
    event = event.json()
    view = owner.get("/api/calendar/view/" + calendar["id"] + "/events", params={"start": stamp.date().isoformat(), "end": (stamp + timedelta(days=2)).date().isoformat(), "timezone": "UTC"})
    view.raise_for_status()
    sample = view.json()["items"][0]
    source = {"kind": "calendar", "trigger": {"kind": "calendar", "calendar_id": calendar["id"], "event": "upcoming", "minutes": 0, "timezone": "UTC", "sample": {"uid": sample["id"], "start": sample["start"]}}}
    item = entry(owner, plan(source, node("notify")))
    _, path = saved_result(owner, user, item)
    response = rust_server.get(path, headers=auth(owner))
    assert response.status_code == 200, response.text
    owner.put(events + "/" + event["id"], json={**body, "revision": event["revision"], "description": "Changed source"}).raise_for_status()
    response = rust_server.get(path, headers=auth(owner))
    assert response.status_code == 403 and "Visible result" not in response.text
