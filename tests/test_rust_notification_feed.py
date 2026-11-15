"""Current notification sources, cursor paging and actions through native HTTP."""
import time
import json
from datetime import datetime, timedelta, timezone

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
import test_project_watch as watches
import test_observation_preparation as preparation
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


def test_changed_sources_are_redacted(rust_server, drive_tools, monkeypatch, tmp_path):
    watches.test_watch_notification_hides_revoked_sources_on_every_read(None, monkeypatch, tmp_path)


def test_personal_observation_source_contract(rust_server, drive_tools, monkeypatch, tmp_path):
    watches.test_personal_observation_reuses_watcher_without_creating_a_project(None, monkeypatch, tmp_path)


def test_feedback_updates_current_finding(rust_server, drive_tools, monkeypatch, tmp_path):
    communication.test_conversation_feedback_reuses_current_finding_state_and_rejects_stale_client(None, monkeypatch, tmp_path)


def test_native_feed_retains_prior_preparation_after_source_change(rust_server, drive_tools, monkeypatch, tmp_path):
    preparation.test_new_source_version_retains_readable_prior_work(None, monkeypatch, tmp_path)


def test_native_feed_omits_preparation_after_note_withdrawal(rust_server, drive_tools, monkeypatch, tmp_path):
    client, _, _, _, source, routine = preparation.prepared_watch(monkeypatch, tmp_path)
    choices = iter([
        dict(action="tool", tool="lumen_notes_create", arguments=dict(title="Prepared", body="Checked source", collection="Vorbereitungen")),
        dict(action="answer", evaluation=json.loads(watches.output(source))),
    ])
    monkeypatch.setattr("native_worker.respond", lambda *args: json.dumps(next(choices)))
    preparation.task_execution.execute(watches.due(routine)[0]["id"])
    notice = client.get("/api/notifications/feed?view=proactive").json()["items"][0]
    note_id = notice["prepared"][0]["id"]
    note = client.get("/api/documents/" + note_id).json()
    client.patch("/api/documents/" + note_id, json={**note, "ai_allowed": False}).raise_for_status()
    current = client.get("/api/notifications/" + str(notice["id"])).json()
    assert current["source_current"] is True and current["prepared"] == []


def test_native_notification_feedback_updates_the_current_finding(rust_server, drive_tools, monkeypatch, tmp_path):
    client, user, _, _, source, routine = preparation.prepared_watch(monkeypatch, tmp_path)
    monkeypatch.setattr("native_worker.respond", lambda *args: json.dumps(dict(action="answer", evaluation=json.loads(watches.output(source)))))
    preparation.task_execution.execute(watches.due(routine)[0]["id"])
    notice = client.get("/api/notifications/feed?view=proactive").json()["items"][0]
    path = "/api/notifications/" + str(notice["id"])
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    later = client.post(path, json={"revision": notice["state_revision"], "snoozed_until": future})
    assert later.status_code == 200, later.text
    with connection(user["id"]) as db:
        row = db.execute("SELECT feedback,snoozed_until FROM routine_findings WHERE routine_id=%s AND active", (routine["id"],)).fetchone()
        assert row["feedback"] == "open" and row["snoozed_until"] == datetime.fromisoformat(future)
    assert client.post(path, json={"revision": notice["state_revision"], "resolved": True}).status_code == 409
    body = {"revision": later.json()["state_revision"], "resolved": True}
    done = client.post(path, json=body)
    assert done.status_code == 200 and done.json()["resolved"] is True
    assert client.post(path, json=body).json()["state_revision"] == done.json()["state_revision"]
    with connection(user["id"]) as db:
        row = db.execute("SELECT feedback,snoozed_until FROM routine_findings WHERE routine_id=%s AND active", (routine["id"],)).fetchone()
        assert row["feedback"] == "done" and row["snoozed_until"] is None
        assert db.execute("SELECT enabled FROM routines WHERE id=%s", (routine["id"],)).fetchone()["enabled"]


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
