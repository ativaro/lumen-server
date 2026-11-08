"""Persisted native tool receipts and paired MCP share notification publication."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server.devices import token_user

from rust_tool_fixture import drive_tools as drive_tools, running, receipt
from server import assistant_tools, mcp
from server.db import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def invoke(task, arguments):
    return assistant_tools.invoke(task, "lumen_notification_send", arguments,
                                  receipt(task, "lumen_notification_send", arguments))


def test_native_publication_updates_one_task_card_and_retains_read_state_on_retry():
    assert assistant_tools.TOOLS["lumen_notification_send"]["native"]
    owner, user = account()
    task = running(owner, user)
    args = {"kind": "result", "title": "Requested summary", "body": "Native publication"}
    first = invoke(task, args)
    assert first["origin"] == {"kind": "task", "id": str(task["id"])}
    assert first["task_id"] == str(task["id"]) and first["eligible_mobile_devices"] == 0
    owner.post("/api/notifications/" + str(first["id"]), json={"revision": first["state_revision"], "read": True}).raise_for_status()
    repeated = invoke(task, args)
    assert repeated["id"] == first["id"] and repeated["read"]
    updated = invoke(task, {**args, "body": "Updated summary"})
    assert updated["id"] == first["id"] and not updated["read"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"] == 1


def test_native_mcp_send_is_owned_idempotent_and_needs_no_task_permission():
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Notification receiver", "capabilities": ["notifications"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        key = str(uuid4())
        first = mcp.lumen_notification_send("result", "Selected result", "One message", key)
        assert first["user_id"] == str(user["id"]) and first["task_id"] is None
        repeated = mcp.lumen_notification_send("result", "Selected result", "One message", key)
        assert repeated["id"] == first["id"]
        with pytest.raises(HTTPException) as invalid:
            mcp.lumen_notification_send("decision", "Not an approval", "No action", str(uuid4()))
        assert invalid.value.status_code == 422
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_notification_send("result", "Denied", "Revoked", str(uuid4()))
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_native_mcp_cannot_reference_another_accounts_task():
    owner, user = account()
    other, stranger = account()
    foreign = running(other, stranger)
    device = owner.post("/api/devices", json={"name": "Own messages", "capabilities": ["notifications", "tasks"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_notification_send("result", "No foreign task", "Denied", str(uuid4()), str(foreign["id"]))
        assert denied.value.status_code in (403, 404)
        with connection(user["id"]) as db:
            assert not db.execute("SELECT 1 FROM notifications").fetchone()
    finally:
        mcp.caller.reset(marker)


def test_native_send_rejects_shared_conversation_disclosure():
    from test_account_sync import share
    owner, user = account()
    _, other = account()
    project = share(user, other)
    task = running(owner, user, destination=project)
    with pytest.raises(HTTPException) as denied:
        invoke(task, {"kind": "result", "title": "Private inbox", "body": "Must not send"})
    assert denied.value.status_code == 403
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM notifications").fetchone()
