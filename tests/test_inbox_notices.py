from datetime import datetime, timedelta, timezone
from uuid import uuid4
from server import inbox_notices, mail_transport
from server.db import connection
from server.inbox_organization import Preferences
from test_inbox import setup


def test_quiet_time_crosses_midnight_without_changing_delivery_categories():
    pref = Preferences(timezone="Europe/Zurich", quiet_enabled=True, quiet_start="22:00", quiet_end="07:00")
    now = datetime(2026, 10, 27, 22, 15, tzinfo=timezone.utc)
    assert inbox_notices.visible_after(pref, now) == datetime(2026, 10, 28, 6, tzinfo=timezone.utc)
    assert inbox_notices.visible_after(pref, now.replace(hour=12)) == now.replace(hour=12)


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
    inbox_notices.process(now)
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
    inbox_notices.process(now)
    with connection(user["id"]) as db:
        rows = db.execute("SELECT * FROM notifications").fetchall()
        assert len(rows) == 2
        assert {r["origin"]["kind"] for r in rows} == {"inbox_message", "calendar_event"}
        assert all(not r["push_pending"] for r in rows)
        db.execute("UPDATE inbox_preferences SET processed_at=NULL")
    inbox_notices.process(now + timedelta(seconds=10))
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 2
