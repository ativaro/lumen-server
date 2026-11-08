"""Selected calendar sources must expose participation, not presentation changes."""
from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
from datetime import date
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from server.db import connection
from server.project_watch_external import CalendarWindow, capture
from test_auth import account
from test_calendar_sharing import event_body


def calendar_source():
    client, user = account()
    calendar = client.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Planning'}).json()
    event = client.post('/api/calendar/local/' + calendar['id'] + '/events', json={
        **event_body(), 'attendees': ['noor@example.test', 'mara@example.test'],
    }).json()
    selection = CalendarWindow(kind='calendar', calendar_id=UUID(calendar['id']),
                               start=date(2026, 10, 1), end=date(2026, 11, 1))
    return client, user, event, selection


def state(user, selection):
    with connection(user['id']) as db:
        snapshot, sources = capture(db, user, selection)
    return snapshot, json.loads(sources[0]['body'])


def update_payload(event, fields):
    with connection() as db:
        db.execute('UPDATE inbox_calendar_events SET payload=payload||%s,revision=revision+1 WHERE id=%s',
                   (Jsonb(fields), event['id']))


def test_participant_response_changes_model_context_and_snapshot():
    _, user, event, selection = calendar_source()
    before, _ = state(user, selection)
    update_payload(event, {'_responses': {
        'mara@example.test': {'response': {'status': 'declined'}},
        'noor@example.test': {'response': {'status': 'accepted'}},
    }})
    after, context = state(user, selection)
    assert after != before
    assert context[0]['attendees'] == ['mara@example.test', 'noor@example.test']
    assert context[0]['responses'] == [
        {'email': 'mara@example.test', 'status': 'declined'},
        {'email': 'noor@example.test', 'status': 'accepted'},
    ]


def test_presentation_and_participant_order_do_not_wake_the_model():
    client, user, event, selection = calendar_source()
    responses = {'mara@example.test': {'response': {'status': 'declined'}},
                 'noor@example.test': {'response': {'status': 'accepted'}}}
    update_payload(event, {'_responses': responses})
    before, context = state(user, selection)
    client.patch('/api/inbox/preferences/calendar', json={'event_styles': {event['id']: {'color': 'blue', 'labels': []}}}).raise_for_status()
    update_payload(event, {'attendees': ['mara@example.test', 'noor@example.test'],
                           '_responses': dict(reversed(list(responses.items())))})
    after, changed = state(user, selection)
    assert after == before
    assert changed == context


def test_invitation_cancellation_is_visible_without_a_title_change():
    _, user, event, selection = calendar_source()
    invitation = {'uid': 'planning@example.test', 'organizer': 'mara@example.test', 'sequence': 1, 'method': 'REQUEST'}
    update_payload(event, {'_invitation': invitation})
    before, _ = state(user, selection)
    update_payload(event, {'_invitation': {**invitation, 'method': 'CANCEL', 'sequence': 2}})
    after, context = state(user, selection)
    assert after != before
    assert context[0]['invitation']['method'] == 'CANCEL'
