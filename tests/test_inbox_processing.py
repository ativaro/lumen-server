from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import native_worker
from accounts import no_quiet, quiet_time
from database import connection
from psycopg.types.json import Jsonb
from test_inbox import setup
from test_rust_api import rust_server as rust_server


def test_inbox_job_is_enqueued_transactionally_once(isolated_database):
    from test_auth import account

    with connection() as db:
        native_worker.apply_schema(db)
    owner, user = account()
    prefs = owner.get("/api/inbox/preferences").json()
    assert owner.put("/api/inbox/preferences", json={**prefs, "notify_followup": True}).status_code == 200
    native_worker.housekeeping()
    native_worker.housekeeping()
    with connection() as db:
        rows = db.execute(
            "SELECT task_name,queue_name FROM procrastinate_jobs WHERE task_name='lumen.inbox.process'"
        ).fetchall()
        assert len(rows) == 1 and rows[0]["queue_name"] == "inbox"


def test_queued_mail_requires_original_device_grant_and_never_sends_after_revoke(
    monkeypatch, tmp_path, isolated_database, rust_server
):
    from test_desktop_inbox import connect
    from test_desktop_seat import seat

    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    seat(device["id"])
    draft = client.post(
        "/api/inbox/drafts",
        json={
            "id": str(uuid4()),
            "account_id": cfg["id"],
            "recipients": ["to@example.test"],
            "subject": "Revoked",
            "body": "Exact",
        },
    ).json()
    assert (
        client.post("/api/inbox/drafts/" + draft["id"] + "/approve", json={"revision": 1}).json()["state"]
        == "queued"
    )
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    # Exercise dispatch after the eight-second undo window, without sleeping.
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (draft["id"],)
        )
    native_worker.step("inbox")
    with connection(user["id"]) as db:
        row = db.execute("SELECT state,detail FROM mail_drafts WHERE id=%s", (draft["id"],)).fetchone()
        assert row["state"] == "pending" and "Gerätefreigabe" in row["detail"]


def dated(user, cfg, minutes, subject="Angebot", folder="Sent", **headers):
    """A mail of her mailbox with „Nachfassen am“ this many minutes from now; None: no date."""
    identity = str(uuid4())
    with connection() as db:
        db.execute(
            "INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,followup_at) "
            "VALUES(%s,%s,%s,%s,1,(SELECT count(*)+1 FROM inbox_message_states),%s,now()+make_interval(mins=>%s::int))",
            (identity, user["id"], cfg["id"], folder, Jsonb({"subject": subject, **headers}), minutes),
        )
    return identity


def rung(user):
    native_worker.step("dates")
    with connection() as db:
        return db.execute(
            "SELECT title,body,kind,origin,source_key FROM notifications WHERE user_id=%s ORDER BY created,id",
            (user["id"],),
        ).fetchall()


def update_was(days_ago):
    """As if the first pass over the follow-up dates, the one right after the update, had been this long ago."""
    with connection() as db:
        db.execute("UPDATE service_health SET seen=now()-make_interval(days=>%s) WHERE name='followup-since'", (days_ago,))


def test_a_follow_up_date_rings_by_itself_once_and_nothing_old(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    no_quiet(user)
    dated(user, cfg, -2 * 24 * 60, "Vor dem Update")
    assert rung(user) == []
    update_was(1)
    assert rung(user) == []
    fresh = dated(user, cfg, -1, "Angebot Dach")
    notice, = rung(user)
    assert (notice["title"], notice["body"], notice["kind"]) == ("Zeit zum Nachfassen", "Angebot Dach", "reminder")
    assert notice["origin"] == {"kind": "inbox_message", "id": fresh}
    with connection() as db:  # the key the version before made: what it told is not told again
        due = db.execute("SELECT followup_at AT TIME ZONE 'UTC' due FROM inbox_message_states WHERE id=%s", (fresh,))
        assert notice["source_key"] == f"inbox:followup_at:{fresh}:{due.fetchone()['due']:%Y-%m-%dT%H:%M:%S.%f}"
    assert len(rung(user)) == 1
    # Put back from a backup: what was due before that rings no more.
    dated(user, cfg, -1, "Vor dem Zurückholen")
    with connection() as db:
        db.execute("INSERT INTO service_health(name,seen) VALUES ('server-restored',now())")
    assert len(rung(user)) == 1


def test_a_follow_up_date_waits_for_the_end_of_the_quiet_time(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    hour = datetime.now(ZoneInfo("Europe/Berlin")).hour
    quiet_time(user, hour, (hour + 2) % 24, "Europe/Berlin")
    assert rung(user) == []
    update_was(1)
    dated(user, cfg, -1, "Bleibt")
    removed = dated(user, cfg, -1, "Entfernt")
    assert rung(user) == []
    with connection() as db:
        db.execute("UPDATE inbox_message_states SET followup_at=NULL WHERE id=%s", (removed,))
    no_quiet(user)
    assert [n["body"] for n in rung(user)] == ["Bleibt"]


def test_the_switch_she_had_keeps_the_minutes_of_the_update_and_turned_on_later_rings_nothing_old(
        monkeypatch, tmp_path, isolated_database):
    def switch_on(client):
        prefs = client.get("/api/inbox/preferences").json()
        client.put("/api/inbox/preferences", json={**prefs, "notify_followup": True}).raise_for_status()

    owner, user, cfg = setup(monkeypatch, tmp_path)
    no_quiet(user)
    switch_on(owner)
    dated(user, cfg, -3, "Während des Updates")
    assert [n["body"] for n in rung(user)] == ["Während des Updates"]
    later, other, theirs = setup(monkeypatch, tmp_path)
    no_quiet(other)
    dated(other, theirs, -2 * 24 * 60, "Lange her")
    update_was(1)
    switch_on(later)
    assert rung(other) == []


def test_the_notice_says_that_new_mail_came_in_that_conversation_since(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    no_quiet(user)
    assert rung(user) == []
    update_was(1)
    dated(user, cfg, -1, "Angebot", message_id="<frage@example.test>")
    dated(user, cfg, None, "Re: Angebot", "INBOX", references="<davor@example.test> <frage@example.test>")
    dated(user, cfg, -1, "", message_id="<ohne@example.test>")
    dated(user, cfg, None, "Re:", "INBOX", in_reply_to="<ohne@example.test>")
    dated(user, cfg, -1, "Anderes", message_id="<anderes@example.test>")
    dated(user, cfg, None, "Meine zweite Mail", references="<anderes@example.test>")  # not in the inbox
    dated(user, cfg, -1, "Ohne Kennung", message_id="")
    dated(user, cfg, -1, "Selbst", message_id="<selbst@example.test>")
    dated(user, cfg, None, "Re: Selbst", "INBOX", references="<selbst@example.test>",
          sender="Owner <Owner@example.test>")  # her own copy to herself
    assert sorted(n["body"] for n in rung(user)) == [
        "Anderes",
        "Angebot · Im Verlauf ist inzwischen neue Post.",
        "Im Verlauf ist inzwischen neue Post.",
        "Ohne Kennung",
        "Selbst",
    ]
