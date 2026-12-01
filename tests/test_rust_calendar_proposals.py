"""Calendar proposals remain private, immutable and explicitly approved."""
from rust_tool_fixture import drive_tools as drive_tools
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

import pytest

import test_calendar_interop as cases
from test_auth import account
from test_calendar_sharing import event_body
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_series import native_calendar as native_calendar
from test_rust_calendar_series import separate_database as separate_database
from database import connection
from test_desktop_inbox import connect
from test_desktop_seat import DECISION, seat


@pytest.mark.parametrize("scenario", [
    "test_native_proposal_preserves_rule_reminder_and_requires_human_review",
    "test_native_edit_proposal_rechecks_revision_before_approval",
])
def test_existing_local_proposal_contract(scenario, native_calendar, drive_tools):
    getattr(cases, scenario)()


def test_native_local_proposal_retry_and_approval(rust_server):
    owner, _ = account()
    foreign, _ = account()
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Review"}).json()
    base = "/api/calendar/local/" + cal["id"]
    body = event_body()
    pending = rust_server.post(base + "/proposals", headers=auth(owner), json=body)
    assert pending.status_code == 200, pending.text
    value = pending.json()
    assert value["state"] == "pending" and value["before"] is None
    assert rust_server.post(base + "/proposals", headers=auth(owner), json=body).json() == value
    assert owner.post(base + "/proposals", json=body).json() == value
    assert owner.get(base + "/events", params={"start": "2026-10-01", "end": "2026-11-01"}).json()["items"] == []
    assert rust_server.get("/api/calendar/proposals", headers=auth(foreign)).json() == []
    path = "/api/calendar/proposals/" + value["id"]
    assert rust_server.post(path + "/approve", headers=auth(foreign)).status_code == 409
    approved = rust_server.post(path + "/approve", headers=auth(owner))
    assert approved.status_code == 200, approved.text
    assert approved.json() == {"id": value["id"], "state": "accepted"}
    assert rust_server.post(path + "/approve", headers=auth(owner)).status_code == 409


def test_native_proposal_expiry_revocation_decline_and_competing_approvals(rust_server):
    owner, _ = account()
    editor, user = account()
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Guarded"}).json()
    base = "/api/calendar/local/" + cal["id"]
    grant = owner.post(base + "/shares", json={"email": user["email"], "role": "editor", "revision": 1}).json()
    editor.post(base + "/membership", json={"grant_id": grant["id"], "action": "accept"}).raise_for_status()
    pending = rust_server.post(base + "/proposals", headers=auth(editor), json=event_body()).json()
    current = owner.get(base + "/shares").json()[0]
    owner.delete(base + "/shares/" + grant["id"], params={"revision": current["revision"]}).raise_for_status()
    assert rust_server.post("/api/calendar/proposals/" + pending["id"] + "/approve", headers=auth(editor)).status_code == 404
    expired = rust_server.post(base + "/proposals", headers=auth(owner), json=event_body()).json()
    with connection() as db:
        db.execute("UPDATE calendar_proposals SET expires=now()-interval '1 minute' WHERE id=%s", (expired["id"],))
    assert rust_server.post("/api/calendar/proposals/" + expired["id"] + "/approve", headers=auth(owner)).status_code == 409
    body = event_body()
    active = rust_server.post(base + "/proposals", headers=auth(owner), json=body).json()
    path = "/api/calendar/proposals/" + active["id"] + "/approve"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(rust_server.post, path, headers=auth(owner)) for _ in range(2)]
        results = [future.result() for future in futures]
    assert sorted(response.status_code for response in results) == [200, 409]
    page = owner.get(base + "/events", params={"start": "2026-10-01", "end": "2026-11-01"}).json()
    assert [row["id"] for row in page["items"]] == [body["id"]]
    assert owner.get(base + "/events/" + body["id"]).json()["title"] == body["title"]
    other = rust_server.post(base + "/proposals", headers=auth(owner), json=event_body()).json()
    path = "/api/calendar/proposals/" + other["id"]
    assert rust_server.post(path + "/decline", headers=auth(owner)).json() == {"ok": True}
    assert rust_server.post(path + "/approve", headers=auth(owner)).status_code == 409


def test_a_desktop_session_approves_a_calendar_proposal_only_with_the_persons_key(rust_server):
    """Review 01.12.2026, M1: a calendar change is written in her name; the Inbox window's session, which a program with
    the device token can issue as well, says yes for her only when it was issued with her own key."""
    owner, user = account()
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Review"}).json()
    value = rust_server.post("/api/calendar/local/" + cal["id"] + "/proposals", headers=auth(owner), json=event_body()).json()
    device, desktop = connect(owner, user, ["inbox"])
    path = "/api/calendar/proposals/" + value["id"]
    denied = rust_server.post(path + "/approve", headers=auth(desktop))
    assert denied.status_code == 403 and DECISION in denied.json()["detail"], denied.text
    assert "Verbindung wiederherstellen" in denied.json()["detail"]
    assert rust_server.get("/api/calendar/proposals", headers=auth(desktop)).json()[0]["state"] == "pending"
    # The refusal changed nothing: the same proposal is still open for the session that carries her key.
    seat(device["id"])
    approved = rust_server.post(path + "/approve", headers=auth(desktop))
    assert approved.status_code == 200 and approved.json() == {"id": value["id"], "state": "accepted"}, approved.text
