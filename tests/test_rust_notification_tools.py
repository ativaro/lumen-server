"""Persisted native tool receipts and paired MCP share notification publication."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from paired_mcp import token_user

from rust_tool_fixture import drive_tools as drive_tools, running, receipt
import tool_dispatch as assistant_tools
import paired_mcp as mcp
from database import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def invoke(task, arguments, name="lumen_notification_send", call_id=None):
    return assistant_tools.invoke(task, name, arguments, call_id or receipt(task, name, arguments))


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


def test_a_run_nobody_watches_speaks_proactively_and_keeps_the_quiet_time():
    """`tasks.watched` decides, never the kind of run: she watches, the notice is hers at once; nobody does, it
    speaks on its own, so her choice for proactive notices holds and the quiet time is kept."""
    from datetime import datetime, timezone
    from accounts import no_quiet, quiet_time

    owner, user = account()
    args = {"kind": "result", "title": "Requested summary", "body": "Native publication"}

    def notice(watched):
        task = running(owner, user)
        with connection(user["id"]) as db:
            db.execute("UPDATE tasks SET watched=%s WHERE id=%s", (watched, task["id"]))
        sent = invoke(task, args)
        with connection(user["id"]) as db:
            return db.execute("SELECT proactive,visible_after>now() AS later FROM notifications WHERE id=%s", (sent["id"],)).fetchone()

    no_quiet(owner)
    assert notice(True) == dict(proactive=False, later=False) and notice(False) == dict(proactive=True, later=False)
    hour = datetime.now(timezone.utc).hour
    quiet_time(user, hour, (hour + 2) % 24, "UTC")
    assert notice(True) == dict(proactive=False, later=False) and notice(False) == dict(proactive=True, later=True)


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
    # The run's own source check ends it before anything is sent to the shared conversation.
    assert denied.value.status_code in (403, 503)
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM notifications").fetchone()


def test_native_list_state_and_reminder_reuse_the_http_domain():
    from datetime import datetime, timedelta, timezone
    names = ("lumen_notifications_list", "lumen_notification_state", "lumen_notification_remind")
    assert all(assistant_tools.TOOLS[name]["native"] for name in names)
    owner, user = account()
    task = running(owner, user)
    message = invoke(task, {"kind": "result", "title": "Read me", "body": "One result"})
    listed = invoke(task, {}, names[0])
    assert listed["unread"] == 1 and listed["items"][0]["id"] == message["id"]
    args = {"identity": message["id"], "revision": message["state_revision"], "read": True}
    changed = invoke(task, args, names[1])
    assert changed["read"] and invoke(task, args, names[1])["state_revision"] == changed["state_revision"]
    due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    args = {"title": "Future reminder", "due": due}
    call_id = receipt(task, names[2], args)
    reminder = invoke(task, args, names[2], call_id)
    assert invoke(task, args, names[2], call_id)["id"] == reminder["id"]
    assert reminder["kind"] == "reminder" and reminder["snoozed_until"] is not None


def test_native_mcp_reads_notices_with_the_permission_and_changes_none():
    from datetime import datetime, timedelta, timezone
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Notifications only", "capabilities": ["notifications"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        key = str(uuid4())
        due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        # Nobody watches this access: a reminder and a change of a notice are refused with the way out.
        mcp.unwatched(mcp.lumen_notification_remind, "Remember this", due, key)
        assert mcp.lumen_notifications_list()["items"] == []
        first = owner.post("/api/notifications/reminders", json={"title": "Remember this", "due": due, "idempotency_key": key}).json()
        listed = mcp.lumen_notifications_list()
        assert listed["items"][0]["id"] == first["id"] and listed["unread"] == 0
        mcp.unwatched(mcp.lumen_notification_state, first["id"], first["state_revision"], snoozed_until="now")
        again = mcp.lumen_notifications_list()
        assert again["items"][0]["snoozed_until"] == listed["items"][0]["snoozed_until"] and again["unread"] == 0
        with connection() as db:
            db.execute("UPDATE devices SET capabilities=ARRAY[]::text[] WHERE id=%s", (device["id"],))
        for action in [lambda: mcp.lumen_notifications_list(),
                       lambda: mcp.lumen_notification_state(first["id"], first["state_revision"], read=True),
                       lambda: mcp.lumen_notification_remind("Denied", due, str(uuid4()))]:
            with pytest.raises(HTTPException) as denied:
                action()
            assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


def test_native_tool_page_is_ascending_bounded_and_private():
    import notification_fixtures as notifications
    owner, user = account()
    _, other = account()
    with connection(user["id"]) as db:
        ids = [notifications.publish(db, user["id"], user["data_owner"], f"Message {i}") for i in range(105)]
    with connection(other["id"]) as db:
        notifications.publish(db, other["id"], other["data_owner"], "Foreign")
    task = running(owner, user)
    first = invoke(task, {}, "lumen_notifications_list")
    # Newest first: a fresh notice is on the first page; next continues with older ones.
    assert [v["id"] for v in first["items"]] == ids[::-1][:100]
    assert first["next"] == ids[5] and first["unread"] == 105
    second = invoke(task, {"after": first["next"]}, "lumen_notifications_list")
    assert [v["id"] for v in second["items"]] == ids[4::-1] and second["next"] is None
    import native_tool as rust_tools
    bad_call = receipt(task, "lumen_notifications_list", {"after": -1})
    with pytest.raises(HTTPException) as invalid:
        rust_tools._run("lumen_notifications_list", dict(task=str(task["id"]), call=str(bad_call), generation=task["generation"]))
    assert invalid.value.status_code == 422


def test_native_state_does_not_accept_an_empty_change_or_approve_a_decision():
    import notification_fixtures as notifications
    owner, user = account()
    task = running(owner, user)
    with connection(user["id"]) as db:
        notification = notifications.publish(db, user["id"], user["data_owner"], "Requires actual approval",
                                             kind="decision", task_id=task["id"], origin={"kind": "task", "id": str(task["id"])})
    for args in [{"identity": notification, "revision": 1},
                 {"identity": notification, "revision": 1, "read": None},
                 {"identity": notification, "revision": 1, "snoozed_until": "2035-01-01T12:00:00Z"}]:
        with pytest.raises(HTTPException) as invalid:
            invoke(task, args, "lumen_notification_state")
        assert invalid.value.status_code == 422
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval' WHERE id=%s", (task["id"],))
    device = owner.post("/api/devices", json={"name": "Reader", "capabilities": ["notifications"]}).json()
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        # A decision is not settled through this access: nobody watches it, and the refusal comes before the tool looks at it.
        mcp.unwatched(mcp.lumen_notification_state, notification, 1, resolved=True)
        with connection(user["id"]) as db:
            assert db.execute("SELECT resolved FROM notifications WHERE id=%s", (notification,)).fetchone()["resolved"] is False
    finally:
        mcp.caller.reset(marker)
