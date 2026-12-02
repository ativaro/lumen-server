"""Routines use one native core across the app, task tools and paired MCP."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools, invoke, receipt, running
import tool_dispatch as assistant_tools
import paired_mcp as mcp
import native_tool as rust_tools
from database import connection
from paired_mcp import token_user
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def test_native_routine_tools_keep_preparation_paused_and_idempotent():
    assert all(assistant_tools.TOOLS[name]["native"] for name in ("lumen_routine_preview", "lumen_routine_prepare"))
    owner, user = account()
    task = running(owner, user)
    args = {"name": "A considered reminder", "cron": "0 9 * * *"}
    preview = invoke(task, "lumen_routine_preview", args)
    assert preview["writes"] is False and len(preview["next_runs"]) == 3
    call = receipt(task, "lumen_routine_prepare", args)
    first = assistant_tools.invoke(task, "lumen_routine_prepare", args, call)
    again = assistant_tools.invoke(task, "lumen_routine_prepare", args, call)
    assert first["id"] == again["id"] and not again["enabled"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 1


def test_native_routine_prepare_can_wait_for_an_outside_event_or_a_change():
    owner, user = account()
    task = running(owner, user)
    for start in ("external", "document.changed", "file.created"):
        saved = invoke(task, "lumen_routine_prepare", {"name": "Waits for " + start, "prompt": "Say so.", "trigger": start})
        assert saved["trigger"] == start and saved["kind"] == "assistant" and not saved["enabled"]
    # An event routine prepared in a conversation has no key yet: the owner creates it on the routine's page.
    listed = {row["trigger"]: row for row in owner.get("/api/routines").json()}
    assert listed["external"]["event_key"] is False and not listed["external"]["enabled"]
    for wrong in ("interval", "anything", 3):
        with pytest.raises(HTTPException) as refused:
            invoke(task, "lumen_routine_prepare", {"name": "Refused", "trigger": wrong})
        assert refused.value.status_code in (400, 422)
    with pytest.raises(HTTPException) as preview:
        invoke(task, "lumen_routine_preview", {"name": "Preview", "trigger": "external"})
    assert preview.value.status_code in (400, 422)
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 3


def test_native_routine_mcp_uses_the_same_revision_controls():
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        preview = mcp.lumen_server_routine_preview("MCP")
        assert preview["writes"] is False
        # A routine is prepared paused and waits for her, so it stays on this access. Nobody watches it: replacing what
        # stands and releasing it (it would then run by itself) are refused, with the way out.
        saved = mcp.lumen_server_routine_create("MCP")
        assert not saved["enabled"]
        mcp.unwatched(mcp.lumen_server_routine_edit, saved["id"], 1, "Edited")
        mcp.unwatched(mcp.lumen_server_routine_enable, saved["id"], 1, True)
        [listed] = mcp.lumen_server_routines()
        assert (listed["name"], listed["revision"], listed["enabled"]) == ("MCP", 1, False)
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        with pytest.raises(HTTPException) as denied:
            rust_tools._run("lumen_server_routine_create", {"device": device["id"], "name": "lumen_server_routine_create", "operation_id": str(uuid4()), "arguments": {"name": "Denied"}})
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_native_routine_prepare_does_not_disclose_private_sources_to_a_shared_task():
    from test_account_sync import share
    owner, user = account()
    _, member = account()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Private", "body": "Private evidence", "ai_allowed": True}).json()
    task = running(owner, user, destination=share(user, member))
    with pytest.raises(HTTPException) as denied:
        invoke(task, "lumen_routine_prepare", {"name": "No disclosure", "source_ids": [source["id"]]})
    assert denied.value.status_code == 403
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM routines").fetchone()


def test_native_mcp_create_replay_is_one_row_and_rechecks_sources():
    owner, user = account()
    source = owner.post("/api/documents", json={"kind": "note", "title": "Source", "body": "Allowed", "ai_allowed": True}).json()
    device = owner.post("/api/devices", json={"name": "Routine MCP", "capabilities": ["tasks", "notes"]}).json()
    name = "lumen_server_routine_create"
    request = {"device": device["id"], "name": name, "operation_id": str(uuid4()), "arguments": {"name": "Once", "source_ids": [source["id"]]}}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: rust_tools._run(name, request), range(2)))
    first = results[0]
    assert results[1]["id"] == first["id"]
    assert rust_tools._run(name, request)["id"] == first["id"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 1
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
    with pytest.raises(HTTPException) as denied:
        rust_tools._run(name, request)
    assert denied.value.status_code == 403
