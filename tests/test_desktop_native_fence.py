"""Native tool principals keep device rights without borrowing an app session."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import LockNotAvailable
from server.assistant_tools import principal
from server.content import Document, store_document
from server.db import connection
from server.data_ownership import DataOwner
from server.mobile_devices import lock
from test_auth import account
from test_desktop_app_session import paired
from test_desktop_app_scopes import APPS, app_client, grant_all


def native_actor():
    owner, user, device, native = paired()
    assert owner.put('/api/devices/' + device['id'] + '/permissions', json={
        'capabilities': ['tasks', 'notes', 'projects'],
    }).status_code == 200
    actor = principal({'actor_id': user['id'], 'tool_device_id': device['id']})
    assert actor['device_kind'] == 'desktop' and 'csrf' not in actor
    return owner, user, device, actor


def test_native_tool_principal_can_use_existing_note_writer_without_web_login():
    owner, user, device, actor = native_actor()
    note = store_document(Document(data_owner=DataOwner(user['id']), title='Native tool note'), actor)
    assert owner.get('/api/documents/' + str(note['id'])).json()['title'] == 'Native tool note'
    with connection() as db:
        assert not db.execute('SELECT 1 FROM desktop_app_logins WHERE device_id=%s', (device['id'],)).fetchone()


@pytest.mark.parametrize('app', APPS)
def test_only_validated_web_app_profiles_expose_their_app_binding(app):
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, app)
    profile = client.get('/api/me').json()['user']
    assert profile['desktop_app'] == app
    assert 'desktop_app' not in owner.get('/api/me').json()['user']
    assert 'desktop_app' not in native.get('/bridge/me').json()


@pytest.mark.parametrize('mode', ['area', 'tasks', 'revoked', 'inactive', 'foreign', 'mobile'])
def test_native_publish_rechecks_device_grants_owner_and_kind(mode):
    owner, user, device, actor = native_actor()
    with connection() as db:
        if mode in ('area', 'tasks'):
            db.execute('UPDATE devices SET capabilities=%s WHERE id=%s', (
                ['tasks'] if mode == 'area' else ['notes', 'projects'], device['id']))
        elif mode == 'revoked':
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
        elif mode == 'inactive':
            db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
        elif mode == 'mobile':
            db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (device['id'],))
    if mode == 'foreign':
        _, other = account()
        actor = {**actor, 'id': other['id']}
    with pytest.raises(HTTPException) as caught:
        with connection(actor['id']) as db:
            lock(db, actor, 'projects')
    assert caught.value.status_code == 403


def test_native_publish_lock_blocks_concurrent_permission_removal_until_commit():
    owner, user, device, actor = native_actor()
    with connection(user['id']) as db:
        lock(db, actor, 'projects')
        with pytest.raises(LockNotAvailable):
            with connection() as admin:
                admin.execute("SET LOCAL lock_timeout='100ms'")
                admin.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
    with connection() as admin:
        admin.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
    with pytest.raises(HTTPException) as caught:
        with connection(user['id']) as db:
            lock(db, actor, 'projects')
    assert caught.value.status_code == 403


@pytest.mark.parametrize('fields', [
    {'csrf': ''}, {'csrf': 'invalid'}, {'desktop_app': 'projects'},
    {'desktop_app': 'unknown', 'csrf': 'invalid'},
])
def test_missing_or_invalid_web_proof_cannot_fall_back_to_native_grants(fields):
    owner, user, device, actor = native_actor()
    with pytest.raises(HTTPException) as caught:
        with connection(user['id']) as db:
            lock(db, {**actor, **fields}, 'projects')
    assert caught.value.status_code == 403


def test_app_metadata_does_not_open_jobs_or_cross_app_publication():
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, 'notes')
    actor = client.get('/api/me').json()['user']
    actor['desktop_app'] = 'projects'
    with pytest.raises(HTTPException) as caught:
        with connection(user['id']) as db:
            lock(db, actor, 'projects')
    assert caught.value.status_code == 403
    assert client.post('/api/tasks', json={
        'prompt': 'No implicit job', 'idempotency_key': str(uuid4()),
    }).status_code == 403
