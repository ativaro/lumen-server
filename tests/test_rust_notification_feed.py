"""Current notification sources, cursor paging and actions through native HTTP."""
import time

import pytest

import test_calendar_reminders as calendars


def test_calendar_unread_count_has_fixed_query_shape_at_large_history(rust_server, record_property):
    import time
    from datetime import datetime, timezone
    owner, user, path = calendars.setup_reminders()
    event = calendars.body(datetime.now(timezone.utc))
    assert owner.post(path, json=event).status_code == 200
    calendars.process(user)
    notice = calendars.rows(user)[0]
    timings = {}
    for total in (0, 500, 10000):
        with connection() as db:
            db.execute("DELETE FROM notifications WHERE user_id=%s AND id<>%s", (user['id'], notice['id']))
            db.execute("""INSERT INTO notifications(user_id,data_owner,title,origin)
                SELECT user_id,data_owner,'Synthetic history',origin FROM notifications CROSS JOIN generate_series(1,%s)
                WHERE id=%s""", (total, notice['id']))
        started = time.perf_counter()
        response = owner.get('/api/notifications?after=1')
        timings[total] = time.perf_counter() - started
        assert response.status_code == 200
        assert response.json()['unread'] == total + 1
        assert timings[total] < 2.0
    record_property('calendar_unread_seconds', timings)
    prefs = owner.get('/api/inbox/preferences').json()
    assert owner.put('/api/inbox/preferences', json={**prefs, 'notify_calendar': False}).status_code == 200
    assert owner.get('/api/notifications?after=1').json()['unread'] == 0
    current_prefs = owner.get('/api/inbox/preferences').json()
    assert owner.put('/api/inbox/preferences', json={**current_prefs, 'notify_calendar': True}).status_code == 200
    with connection() as db:
        db.execute('DELETE FROM inbox_calendar_events WHERE id=%s', (event['id'],))
    assert owner.get('/api/notifications?after=1').json()['unread'] == 0
import test_notification_center as center
import test_notification_communication as communication
from database import connection
from test_auth import account
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import auth, rust_server as rust_server

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def test_existing_reminder_visibility(rust_server):
    center.test_reminder_is_timezone_bound_durable_and_idempotent()


def test_existing_cross_device_revision(rust_server):
    center.test_inbox_two_devices_web_revision_privacy_and_quiet_delivery()


@pytest.mark.parametrize("scenario", [
    "test_intent_completion_and_cross_device_revision_are_distinct",
    "test_same_incident_updates_one_card_and_unchanged_delivery_stays_quiet",
    "test_selected_message_prepares_a_draft_without_sending_or_creating_a_task",
    "test_model_message_keeps_one_task_context_and_cannot_create_an_approval",
    "test_feed_searches_older_owned_messages_and_pages_updated_incidents",
])
def test_existing_notification_contracts(rust_server, scenario):
    getattr(communication, scenario)()


@pytest.mark.parametrize("scenario", [name for name in vars(calendars) if name.startswith("test_")])
def test_calendar_notification_projection(rust_server, scenario):
    getattr(calendars, scenario)(None)


def test_native_feed_scans_past_stale_calendar_rows_and_validates_query(rust_server, record_property):
    owner, user = account()
    stranger, _ = account()
    with connection(user["id"]) as db:
        expected = db.execute("""INSERT INTO notifications(user_id,data_owner,title,updated)
            VALUES(%s,%s,'Still current',now()-interval '2 days') RETURNING id""",
                              (user["id"], user["data_owner"])).fetchone()["id"]
        db.execute("""INSERT INTO notifications(user_id,data_owner,title,origin)
            SELECT %s,%s,'Expired '||n,'{"kind":"calendar_event"}'::jsonb FROM generate_series(1,251) n""",
                   (user["id"], user["data_owner"]))
    path = "/api/notifications/feed"
    started = time.monotonic()
    reply = rust_server.get(path, headers=auth(owner), params={"limit": 10})
    elapsed = time.monotonic() - started
    assert reply.status_code == 200, reply.text
    assert [row["id"] for row in reply.json()["items"]] == [expected]
    assert reply.json()["next"] is None and elapsed < 2
    record_property("feed_past_251_expired_seconds", elapsed)
    assert rust_server.get(path, headers=auth(stranger)).json()["items"] == []
    for query in ({"q": " " * 301}, {"q": "\0"}, {"limit": 0}, {"limit": 101}, {"cursor": "W10"}, {"view": "other"}):
        assert rust_server.get(path, headers=auth(owner), params=query).status_code == 422
