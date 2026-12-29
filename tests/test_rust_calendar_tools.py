"""Real task receipts and paired-device MCP calls share native calendar owners."""

from uuid import uuid4

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools, running, receipt
import tool_dispatch as assistant_tools
import paired_mcp as mcp
from database import connection
from paired_mcp import token_user
from test_auth import account
from test_calendar import dav_server as dav_server
from test_calendar_sharing import event_body
from test_rust_calendar_remote import calendar_account as calendar_account


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def invoke(task, name, arguments, call=None):
    return assistant_tools.invoke(task, name, arguments, call or receipt(task, name, arguments))


def test_native_calendar_task_read_search_and_changes(drive_tools):
    owner, user = account()
    identity = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Tool calendar"}).json()[
        "id"
    ]
    event = event_body()
    assert owner.post("/api/calendar/local/" + identity + "/events", json=event).status_code == 200
    task = running(owner, user)
    assert any(row["id"] == identity for row in invoke(task, "lumen_inbox_calendars", {}))
    rows = invoke(
        task,
        "lumen_inbox_calendar_events",
        {"calendar_id": identity, "start": "2026-10-01", "end": "2026-11-01"},
    )
    assert [row["id"] for row in rows["items"]] == [event["id"]]
    filters = {"calendars": [identity], "start": "2026-10-01", "end": "2026-10-03"}
    assert (
        invoke(task, "lumen_inbox_calendar_search", {"filters": {**filters, "query": "missing"}})["total"]
        == 0
    )
    assert invoke(task, "lumen_inbox_calendar_availability", {"filters": filters})["complete"]
    args = {
        "calendar_id": identity,
        "title": "Task appointment",
        "start": "2026-11-01T08:00:00Z",
        "end": "2026-11-01T09:00:00Z",
    }
    # A run that has read her calendar waits for her; one that read nothing writes at once.
    task = running(owner, user)
    call = receipt(task, "lumen_inbox_calendar_propose", args)
    added = invoke(task, "lumen_inbox_calendar_propose", args, call)
    assert added["id"] == str(call) and added["revision"] == 1
    assert invoke(task, "lumen_inbox_calendar_propose", args, call) == added
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_calendar_events").fetchone()["n"] == 2
    change = {"calendar_id": identity, "change": {"event": {**event, "revision": 1, "title": "Reviewed edit"}}}
    assert invoke(task, "lumen_inbox_calendar_edit", change)["revision"] == 2
    assert owner.get("/api/calendar/local/" + identity + "/events/" + event["id"]).json()["title"] == "Reviewed edit"
    other, foreign = account()
    denied = running(other, foreign)
    with pytest.raises(HTTPException) as failure:
        invoke(
            denied,
            "lumen_inbox_calendar_events",
            {"calendar_id": identity, "start": "2026-10-01", "end": "2026-11-01"},
        )
    assert failure.value.status_code == 404


def test_native_calendar_device_permissions_and_no_change_without_task(drive_tools):
    owner, _ = account()
    identity = owner.post(
        "/api/calendar/local", json={"id": str(uuid4()), "title": "Device calendar"}
    ).json()["id"]
    device = owner.post("/api/devices", json={"name": "Calendar fixture", "capabilities": ["inbox"]}).json()
    context = mcp.caller.set(token_user(device["token"]))
    try:
        assert [row["id"] for row in mcp.lumen_inbox_calendars()] == [identity]
        with pytest.raises(HTTPException) as refused:
            mcp.lumen_inbox_calendar_propose(str(uuid4()), identity, "From MCP", "2026-11-02", "2026-11-03")
        assert refused.value.status_code == 403
        assert mcp.lumen_inbox_calendar_events(identity, "2026-11-01", "2026-11-04")["items"] == []
        owner.put(
            "/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}
        ).raise_for_status()
        with pytest.raises(HTTPException) as failure:
            mcp.lumen_inbox_calendars()
        assert failure.value.status_code == 403
    finally:
        mcp.caller.reset(context)


def test_native_connected_tools_use_real_provider_and_change_nothing_without_task(calendar_account, drive_tools):
    owner, user, saved, peer = calendar_account
    task = running(owner, user)
    assert [row["id"] for row in invoke(task, "lumen_calendar_accounts", {})] == [saved["id"]]
    calendars = invoke(task, "lumen_calendars_list", {"account_id": saved["id"]})
    assert calendars[0]["path"] == "/cal/"
    device = owner.post(
        "/api/devices", json={"name": "Connected calendar fixture", "capabilities": ["inbox"]}
    ).json()
    context = mcp.caller.set(token_user(device["token"]))
    try:
        rows = mcp.lumen_calendar_events(saved["id"], "/cal/", "2026-10-01", "2026-11-01")
        assert rows and rows[0]["title"] == "Expanded occurrence"
        with pytest.raises(HTTPException) as refused:
            mcp.lumen_calendar_propose(str(uuid4()), saved["id"], "/cal/", "From MCP", "2026-11-02", "2026-11-03")
        assert refused.value.status_code == 403 and not peer["writes"]
    finally:
        mcp.caller.reset(context)


def test_native_calendar_tool_returns_complete_large_page(drive_tools):
    import json
    import time

    owner, user = account()
    calendar = owner.post(
        "/api/calendar/local", json={"id": str(uuid4()), "title": "Large calendar page"}
    ).json()["id"]
    event = {**event_body(), "description": "🌿 detail " * 1000}
    assert owner.post("/api/calendar/local/" + calendar + "/events", json=event).status_code == 200
    with connection(user["id"]) as db:
        db.execute(
            """INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at)
                      SELECT gen_random_uuid(),calendar_id,creator_id,payload,starts_at,ends_at
                      FROM inbox_calendar_events CROSS JOIN generate_series(1,119) WHERE id=%s""",
            (event["id"],),
        )
    started = time.monotonic()
    page = invoke(
        running(owner, user),
        "lumen_inbox_calendar_events",
        {"calendar_id": calendar, "start": "2026-10-01", "end": "2026-11-01"},
    )
    assert len(page["items"]) == 120 and page["next"] is None
    assert all(row["description"] == event["description"] for row in page["items"])
    assert len(json.dumps(page, ensure_ascii=False).encode()) > 1024 * 1024
    assert time.monotonic() - started < 2
