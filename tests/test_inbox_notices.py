from datetime import datetime, timedelta, timezone
from uuid import uuid4
import native_worker
from server import mail_transport
from server.db import connection
from test_inbox import setup


def test_opt_in_followup_and_calendar_reminder_are_deduplicated(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=4,
            validity="1",
            folder="INBOX",
            subject="Followup",
            sender="Sender",
            to="Owner",
            sent="",
            body="Text",
        ),
    )
    message = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/4?validity=1").json()
    assert (
        owner.patch(
            "/api/inbox/messages/" + message["reference_id"],
            json={
                "revision": message["reference_revision"],
                "followup_at": (now - timedelta(minutes=1)).isoformat(),
            },
        ).status_code
        == 200
    )
    native_worker.step("inbox")
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 0
    pref = owner.get("/api/inbox/preferences").json()
    assert (
        owner.put(
            "/api/inbox/preferences",
            json={
                **pref,
                "notify_followup": True,
                "notify_calendar": True,
                "quiet_enabled": False,
                "poll_minutes": 0,
            },
        ).status_code
        == 200
    )
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Reminder"}).json()
    event = dict(
        id=str(uuid4()),
        title="Upcoming",
        start=(now + timedelta(minutes=10)).isoformat(),
        end=(now + timedelta(minutes=40)).isoformat(),
        reminder_minutes=15,
    )
    assert owner.post("/api/calendar/local/" + cal["id"] + "/events", json=event).status_code == 200
    native_worker.step("inbox")
    with connection(user["id"]) as db:
        rows = db.execute("SELECT * FROM notifications").fetchall()
        assert len(rows) == 2
        assert {r["origin"]["kind"] for r in rows} == {"inbox_message", "calendar_event"}
        assert all(not r["push_pending"] for r in rows)
        db.execute("UPDATE inbox_preferences SET processed_at=NULL")
    native_worker.step("inbox")
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 2
