"""Paired Vault windows transport encrypted versions; grants never unlock a vault."""
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server import vault_catalogue
from server.db import connection
from test_auth import account
from test_desktop_app_scopes import app_ticket
from test_desktop_app_session import paired, web, EXCHANGE
from test_desktop_compose_pause import principal
import native_worker

BLOB = bytes.fromhex('03d9a29a67fb4bb501000400') + b'synthetic opaque ciphertext'
ORIGIN = 'https://vault-fixture.example'
SECRET = 'synthetic-vault-test-secret'


def connect(owner, user, device, native):
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['vault_sync'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = web()
    response = client.post(EXCHANGE, json=app_ticket(native, user, device, 'vault'))
    assert response.status_code == 200, response.text
    assert response.json()['access'] == 'read_write'
    client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    return client


@pytest.fixture
def vault(isolated_database, request):
    request.getfixturevalue('vault_storage')
    owner, user, device, native = paired()
    client = connect(owner, user, device, native)
    return SimpleNamespace(owner=owner, user=user, device=device, native=native, client=client)


def personal(vault):
    identity = str(uuid4())
    response = vault.client.post('/api/vault/personal/versions/' + identity, content=BLOB)
    assert response.status_code == 200, response.text
    return identity


def catalogue(vault, monkeypatch):
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', ORIGIN)
    identity = personal(vault)
    entry = dict(id=str(uuid4()), title='Synthetic API', kind='token', origin=ORIGIN)
    body = dict(scope='personal', version_id=identity, entries=[entry])
    vault.client.put('/api/vault/assistant/catalogue', json=body).raise_for_status()
    pending = vault_catalogue.propose(vault.user, uuid4(), 'personal', entry['id'],
                                     vault_catalogue.Action(path='/status'), 'Read synthetic status')
    return body, pending


def credential():
    return dict(origin=ORIGIN, auth='bearer', header='Authorization', id_header='', token_id='', token_secret=SECRET)


def test_vault_session_is_single_area_and_has_no_implicit_unlock(vault):
    profile = vault.client.get('/api/me').json()['user']
    assert profile['capabilities'] == ['vault_sync'] and not profile['admin']
    assert vault.client.get('/api/vault/storage').json()['admin'] is False
    for path in ('/api/documents', '/api/files', '/api/tasks', '/api/devices', '/api/inbox/tasks',
                 '/api/code-library', '/api/project-collections', '/api/storage'):
        assert vault.client.get(path).status_code == 403, path
    assert vault.client.post('/api/vault/storage/migrate/personal/' + str(uuid4())).status_code == 403
    assert vault.client.get('/api/vault/personal/versions').json() == []
    assert vault.client.get('/api/vault/assistant/catalogue').json() == []
    assert vault.native.get('/bridge/me').status_code == 200
    path = '/api/devices/' + vault.device['id'] + '/data-access'
    vault.owner.put(path, json={'areas': [], 'revision': vault.owner.get(path).json()['revision']}).raise_for_status()
    assert vault.client.get('/api/vault/personal/versions').status_code == 403
    assert vault.native.post('/bridge/apps/session-ticket', json={'app': 'vault', 'challenge': '0' * 64}).status_code == 403


def test_ciphertext_cas_replay_scope_and_gc_preserve_published_version(vault):
    first = personal(vault)
    root = '/api/vault/personal/versions/'
    assert vault.client.post(root + first, content=BLOB).json()['version']['id'] == first
    assert vault.client.post(root + first, content=BLOB + b'changed').status_code == 409
    assert vault.client.post(root + str(uuid4()), content=b'plaintext password').status_code == 422
    second = str(uuid4())
    vault.client.post(root + second + '?expected=' + first, content=BLOB + b'2').raise_for_status()
    assert vault.client.delete(root + second).status_code == 409
    assert vault.client.post(root + str(uuid4()), content=BLOB, headers={'X-Lumen-CSRF': 'wrong'}).status_code == 403
    native_worker.collect_deleted()
    assert vault.client.get(root + second + '/content').content == BLOB + b'2'
    assert set(vault.client.get('/api/vault/personal/versions').json()[0]) == {'id', 'parent', 'current', 'sha256', 'size', 'created'}
    other, _ = account()
    assert other.get(root + second + '/content').status_code == 404
    vault.client.delete(root + first).raise_for_status()
    assert vault.owner.get(root + first + '/content').status_code == 404
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM storage_gc').fetchone()['n'] == 1
    native_worker.collect_deleted()
    assert vault.client.get(root + second + '/content').content == BLOB + b'2'


def test_shared_reader_cannot_edit_or_manage_members(vault):
    shared = vault.client.post('/api/vault/shared', json={'title': 'Synthetic shared vault'}).json()
    root = '/api/vault/shared/' + shared['id']
    version = str(uuid4())
    vault.client.post(root + '/versions/' + version + '?epoch=1', content=BLOB).raise_for_status()
    owner, user, device, native = paired()
    reader = connect(owner, user, device, native)
    vault.client.post(root + '/members', json={'email': user['email'], 'role': 'reader'}).raise_for_status()
    assert reader.get(root + '/versions/' + version + '/content').content == BLOB
    assert reader.post(root + '/versions/' + str(uuid4()) + '?epoch=1', content=BLOB).status_code == 403
    assert reader.post(root + '/members', json={'email': vault.user['email']}).status_code == 403
    assert reader.delete(root + '/versions/' + version).status_code == 403
    stranger, _ = account()
    assert stranger.get(root + '/versions').status_code == 404
    native_worker.collect_deleted()
    assert reader.get(root + '/versions/' + version + '/content').content == BLOB


def test_assistant_still_requires_exact_one_use_manual_consent(vault, monkeypatch):
    body, pending = catalogue(vault, monkeypatch)
    calls = []
    monkeypatch.setattr(vault_catalogue, 'send_once', lambda cfg, action: calls.append(action) or {'http_status': 200, 'data': {'ok': True}})
    route = '/api/vault/assistant/requests/' + str(pending['id'])
    assert vault.client.get(route).json()['state'] == 'pending' and calls == []
    assert SECRET not in vault.client.get('/api/vault/assistant/catalogue').text
    assert vault.client.post(route + '/approve', json=credential(), headers={'X-Lumen-CSRF': 'wrong'}).status_code == 403
    assert calls == []
    result = vault.client.post(route + '/approve', json=credential())
    assert result.status_code == 200 and result.json()['state'] == 'completed', result.text
    assert len(calls) == 1
    assert vault.client.post(route + '/approve', json=credential()).status_code == 409
    assert SECRET not in vault.client.get(route).text
    vault.client.delete('/api/vault/assistant/catalogue', params={'scope': body['scope']}).raise_for_status()
    assert vault.client.get('/api/vault/assistant/catalogue').json() == []


@pytest.mark.parametrize('invalid', ['expired', 'revision', 'revoked'])
def test_captured_actor_cannot_bypass_live_read_or_write_fence(vault, monkeypatch, invalid):
    body, pending = catalogue(vault, monkeypatch)
    shared = vault.client.post('/api/vault/shared', json={'title': 'Synthetic shared'}).json()
    actor = principal(vault.client)
    with connection() as db:
        if invalid == 'expired':
            db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (actor['csrf'],))
        elif invalid == 'revision':
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (actor['device_id'],))
        else:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (actor['device_id'],))
    # The native owner re-proves the live session on every request; nothing captured is reused.
    version, vault_id = body['version_id'], shared['id']
    requests = [
        ('GET', '/api/vault/personal/versions', None), ('GET', '/api/vault/personal/versions/' + version + '/content', None),
        ('GET', '/api/vault/storage', None), ('DELETE', '/api/vault/personal/versions/' + version, None),
        ('POST', '/api/vault/personal/versions/' + str(uuid4()), BLOB),
        ('GET', '/api/vault/shared', None), ('POST', '/api/vault/shared', {'title': 'Denied'}),
        ('GET', '/api/vault/shared/' + vault_id + '/members', None),
        ('POST', '/api/vault/shared/' + vault_id + '/members', {'email': 'other@test.invalid'}),
        ('GET', '/api/vault/shared/' + vault_id + '/versions', None),
        ('DELETE', '/api/vault/shared/' + vault_id + '/versions/' + str(uuid4()), None),
        ('GET', '/api/vault/assistant/catalogue', None), ('PUT', '/api/vault/assistant/catalogue', body),
        ('DELETE', '/api/vault/assistant/catalogue?scope=personal', None), ('GET', '/api/vault/assistant/requests', None),
        ('POST', '/api/vault/assistant/requests/' + str(pending['id']) + '/decline', None),
        ('POST', '/api/vault/unlock-requests', {'id': str(uuid4()), 'version_id': version, 'public_key': 'AAAA'}),
    ]
    for method, path, payload in requests:
        kwargs = {'content': payload} if isinstance(payload, bytes) else {'json': payload} if payload else {}
        assert vault.client.request(method, path, **kwargs).status_code in (401, 403), (method, path)
    for operation in (lambda: vault_catalogue.catalogues(actor), lambda: vault_catalogue.requests(actor)):
        with pytest.raises(HTTPException) as error:
            operation()
        assert error.value.status_code == 403
    with connection(vault.user['id']) as db:
        assert db.execute('SELECT count(*) n FROM vault_versions').fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM shared_vaults').fetchone()['n'] == 1
        assert db.execute('SELECT state FROM vault_use_requests').fetchone()['state'] == 'pending'
        assert len(db.execute('SELECT entries FROM vault_catalogues').fetchone()['entries']) == 1


@pytest.mark.parametrize('shared', [False, True])
def test_expiry_during_transfer_cannot_publish_or_write_objects(vault, shared):
    import time
    route = '/api/vault/personal/versions/' + str(uuid4())
    if shared:
        item = vault.client.post('/api/vault/shared', json={'title': 'Synthetic shared'}).json()
        route = '/api/vault/shared/' + item['id'] + '/versions/' + str(uuid4()) + '?epoch=1'
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '2 seconds' WHERE csrf=%s", (vault.client.headers['X-Lumen-CSRF'],))

    def slow():
        yield BLOB[:12]
        time.sleep(2.2)
        yield BLOB[12:]
    assert vault.client.post(route, content=slow()).status_code == 403
    with connection() as db:
        assert not db.execute('SELECT 1 FROM vault_versions').fetchone()
        assert not db.execute('SELECT 1 FROM shared_vault_versions').fetchone()
        assert db.execute('SELECT count(*) n FROM storage_gc').fetchone()['n'] == 0
        assert db.execute('SELECT count(*) n FROM storage_objects').fetchone()['n'] == 0  # isolated database


def test_expiry_between_confirmation_and_external_send_prevents_dispatch(vault, monkeypatch):
    _, pending = catalogue(vault, monkeypatch)
    actor = principal(vault.client)
    original = vault_catalogue.connection
    entered = 0
    @contextmanager
    def expire_after_consumption(*args, **kwargs):
        nonlocal entered
        entered += 1
        current = entered
        with original(*args, **kwargs) as db:
            yield db
        if current == 1:
            with original() as db:
                db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    monkeypatch.setattr(vault_catalogue, 'connection', expire_after_consumption)
    monkeypatch.setattr(vault_catalogue, 'send_once', lambda *args: pytest.fail('Expired session must not dispatch credentials'))
    result = vault_catalogue.execute(pending['id'], credential(), actor)
    assert result == {'state': 'failed', 'result': None}
