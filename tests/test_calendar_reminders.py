from datetime import datetime, timedelta, timezone
from uuid import uuid4

import native_worker
from accounts import no_quiet
from database import connection
from test_auth import account
from test_rust_mobile_push import run_native


def setup_reminders(push=False):
    owner, user = account()
    no_quiet(user)  # the default quiet time (22–8) would hold every reminder when the test runs at night
    prefs = owner.get("/api/inbox/preferences").json()
    assert (
        owner.put(
            "/api/inbox/preferences",
            json={**prefs, "notify_calendar": True, "poll_minutes": 0},
        ).status_code
        == 200
    )
    if push:
        settings = owner.get("/api/notifications/delivery").json()
        assert (
            owner.put(
                "/api/notifications/delivery",
                json={**settings, "modes": {"reminder": "immediate"}, "quiet_from": 0, "quiet_until": 0},
            ).status_code
            == 200
        )
    calendar = owner.post(
        "/api/calendar/local", json=dict(id=str(uuid4()), title="Synthetic reminders")
    ).json()
    return owner, user, "/api/calendar/local/" + calendar["id"] + "/events"


def body(now, **changes):
    return dict(
        id=str(uuid4()),
        title="Synthetic reminder",
        start=(now + timedelta(minutes=10)).isoformat(),
        end=(now + timedelta(minutes=40)).isoformat(),
        reminder_minutes=15,
        **changes,
    )


def rows(user):
    with connection(user["id"]) as db:
        return db.execute("SELECT * FROM notifications ORDER BY id").fetchall()


def process(user):
    with connection(user["id"]) as db:
        db.execute("UPDATE inbox_preferences SET processed_at=NULL")
    native_worker.step("inbox")


def pending(user, identity):
    output = run_native("pending_notification_contract", user=user["id"], notice=identity)
    return True if "LUMEN_TEST_PUSH_PENDING=1" in output else None


def test_calendar_context_and_push_use_calendar_rights_not_project_task_rights(isolated_database):
    owner, user, path = setup_reminders(push=True)
    now = datetime.now(timezone.utc)
    event = body(now)
    assert owner.post(path, json=event).status_code == 200
    process(user)
    notice = rows(user)[0]
    assert owner.get("/api/notifications/" + str(notice["id"]) + "/context").status_code == 200
    assert pending(user, notice["id"]) is not None
    prefs = owner.get("/api/inbox/preferences").json()
    assert owner.put("/api/inbox/preferences", json={**prefs, "notify_calendar": False}).status_code == 200
    assert pending(user, notice["id"]) is None


def test_title_change_does_not_duplicate_or_rewake_an_acknowledged_reminder(isolated_database):
    owner, user, path = setup_reminders()
    now = datetime.now(timezone.utc)
    event = body(now)
    assert owner.post(path, json=event).status_code == 200
    process(user)
    notice = rows(user)[0]
    assert (
        owner.post(
            "/api/notifications/" + str(notice["id"]),
            json=dict(revision=notice["state_revision"], read=True, resolved=True),
        ).status_code
        == 200
    )
    assert (
        owner.put(
            path + "/" + event["id"], json={**event, "revision": 1, "title": "Corrected title"}
        ).status_code
        == 200
    )
    process(user)
    current = rows(user)
    assert len(current) == 1
    assert current[0]["body"] == "Corrected title" and current[0]["read"] and current[0]["resolved"]


def test_future_custom_reminder_is_queued_without_becoming_visible_early(isolated_database):
    owner, user, path = setup_reminders(push=True)
    now = datetime.now(timezone.utc)
    event = {
        **body(now),
        "start": (now + timedelta(hours=2)).isoformat(),
        "end": (now + timedelta(hours=3)).isoformat(),
        "reminder_minutes": 37,
    }
    saved = owner.post(path, json=event)
    assert saved.status_code == 200, saved.text
    process(user)
    notices = rows(user)
    assert len(notices) == 1
    assert notices[0]["visible_after"] >= now + timedelta(minutes=82)
    assert owner.get("/api/notifications/feed").json()["items"] == []
    assert pending(user, notices[0]["id"]) is None


def test_changed_time_or_deleted_event_cannot_send_a_stale_push(isolated_database):
    owner, user, path = setup_reminders(push=True)
    now = datetime.now(timezone.utc)
    event = body(now)
    assert owner.post(path, json=event).status_code == 200
    process(user)
    original = rows(user)[0]
    assert pending(user, original["id"]) is not None
    changed = {
        **event,
        "revision": 1,
        "start": (now + timedelta(hours=2)).isoformat(),
        "end": (now + timedelta(hours=3)).isoformat(),
    }
    assert owner.put(path + "/" + event["id"], json=changed).status_code == 200
    assert pending(user, original["id"]) is None
    assert owner.get("/api/notifications/" + str(original["id"]) + "/context").status_code == 404
    assert owner.get("/api/notifications/feed").json()["items"] == []
    process(user)
    assert len(rows(user)) == 2
    assert owner.delete(path + "/" + event["id"] + "?revision=2").status_code == 200
    assert all(pending(user, notice["id"]) is None for notice in rows(user))


def test_daily_yearly_and_exception_only_reminders_are_not_skipped(isolated_database):
    owner, user, path = setup_reminders()
    now = datetime.now(timezone.utc)
    future = now + timedelta(minutes=36)
    yearly = future.replace(year=future.year - (4 if (future.month, future.day) == (2, 29) else 1))
    for repeat, start in [("daily", future - timedelta(days=1)), ("yearly", yearly)]:
        event = {
            **body(now),
            "repeat": repeat,
            "start": start.isoformat(),
            "end": (start + timedelta(minutes=30)).isoformat(),
            "reminder_minutes": 37,
            "timezone": "UTC",
        }
        response = owner.post(path, json=event)
        assert response.status_code == 200, response.text
    parent = {**body(now), "repeat": "daily", "reminder_minutes": 0}
    assert owner.post(path, json=parent).status_code == 200
    exception = {**parent, "repeat": "none", "reminder_minutes": 15}
    request = dict(
        operation_id=str(uuid4()), revision=1, scope="one", occurrence=parent["start"], event=exception
    )
    assert owner.patch(path + "/" + parent["id"] + "/occurrence", json=request).status_code == 200
    process(user)
    processed = datetime.now(timezone.utc)
    assert sum(notice["visible_after"] <= processed for notice in rows(user)) == 3


def test_inactive_reminders_remain_readable_without_rewriting_their_original_state(isolated_database):
    owner, user, path = setup_reminders()
    now = datetime.now(timezone.utc)
    event = body(now)
    assert owner.post(path, json=event).status_code == 200
    process(user)
    notice = rows(user)[0]
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE notifications SET origin=origin-'due'-'occurrence'-'starts_at'-'event_revision' WHERE id=%s",
            (notice["id"],),
        )
    before = rows(user)[0]
    assert owner.get("/api/notifications/feed").json()["items"] == []
    history = owner.get("/api/notifications/feed?view=done").json()["items"]
    assert (
        history[0]["id"] == notice["id"] and history[0]["source_current"] is False and history[0]["resolved"]
    )
    bridge = owner.get("/api/notifications").json()
    assert bridge["unread"] == 0 and bridge["items"][0]["resolved"]
    single = owner.get("/api/notifications/" + str(notice["id"])).json()
    assert single["source_current"] is False
    assert (
        owner.post(
            "/api/notifications/" + str(notice["id"]),
            json=dict(revision=single["state_revision"], resolved=False),
        ).status_code
        == 409
    )
    after = rows(user)[0]
    assert before["origin"] == after["origin"] and before["resolved"] is False and after["resolved"] is False


def test_shared_calendar_revocation_stops_the_pending_phone_hint(isolated_database):
    owner, owner_user, path = setup_reminders()
    recipient, user = account()
    prefs = recipient.get("/api/inbox/preferences").json()
    assert (
        recipient.put(
            "/api/inbox/preferences",
            json={**prefs, "notify_calendar": True, "poll_minutes": 0},
        ).status_code
        == 200
    )
    delivery = recipient.get("/api/notifications/delivery").json()
    assert (
        recipient.put(
            "/api/notifications/delivery",
            json={**delivery, "modes": {"reminder": "immediate"}, "quiet_from": 0, "quiet_until": 0},
        ).status_code
        == 200
    )
    calendar = path.rsplit("/events", 1)[0]
    grant = owner.post(calendar + "/shares", json=dict(email=user["email"], role="reader", revision=1)).json()
    assert (
        recipient.post(calendar + "/membership", json=dict(grant_id=grant["id"], action="accept")).status_code
        == 200
    )
    now = datetime.now(timezone.utc)
    assert owner.post(path, json=body(now)).status_code == 200
    process(user)
    notice = rows(user)[0]
    assert pending(user, notice["id"]) is not None
    current = owner.get(calendar + "/shares").json()[0]
    assert (
        owner.delete(
            calendar + "/shares/" + grant["id"] + "?revision=" + str(current["revision"])
        ).status_code
        == 200
    )
    assert pending(user, notice["id"]) is None
    assert recipient.get("/api/notifications/feed").json()["items"] == []
    assert recipient.get("/api/notifications/feed?view=done").json()["items"][0]["source_current"] is False
