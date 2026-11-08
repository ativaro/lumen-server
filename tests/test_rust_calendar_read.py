"""Calendar source parity on real HTTP/RLS, including DST and moved occurrences."""
from uuid import uuid4

import pytest

from server.db import connection
from test_auth import account
from test_calendar_sharing import event_body as default_event
from test_calendar_series import series, change
from test_rust_api import rust_server as rust_server, auth


def event_body(**changes):
    return {**default_event(), **changes}


def same(native, owner, path, query):
    expected = owner.get(path, params=query)
    actual = native.get(path, params=query, headers=auth(owner))
    assert actual.status_code == expected.status_code, actual.text
    assert actual.json() == expected.json()
    return actual.json()


@pytest.mark.parametrize('start,end,repeat,recurrence,zone', [
    ('2026-03-28T02:30:00+01:00', '2026-03-28T03:00:00+01:00', 'daily', {'count': 3}, 'Europe/Zurich'),
    ('2026-10-25T02:30:00+02:00', '2026-10-25T02:15:00+01:00', 'yearly', {'count': 1}, 'Europe/Zurich'),
    ('2026-10-25T02:30:00+01:00', '2026-10-25T03:00:00+01:00', 'daily', {'count': 2}, 'Europe/Zurich'),
    ('2026-10-19T09:00:00+02:00', '2026-10-19T10:00:00+02:00', 'weekly', {'interval': 2, 'weekdays': [2, 0], 'until': '2026-11-04'}, 'Europe/Zurich'),
    ('2026-10-25T09:00:00.123+01:00', '2026-10-25T10:00:00.456+01:00', 'daily', {'count': 2}, 'UTC'),
    ('2026-01-31', '2026-02-01', 'monthly', {'count': 3}, 'Europe/Zurich'),
    ('2024-02-29', '2024-03-01', 'yearly', {'count': 3}, 'UTC'),
    ('2026-10-29T15:00:00+01:00', '2026-10-29T16:00:00+01:00', 'none', {}, 'Europe/Zurich'),
])
def test_native_recurrence_keeps_existing_calendar_contract(rust_server, start, end, repeat, recurrence, zone):
    owner, _ = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Parity'}).json()
    path = '/api/calendar/local/' + calendar['id'] + '/events'
    response = owner.post(path, json=event_body(start=start, end=end, repeat=repeat, recurrence=recurrence, timezone=zone))
    assert response.status_code == 200, response.text
    for year in (2024, 2026, 2028, 2032):
        values = same(rust_server, owner, path, {'start': f'{year}-01-01', 'end': f'{year + 1}-01-01'})
        assert values['next'] is None


def test_moved_and_cancelled_occurrences_keep_identity(rust_server):
    owner, _, path, body = series()
    moved = owner.patch(path + '/' + body['id'] + '/occurrence', json=change(body, {
        'title': 'Moved', 'start': '2026-10-10T15:00:00+02:00', 'end': '2026-10-10T16:00:00+02:00'}))
    assert moved.status_code == 200, moved.text
    for start, end in [('2026-10-01', '2026-12-01'), ('2026-10-10', '2026-10-11'), ('2026-11-01', '2026-12-01')]:
        same(rust_server, owner, path, {'start': start, 'end': end})
    cancelled = {**change(body, {}), 'revision': 2, 'occurrence': '2026-11-03T08:00:00Z', 'action': 'cancel', 'event': None}
    assert owner.patch(path + '/' + body['id'] + '/occurrence', json=cancelled).status_code == 200
    same(rust_server, owner, path, {'start': '2026-10-01', 'end': '2026-12-01'})


def test_calendar_read_role_revocation_and_midnight(rust_server):
    owner, _ = account()
    reader, recipient = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Shared'}).json()
    base = '/api/calendar/local/' + calendar['id']
    path = base + '/events'
    owner.post(path, json=event_body(start='2026-10-30T00:10:00+01:00', end='2026-10-30T00:30:00+01:00')).raise_for_status()
    params = {'start': '2026-10-30', 'end': '2026-10-31', 'timezone': 'Europe/Zurich'}
    assert len(same(rust_server, owner, path, params)['items']) == 1
    assert rust_server.get(path, params=params, headers=auth(reader)).status_code == 404
    grant = owner.post(base + '/shares', json={'email': recipient['email'], 'role': 'reader', 'revision': 1}).json()
    assert rust_server.get(path, params=params, headers=auth(reader)).status_code == 403
    reader.post(base + '/membership', json={'grant_id': grant['id'], 'action': 'accept'}).raise_for_status()
    same(rust_server, reader, path, params)
    grant = owner.get(base + '/shares').json()[0]
    owner.delete(base + '/shares/' + grant['id'], params={'revision': grant['revision']}).raise_for_status()
    assert rust_server.get(path, params=params, headers=auth(reader)).status_code == 404
    for invalid in ({'end': '2026-10-30'}, {'timezone': 'Invalid/Zone'}, {'end': '2028-01-01'}):
        same(rust_server, owner, path, {**params, **invalid})


def test_calendar_public_metadata_keeps_source_private_to_creator(rust_server):
    from psycopg.types.json import Jsonb
    owner, user = account()
    reader, recipient = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Invitations'}).json()
    base = '/api/calendar/local/' + calendar['id']
    path = base + '/events'
    event = owner.post(path, json=event_body()).json()
    invitation = owner.post(base + '/shares', json={'email': recipient['email'], 'role': 'reader', 'revision': 1}).json()
    reader.post(base + '/membership', json={'grant_id': invitation['id'], 'action': 'accept'}).raise_for_status()
    query = {'start': '2026-10-01', 'end': '2026-11-01'}
    for internal in ({'_invitation': {}, '_series_parent': ''}, {
        'source_id': str(uuid4()), '_secret': 'Must stay private',
        '_invitation': {'uid': 'Synthetic UID', 'sequence': 2, 'organizer': 'owner@example.test', 'method': 'REQUEST'},
        '_responses': {'long@example.test': {'response': {'status': 'accepted'}}, 'a@example.test': {'response': {'status': 'tentative'}}},
    }):
        with connection(user['id']) as db:
            db.execute('UPDATE inbox_calendar_events SET payload=payload||%s WHERE id=%s', (Jsonb(internal), event['id']))
        same(rust_server, owner, path, query)
        result = same(rust_server, reader, path, query)['items'][0]
        assert 'source_id' not in result and '_secret' not in result


def test_calendar_list_shares_archive_names_and_no_admin_bypass(rust_server):
    owner, _ = account()
    reader, recipient = account()
    stranger, admin = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Shared list'}).json()
    path = '/api/calendar/local'
    base = path + '/' + calendar['id']
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (admin['id'],))
    for client in (owner, reader, stranger):
        same(rust_server, client, path, {})
    invite = owner.post(base + '/shares', json={'email': recipient['email'], 'role': 'reader', 'revision': 1}).json()
    assert same(rust_server, reader, path, {})[0]['role'] == 'invited'
    reader.post(base + '/membership', json={'grant_id': invite['id'], 'action': 'accept'}).raise_for_status()
    assert same(rust_server, reader, path, {})[0]['role'] == 'reader'
    owner.put(base, json={'revision': 1, 'title': 'Archived', 'archived': True}).raise_for_status()
    for client in (owner, reader, stranger):
        assert same(rust_server, client, path, {}) == []
        archived = same(rust_server, client, path, {'include_archived': 'true'})
        assert len(archived) == int(client is owner)
    same(rust_server, owner, path, {'include_archived': '1'})
    assert rust_server.get(path, params={'include_archived': 'maybe'}, headers=auth(owner)).status_code == 422
    assert rust_server.get(path, params={'workspace': 'retired'}, headers=auth(owner)).status_code == 410


@pytest.mark.parametrize('surface', ['mobile', 'desktop_inbox'])
def test_calendar_device_grant_is_live_for_lists_and_events(rust_server, surface):
    if surface == 'mobile':
        from test_mobile_scopes import paired_mobile
        owner, user, client, identity = paired_mobile()
    else:
        from test_desktop_app_session import paired, web, EXCHANGE
        from test_desktop_app_scopes import app_ticket
        owner, user, device, native = paired()
        identity = device['id']
        access = '/api/devices/' + identity + '/data-access'
        owner.put(access, json={'areas': ['inbox'], 'revision': owner.get(access).json()['revision']}).raise_for_status()
        client = web()
        response = client.post(EXCHANGE, json=app_ticket(native, user, device, 'inbox'))
        response.raise_for_status()
        client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Device access'}).json()
    path = '/api/calendar/local'
    query = {'start': '2026-10-01', 'end': '2026-11-01'}
    same(rust_server, client, path, {})
    same(rust_server, client, path + '/' + calendar['id'] + '/events', query)
    access = '/api/devices/' + identity + '/data-access'
    owner.put(access, json={'areas': [], 'revision': owner.get(access).json()['revision']}).raise_for_status()
    assert rust_server.get(path, headers=auth(client)).status_code in (401, 403)
    assert rust_server.get(path + '/' + calendar['id'] + '/events', params=query, headers=auth(client)).status_code in (401, 403)


@pytest.mark.parametrize('zone,day', [
    ('America/New_York', '2026-03-07'), ('Europe/Zurich', '2026-10-24'),
    ('Australia/Lord_Howe', '2026-10-03'), ('Pacific/Apia', '2011-12-29'),
])
def test_timezone_rule_grid_matches_system_rules(rust_server, zone, day):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    owner, _ = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Timezones'}).json()
    path = '/api/calendar/local/' + calendar['id'] + '/events'
    for repeat in ('daily', 'weekly', 'monthly', 'yearly'):
        for hour in (1, 2, 23):
            start = datetime.fromisoformat(day).replace(hour=hour, minute=30, tzinfo=ZoneInfo(zone))
            body = event_body(start=start.isoformat(), end=(start + timedelta(minutes=90)).isoformat(), repeat=repeat, timezone=zone, recurrence={'count': 4})
            result = owner.post(path, json=body)
            assert result.status_code == 200, result.text
    year = int(day[:4])
    for offset in (0, 1):
        same(rust_server, owner, path, {'start': f'{year + offset}-01-01', 'end': f'{year + offset + 1}-01-01', 'timezone': zone})


def test_pagination_keeps_whole_series_and_json_size_bound(rust_server):
    from psycopg.types.json import Jsonb
    from server.calendar_shared import EventBody
    owner, user = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Paged'}).json()
    path = '/api/calendar/local/' + calendar['id'] + '/events'
    payload = EventBody.model_validate(event_body(start='2026-10-01T09:00:00Z', end='2026-10-01T10:00:00Z', repeat='daily', recurrence={'count': 10}, description='Ä🙂' * 3000)).model_dump(mode='json', exclude={'id', 'revision'})
    with connection(user['id']) as db:
        db.cursor().executemany('INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at) VALUES(%s,%s,%s,%s,%s,%s)', [
            (uuid4(), calendar['id'], user['id'], Jsonb(payload), payload['start'], payload['end']) for _ in range(25)])
    after = None
    identities = set()
    while True:
        values = same(rust_server, owner, path, {'start': '2026-10-01', 'end': '2026-11-01', **({'after': after} if after else {})})
        current = {(v['id'], v['occurrence_key']) for v in values['items']}
        assert not current & identities
        identities |= current
        if values['next'] is None:
            break
        assert values['next'] != after
        after = values['next']
    assert len(identities) == 250


def test_calendar_observation_snapshot_and_stale_proposal(rust_server):
    from server import assistant_tools, project_watch
    from rust_tool_fixture import running
    from test_rust_project_watch_config import setup
    owner, user, project, root, _, _ = setup()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Observed'}).json()
    events = '/api/calendar/local/' + calendar['id'] + '/events'
    body = event_body()
    event = owner.post(events, json=body).json()
    selection = {'kind': 'calendar', 'calendar_id': calendar['id'], 'start': '2026-10-01', 'end': '2026-11-01'}
    config = {'revision': 0, 'project_revision': root['revision'], 'enabled': True, 'source_ids': [selection], 'prompt': 'Notice meaningful changes.'}
    call = uuid4()
    result = assistant_tools.execute(running(owner, user), 'lumen_project_watch_propose', {'project_id': project, 'configuration': config}, call, lambda: None)
    with connection(user['id']) as db:
        expected, _, sources = project_watch.capture(db, project, [selection], content=False)
    assert result['snapshot'] == expected
    assert result['sources'] == [{k: value[k] for k in ('id', 'title', 'kind', 'revision')} for value in sources]
    proposal = f'/api/projects/{project}/watch/proposals/{call}'
    same(rust_server, owner, proposal, {})
    owner.put(events + '/' + event['id'], json={**body, 'revision': event['revision'], 'title': 'Changed'}).raise_for_status()
    assert rust_server.get(proposal, headers=auth(owner)).status_code == 409
    assert owner.get(proposal).status_code == 409
    saved = rust_server.put('/api/projects/' + project + '/watch', headers=auth(owner), json=config)
    assert saved.status_code == 200, saved.text
    assert saved.json() == owner.get('/api/projects/' + project + '/watch').json()['routine']
    duplicate = rust_server.put('/api/projects/' + project + '/watch', headers=auth(owner), json={**config, 'revision': saved.json()['revision'], 'source_ids': [selection, {**selection, 'end': '2026-11-02'}]})
    assert duplicate.status_code == 409
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s', (user['id'],)).fetchone()['n'] == 1


@pytest.mark.parametrize('repeat', ['monthly', 'yearly'])
def test_recurrence_stops_at_window_before_date_overflow(rust_server, repeat):
    owner, _ = account()
    calendar = owner.post('/api/calendar/local', json={'id': str(uuid4()), 'title': 'Range boundary'}).json()
    path = '/api/calendar/local/' + calendar['id'] + '/events'
    owner.post(path, json=event_body(start='9998-01-01T09:00:00Z', end='9998-01-01T10:00:00Z', repeat=repeat, recurrence={'interval': 366})).raise_for_status()
    assert len(same(rust_server, owner, path, {'start': '9998-01-01', 'end': '9999-01-01'})['items']) == 1
