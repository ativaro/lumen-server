"""The mobile stream sends only bounded, currently authorized invalidations."""
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.requests import Request
from test_auth import account
from test_mobile_audio import scopes
from test_mobile_scopes import paired_mobile
from server.db import connection
from server.data_ownership import DataOwner

pytestmark = pytest.mark.usefixtures('isolated_database')


def request(client, headers=None):
    values = {'cookie': 'lumen_session=' + client.cookies.get('lumen_session'), **(headers or {})}
    return Request({'type': 'http', 'method': 'GET', 'path': '/api/mobile/events/stream',
                    'headers': [(k.lower().encode(), v.encode()) for k, v in values.items()],
                    'query_string': b'', 'route': SimpleNamespace(path='/api/mobile/events/stream')}, receive=lambda: asyncio.sleep(0, result={'type': 'http.request'}))


def event(user, kind, payload, *, project=None):
    from server.content import event as publish
    with connection(user['id']) as db:
        if project:
            from server.project_collections import changed
            changed(db, project, payload)
        else:
            publish(db, DataOwner(user['id']), kind, payload)
        return db.execute('SELECT max(id) AS id FROM events').fetchone()['id']


def frames(client, after=0, revision=None, scope=None):
    from server.auth import current_user
    from server.mobile_events import batch
    from server.identity import digest
    return batch(current_user(request(client)), after, revision, session_hash=digest(client.cookies.get('lumen_session')), scope=scope)


def test_only_opaque_invalidations_current_grants_and_own_account():
    owner, user, mobile, identity = paired_mobile()
    outsider, other = account()
    own = owner.post('/api/documents', json=dict(title='Never send title', body='secret body')).json()
    foreign = outsider.post('/api/documents', json=dict(title='Foreign')).json()
    initial = frames(mobile)
    start, revision = initial['cursor'], initial['revision']
    own_id = event(user, 'document.changed', {'id': own['id'], 'kind': 'note', 'body': 'never emit'})
    event(other, 'document.changed', {'id': foreign['id'], 'kind': 'note'})
    event(user, 'document.changed', {'id': foreign['id'], 'kind': 'note'})  # forged payload cannot bypass object ACL
    result = frames(mobile, start, revision)
    updates = [x for x in result['frames'] if x['event'] == 'invalidate']
    assert [x['data'] for x in updates] == [dict(id=own_id, kind='document.changed', resource_id=own['id'], area='notes')]
    assert not any(word in json.dumps(result['frames']) for word in ('Never send', 'secret body', 'never emit', 'workspace'))
    scopes(owner, identity, ['tasks'])
    assert frames(mobile, result['cursor'], revision)['frames'] == [dict(event='permissions', data=dict(reason='changed'))]
    fresh = frames(mobile)
    event(user, 'document.changed', {'id': own['id'], 'kind': 'note'})
    assert not [r for r in frames(mobile, fresh['cursor'], fresh['revision'])['frames'] if r['event'] == 'invalidate']


def test_replay_gap_future_and_filtered_cursor_are_bounded():
    owner, user, mobile, _ = paired_mobile()
    initial = frames(mobile)
    start = event(user, 'not.for.mobile', {'private': 'ignored'})
    result = frames(mobile, initial['cursor'], initial['revision'])
    assert result['frames'][-1] == dict(event='cursor', data=dict(id=start))
    assert frames(mobile, start+1000)['frames'][0]['data']['reason'] == 'future'
    with connection(user['id']) as db:
        from server.content import event as publish
        for _ in range(202):
            publish(db, DataOwner(user['id']), 'private.ignored', {'body': 'never read'})
    result = frames(mobile, start, initial['revision'])
    assert len(result['frames']) == 1 and result['frames'][0]['event'] == 'reset'
    assert result['frames'][0]['data']['reason'] == 'gap'
    assert len(json.dumps(result)) < 1500


def test_resource_scope_and_task_sources_rechecked(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, identity = paired_mobile()
    from server.files import immutable_file
    drive = immutable_file(uuid4(), DataOwner(user['id']), user, 'Drive.wav', b'synthetic')
    photo = immutable_file(uuid4(), DataOwner(user['id']), user, 'Locked.jpg', b'synthetic')
    with connection() as db:
        db.execute("UPDATE files SET purpose='photo_locked' WHERE id=%s", (photo['id'],))
    job = owner.post('/api/media/script', json=dict(mode='radio', text='text', idempotency_key=str(uuid4()))).json()
    with connection() as db:
        db.execute('UPDATE tasks SET media_file=%s WHERE id=%s', (drive['id'], job['id']))
    scopes(owner, identity, ['media', 'tasks', 'photos'])
    initial = frames(mobile)
    event(user, 'file.created', {'id': str(drive['id'])})
    photo_event = event(user, 'file.created', {'id': str(photo['id'])})
    event(user, 'task.changed', {'id': job['id']})
    updates = [r['data'] for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']
    assert updates == [dict(id=photo_event, kind='file.created', resource_id=str(photo['id']), area='photos')]
    scopes(owner, identity, ['media', 'tasks', 'drive'])
    initial = frames(mobile)
    task_event = event(user, 'task.changed', {'id': job['id']})
    assert frames(mobile, initial['cursor'], initial['revision'])['frames'][0]['data'] == dict(id=task_event, kind='task.changed', resource_id=job['id'], area='media')
    scopes(owner, identity, ['tasks', 'drive'])
    initial = frames(mobile)
    event(user, 'task.changed', {'id': job['id']})
    assert not [r for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']


def test_project_membership_withdrawal_hides_previously_replayable_event():
    owner, user, mobile, _ = paired_mobile()
    other, person = account()
    project = other.post('/api/project-collections', json=dict(id=str(uuid4()), title='Shared')).json()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], user['id']))
    initial = frames(mobile)
    event(person, 'project.changed', {'id': project['id'], 'notes': 'private'}, project=project['id'])
    result = frames(mobile, initial['cursor'], initial['revision'])
    assert result['frames'][0]['data']['area'] == 'projects'
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (project['id'], user['id']))
    assert not [r for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']


def test_stream_closes_on_live_permission_and_session_withdrawal():
    from server.auth import current_user
    from server.events import mobile_stream
    owner, _, mobile, identity = paired_mobile()
    async def check():
        req = request(mobile)
        response = mobile_stream(req, after=0, user=current_user(req))
        iterator = response.body_iterator
        assert 'event: ready' in await anext(iterator)
        assert 'event: reset' in await anext(iterator)
        scopes(owner, identity, ['notes'])
        assert 'event: permissions' in await anext(iterator)
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)
        req = request(mobile)
        iterator = mobile_stream(req, after=0, user=current_user(req)).body_iterator
        await anext(iterator)
        await anext(iterator)
        assert owner.delete('/api/auth/mobile/sessions/' + identity).status_code == 200
        assert 'event: revoked' in await anext(iterator)
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)
    asyncio.run(check())


def test_stream_cursor_limits_and_route_is_mobile_only(monkeypatch):
    from server import events
    owner, _, mobile, _ = paired_mobile()
    assert owner.get('/api/mobile/events/stream').status_code == 403
    for header in ('garbage', '-1', str(2**63), '9'*300):
        assert mobile.get('/api/mobile/events/stream', headers={'Last-Event-ID': header}).status_code == 400
    assert mobile.get('/api/mobile/events/stream?after='+str(2**63)).status_code == 422
    # Existing web route and opaque mobile route remain separate.
    assert mobile.get('/api/events/stream').status_code == 403
    assert events.stream is not events.mobile_stream


def test_destination_changes_reset_cache_and_burst_events_coalesce():
    owner, user, mobile, _ = paired_mobile()
    other, person = account()
    project = other.post('/api/project-collections', json=dict(id=str(uuid4()), title='A new destination')).json()
    initial = frames(mobile)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], user['id']))
    changed = frames(mobile, initial['cursor'], initial['revision'], initial['scope'])
    assert changed['frames'][0]['data']['reason'] == 'scope'
    assert 'scope' not in changed['frames'][0]['data']
    note = owner.post('/api/documents', json=dict(title='Same resource')).json()
    initial = frames(mobile)
    for _ in range(8):
        latest = event(user, 'document.changed', {'id': note['id'], 'kind': 'note'})
    updates = frames(mobile, initial['cursor'], initial['revision'], initial['scope'])['frames']
    assert updates == [dict(event='invalidate', data=dict(id=latest, kind='document.changed', resource_id=note['id'], area='notes'))]
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (project['id'], user['id']))
    assert frames(mobile, latest, initial['revision'], initial['scope'])['frames'][0]['data']['reason'] == 'scope'


def test_slow_reader_drops_pending_invalidations_before_permission_withdrawal():
    from server.auth import current_user
    from server.events import mobile_stream
    owner, user, mobile, identity = paired_mobile()
    first = owner.post('/api/documents', json=dict(title='First')).json()
    second = owner.post('/api/documents', json=dict(title='Second')).json()
    async def check():
        req = request(mobile)
        iterator = mobile_stream(req, after=0, user=current_user(req)).body_iterator
        await anext(iterator)  # ready
        await anext(iterator)  # initial reset
        event(user, 'document.changed', {'id': first['id']})
        event(user, 'document.changed', {'id': second['id']})
        assert 'event: invalidate' in await anext(iterator)
        scopes(owner, identity, ['tasks'])
        await asyncio.sleep(0.55)
        assert 'event: permissions' in await anext(iterator)
        with pytest.raises(StopAsyncIteration):
            await anext(iterator)
    asyncio.run(check())


def test_file_purpose_grants_and_expired_session_fail_closed(monkeypatch, tmp_path):
    from server.files import immutable_file
    from server.identity import digest
    from server.mobile_events import batch
    from server.auth import current_user
    from fastapi import HTTPException
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, identity = paired_mobile()
    objects = {}
    for purpose in ('note_asset', 'task_result', 'context'):
        item = immutable_file(uuid4(), DataOwner(user['id']), user, purpose+'.txt', b'synthetic')
        with connection() as db:
            db.execute('UPDATE files SET purpose=%s WHERE id=%s', (purpose, item['id']))
        objects[purpose] = str(item['id'])
    scopes(owner, identity, ['notes', 'tasks'])
    initial = frames(mobile)
    for value in objects.values():
        event(user, 'file.created', {'id': value})
    visible = [r['data'] for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']
    assert {r['area'] for r in visible} == {'notes', 'tasks'}
    assert objects['task_result'] not in {r['resource_id'] for r in visible}
    req = request(mobile)
    signed_in = current_user(req)
    token_hash = digest(mobile.cookies.get('lumen_session'))
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s", (token_hash,))
    with pytest.raises(HTTPException) as failure:
        batch(signed_in, initial['cursor'], session_hash=token_hash)
    assert failure.value.status_code == 401


def test_photo_content_events_require_current_photo_grant_library_and_original(monkeypatch, tmp_path):
    from photo_fixtures import private_owner
    from test_photos import upload
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, identity = paired_mobile()
    stranger, other = account()
    photo = upload(owner, private_owner(user))
    foreign = upload(stranger, private_owner(other))
    scopes(owner, identity, ['photos'])
    initial = frames(mobile)
    own_event = event(user, 'photos.changed', {'id': photo['id'], 'kind': 'note', 'area': 'drive', 'title': 'Never send'})
    event(user, 'photos.changed', {'id': foreign['id'], 'kind': 'photo'})
    updates = [r['data'] for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']
    assert updates == [dict(id=own_event, kind='photos.changed', resource_id=photo['id'], area='photos')]
    scopes(owner, identity, ['drive'])
    initial = frames(mobile)
    event(user, 'photos.changed', {'id': photo['id'], 'area': 'drive'})
    assert not [r for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']
    scopes(owner, identity, ['photos'])
    for column, denied, restored in [('trashed', True, False), ('current', False, True),
                                     ('purpose', 'photo_preview', 'user'), ('folder_id', None, photo['folder_id'])]:
        initial = frames(mobile)
        event(user, 'photos.changed', {'id': photo['id']})
        with connection() as db:
            db.execute(f'UPDATE files SET {column}=%s WHERE id=%s', (denied, photo['id']))
        assert not [r for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate'], column
        with connection() as db:
            db.execute(f'UPDATE files SET {column}=%s WHERE id=%s', (restored, photo['id']))
    initial = frames(mobile)
    event(user, 'photos.changed', {'id': photo['id']})
    with connection() as db:
        db.execute('UPDATE photo_libraries SET enabled=false WHERE data_owner=%s', (private_owner(user),))
    assert not [r for r in frames(mobile, initial['cursor'], initial['revision'])['frames'] if r['event'] == 'invalidate']
