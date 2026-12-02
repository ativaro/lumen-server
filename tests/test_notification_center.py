import pytest
from datetime import datetime, timezone, timedelta
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
from test_auth import account
from uuid import uuid4
from rust_tool_fixture import drive_tools as drive_tools, running, receipt


def test_reminder_is_timezone_bound_durable_and_idempotent():
    client, user = account()
    body = {
        "title": "Reminder",
        "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "idempotency_key": str(uuid4()),
    }
    first = client.post("/api/notifications/reminders", json=body)
    assert first.status_code == 200
    assert "workspace_id" not in first.json()
    assert client.post("/api/notifications/reminders", json=body).json()["id"] == first.json()["id"]
    assert client.get("/api/notifications").json()["unread"] == 0
    assert (
        client.get("/api/notifications").json()["items"][0]["snoozed_until"] == first.json()["snoozed_until"]
    )
    assert (
        client.post("/api/notifications/reminders", json={**body, "due": "2027-01-01T10:00:00"}).status_code
        == 422
    )
    with connection() as db:
        db.execute(
            "UPDATE notifications SET snoozed_until=now()-interval '1 second' WHERE id=%s",
            (first.json()["id"],),
        )
    assert client.get("/api/notifications").json()["unread"] == 1


def test_inbox_two_devices_web_revision_privacy_and_quiet_delivery():
    web, user = account()
    other, _ = account()
    devices = [web.post("/api/devices", json={"name": name}).json() for name in ("One", "Two")]
    clients = [TestClient(app, headers={"Authorization": "Bearer " + d["token"]}) for d in devices]
    with connection() as db:
        future = db.execute(
            """INSERT INTO notifications(user_id,data_owner,title,visible_after)
            VALUES (%s,%s,'Future',now()+interval '1 hour') RETURNING id""",
            (user["id"], user["data_owner"]),
        ).fetchone()["id"]
        nid = db.execute(
            """INSERT INTO notifications(user_id,data_owner,title)
            VALUES (%s,%s,'Ready') RETURNING id""",
            (user["id"], user["data_owner"]),
        ).fetchone()["id"]
    assert [row["id"] for row in clients[0].get("/bridge/notifications").json()["items"]] == [nid]
    assert other.get("/api/notifications").json()["items"] == []
    assert other.post("/api/notifications/" + str(nid), json={"revision": 1, "read": True}).status_code == 404
    assert clients[0].post("/bridge/ack", json={"notification_id": nid}).status_code == 200
    assert not web.get("/api/notifications").json()["items"][0]["read"]
    result = clients[0].post("/bridge/notifications/" + str(nid), json={"revision": 1, "read": True})
    assert result.status_code == 200 and result.json()["state_revision"] == 2
    assert clients[1].get("/bridge/notifications").json()["items"][0]["read"]
    assert (
        clients[0].post("/bridge/notifications/" + str(nid), json={"revision": 1, "read": True}).status_code
        == 200
    )
    assert (
        clients[1]
        .post("/bridge/notifications/" + str(nid), json={"revision": 1, "archived": True})
        .status_code
        == 409
    )
    due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    assert (
        web.post("/api/notifications/" + str(nid), json={"revision": 2, "snoozed_until": due}).status_code
        == 200
    )
    assert (
        web.post("/api/notifications/" + str(nid), json={"revision": 3, "archived": True}).status_code == 200
    )
    assert clients[0].get("/bridge/notifications").json()["items"][0]["archived"]
    with connection() as db:
        db.execute("UPDATE notifications SET visible_after=now() WHERE id=%s", (future,))
        db.execute(
            "UPDATE devices SET capabilities=array_remove(capabilities,'notifications') WHERE id=%s",
            (devices[0]["id"],),
        )
    assert clients[0].get("/bridge/notifications").status_code == 403
    assert [r["id"] for r in clients[1].get("/bridge/notifications").json()["items"]] == [future, nid]
    assert (
        clients[1]
        .post("/bridge/notifications/" + str(nid), json={"revision": 4, "title": "injected"})
        .status_code
        == 422
    )
    web.delete("/api/devices/" + devices[1]["id"])
    assert clients[1].get("/bridge/notifications").status_code == 401


def test_mcp_and_assistant_snooze_preserve_revision_privacy_and_retry_semantics(drive_tools):
    import pytest
    from fastapi import HTTPException
    import tool_dispatch as assistant_tools
    import paired_mcp as mcp
    from paired_mcp import token_user

    web, user = account()
    other, stranger = account()
    pair = web.post("/api/devices", json={"name": "Notification MCP test"}).json()
    marker = mcp.caller.set(token_user(pair["token"]))
    task = running(web, user)
    try:
        # Nobody watches the paired access: it reads her notices and changes none of them (a conversation she watches does).
        shown = web.post("/api/notifications/reminders", json={"title": "mcp", "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(), "idempotency_key": str(uuid4())}).json()
        mcp.unwatched(mcp.lumen_notification_state, identity=shown["id"], revision=shown["state_revision"], read=True)
        assert mcp.lumen_notifications_list()["items"][0]["id"] == shown["id"] and mcp.lumen_notifications_list()["unread"] == 0
        for name, call in (
            (
                "assistant",
                lambda args: assistant_tools.invoke(task, "lumen_notification_state", args, receipt(task, "lumen_notification_state", args)),
            ),
        ):
            original = web.post(
                "/api/notifications/reminders",
                json={
                    "title": name,
                    "due": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    "idempotency_key": str(uuid4()),
                },
            ).json()
            identity = original["id"]
            due = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
            args = dict(identity=identity, revision=original["state_revision"], snoozed_until=due)
            later = call(args)
            assert later["snoozed_until"] == due and not later["read"]
            assert call(args)["state_revision"] == later["state_revision"]
            read = call(dict(identity=identity, revision=later["state_revision"], read=True))
            assert read["snoozed_until"] == due
            now = call(dict(identity=identity, revision=read["state_revision"], snoozed_until="now"))
            assert now["snoozed_until"] is None and now["read"]
            with pytest.raises(HTTPException) as conflict:
                call(dict(identity=identity, revision=original["state_revision"], archived=True))
            assert conflict.value.status_code == 409
            with pytest.raises(HTTPException) as invalid:
                call(
                    dict(
                        identity=identity, revision=now["state_revision"], snoozed_until="2027-01-01T10:00:00"
                    )
                )
            assert invalid.value.status_code == 422
            with pytest.raises(HTTPException) as foreign:
                foreign_task = running(other, stranger)
                foreign_args = dict(identity=identity, revision=now["state_revision"], snoozed_until="now")
                assistant_tools.invoke(
                    foreign_task,
                    "lumen_notification_state",
                    foreign_args,
                    receipt(foreign_task, "lumen_notification_state", foreign_args),
                )
            assert foreign.value.status_code == 404
        with connection() as db:
            db.execute(
                "UPDATE devices SET capabilities=array_remove(capabilities,'notifications') WHERE id=%s",
                (pair["id"],),
            )
        with pytest.raises(HTTPException) as revoked:
            mcp.lumen_notification_state(identity=identity, revision=now["state_revision"], snoozed_until=due)
        assert revoked.value.status_code == 403
    finally:
        mcp.caller.reset(marker)


pytestmark = pytest.mark.usefixtures("isolated_database")
