"""First app-session slice: real paired device -> bounded, read-only Notes session."""
import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account

ISSUE = '/bridge/apps/session-ticket'
EXCHANGE = '/api/auth/desktop/exchange'


def web():
    return TestClient(app, headers={'Origin': 'http://testserver'})


def paired():
    owner, user = account()
    response = owner.post('/api/devices', json={'name': 'Lumen test desktop', 'capabilities': ['notes']})
    assert response.status_code == 200, response.text
    device = response.json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    return owner, user, device, native


def ticket(native, user, device):
    verifier = secrets.token_urlsafe(32)
    response = native.post(ISSUE, json={'challenge': hashlib.sha256(verifier.encode()).hexdigest()})
    assert response.status_code == 200, response.text
    value = response.json()
    assert response.headers['cache-control'] == 'no-store'
    assert set(value) == {'ticket', 'expires'}
    return {'ticket': value['ticket'], 'verifier': verifier, 'user_id': str(user['id']), 'device_id': device['id']}


def connect():
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    client = web()
    result = client.post(EXCHANGE, json=body)
    assert result.status_code == 200, result.text
    client.headers['X-Lumen-CSRF'] = result.json()['csrf']
    return owner, user, device, native, client, body, result


def test_bound_session_reads_notes_without_admin_or_other_areas():
    owner, user, device, native, client, body, result = connect()
    note = owner.post('/api/documents', json={'title': 'Synthetic note', 'body': 'Not personal data'}).json()
    profile = client.get('/api/me').json()['user']
    assert profile['id'] == str(user['id']) and profile['device_id'] == device['id']
    assert profile['admin'] is False and profile['capabilities'] == ['notes']
    assert client.get('/api/documents').status_code == 200
    assert client.get('/api/documents/' + note['id']).json()['body'] == 'Not personal data'
    assert client.get('/api/note-collections').status_code == 200
    for path in ['/api/devices', '/api/documents?kind=memory', '/api/documents?kind=project', '/api/search?q=test', '/api/tasks', '/api/project-collections', '/api/code-library']:
        assert client.get(path).status_code == 403, path
    assert client.post('/api/documents', json={'title': 'Forbidden'}).status_code == 403
    assert client.patch('/api/documents/' + note['id'], json={'title': 'Forbidden', 'body': '', 'revision': 1}).status_code == 403
    assert client.get('/api/documents/' + note['id']).json()['body'] == 'Not personal data'
    assert 'httponly' in result.headers['set-cookie'].lower()
    assert 'samesite=strict' in result.headers['set-cookie'].lower()
    assert 'max-age=900' in result.headers['set-cookie'].lower()
    assert result.headers['cache-control'] == 'no-store'
    assert device['token'] not in result.text
    assert body['ticket'] not in result.text
    assert native.get('/bridge/me').status_code == 200


def test_owner_admin_is_not_inherited_and_foreign_notes_stay_hidden():
    owner, user, device, native = paired()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    body = ticket(native, user, device)
    client = web()
    assert client.post(EXCHANGE, json=body).status_code == 200
    assert client.get('/api/me').json()['user']['admin'] is False
    foreign, _ = account()
    note = foreign.post('/api/documents', json={'title': 'Foreign', 'body': 'Hidden'}).json()
    assert client.get('/api/documents/' + note['id']).status_code == 404
    assert client.get('/api/documents/' + note['id'] + '/export').status_code == 404
    assert client.get('/api/people').status_code == 403


@pytest.mark.parametrize('field', ['verifier', 'user_id', 'device_id'])
def test_exchange_binds_proof_account_and_device_without_consuming_on_mismatch(field):
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    wrong = dict(body, **{field: secrets.token_urlsafe(32) if field == 'verifier' else str(uuid4())})
    assert web().post(EXCHANGE, json=wrong).status_code == 403
    assert web().post(EXCHANGE, json=body).status_code == 200


def test_exchange_cannot_replace_an_existing_browser_account():
    owner, user, device, native = paired()
    foreign, other = account()
    body = ticket(native, user, device)
    assert foreign.post(EXCHANGE, json=body).status_code == 409
    assert foreign.get('/api/me').json()['user']['id'] == str(other['id'])
    assert web().post(EXCHANGE, json=body).status_code == 200


def test_origin_rejection_does_not_consume_ticket(monkeypatch):
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    client = web()
    for origin in ('https://foreign.invalid', 'null', ''):
        assert client.post(EXCHANGE, json=body, headers={'Origin': origin}).status_code == 403
    monkeypatch.setenv('LUMEN_ORIGIN', 'https://changed.invalid')
    assert client.post(EXCHANGE, json=body, headers={'Origin': 'https://changed.invalid'}).status_code == 403
    monkeypatch.setenv('LUMEN_ORIGIN', 'http://testserver')
    assert client.post(EXCHANGE, json=body).status_code == 200


def test_exchange_is_single_use_even_under_concurrency():
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: web().post(EXCHANGE, json=body).status_code, range(2)))
    assert sorted(results) == [200, 410]
    assert web().post(EXCHANGE, json=body).status_code == 410


@pytest.mark.parametrize('mode', ['ticket_expired', 'revoked', 'disabled', 'grant_removed', 'grant_revision'])
def test_exchange_rechecks_device_owner_and_current_grants(mode):
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    with connection() as db:
        if mode == 'ticket_expired':
            db.execute("UPDATE desktop_app_logins SET expires=now()-interval '1 second' WHERE device_id=%s", (device['id'],))
        elif mode == 'disabled':
            db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
        elif mode == 'revoked':
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
        elif mode == 'grant_removed':
            db.execute("UPDATE devices SET capabilities='{}',permissions_revision=permissions_revision+1 WHERE id=%s", (device['id'],))
        else:
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
    assert web().post(EXCHANGE, json=body).status_code in (403, 410)


@pytest.mark.parametrize('mode', ['expired', 'revoked', 'disabled', 'grant_removed', 'grant_revision', 'origin_changed'])
def test_active_session_does_not_retain_revoked_access(mode, monkeypatch):
    owner, user, device, native, client, body, result = connect()
    with connection() as db:
        if mode == 'expired':
            db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (device['id'],))
        elif mode == 'disabled':
            db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
        elif mode == 'revoked':
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
        elif mode == 'grant_removed':
            db.execute("UPDATE devices SET capabilities='{}',permissions_revision=permissions_revision+1 WHERE id=%s", (device['id'],))
        elif mode == 'grant_revision':
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
    if mode == 'origin_changed':
        monkeypatch.setenv('LUMEN_ORIGIN', 'https://changed.invalid')
    assert client.get('/api/me').status_code in (401, 403)
    assert client.get('/api/documents').status_code in (401, 403)


def test_logout_checks_csrf_and_only_ends_app_session():
    owner, user, device, native, client, body, result = connect()
    csrf = client.headers.pop('X-Lumen-CSRF')
    assert client.post('/api/auth/logout').status_code == 403
    assert client.get('/api/me').status_code == 200
    client.headers['X-Lumen-CSRF'] = csrf
    assert client.post('/api/auth/logout').status_code == 200
    assert client.get('/api/me').status_code == 401
    assert native.get('/bridge/me').status_code == 200
    assert owner.get('/api/me').status_code == 200
    assert web().post(EXCHANGE, json=body).status_code == 410


def test_ticket_requires_paired_desktop_notes_grant_and_no_credentials_in_errors():
    owner, user, device, native = paired()
    challenge = {'challenge': hashlib.sha256(b'test').hexdigest()}
    assert web().post(ISSUE, json=challenge).status_code == 401
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': []})
    assert native.post(ISSUE, json=challenge).status_code == 403
    response = web().post(EXCHANGE, json={'ticket': 'private invalid ticket', 'verifier': 'private invalid proof'})
    assert response.status_code == 422
    assert 'private invalid' not in response.text


def test_new_ticket_replaces_only_pending_ticket_and_new_session_replaces_old_one():
    owner, user, device, native, client, old, _ = connect()
    abandoned = ticket(native, user, device)
    body = ticket(native, user, device)
    assert web().post(EXCHANGE, json=abandoned).status_code == 410
    assert client.get('/api/me').status_code == 200
    replacement = web()
    assert replacement.post(EXCHANGE, json=body).status_code == 200
    assert client.get('/api/me').status_code == 401
    assert replacement.get('/api/me').status_code == 200


def test_parallel_ticket_requests_leave_one_pending_proof():
    owner, user, device, native = paired()
    with ThreadPoolExecutor(max_workers=2) as pool:
        bodies = list(pool.map(lambda _: ticket(native, user, device), range(2)))
    with connection() as db:
        count = db.execute('SELECT count(*) n FROM desktop_app_logins WHERE device_id=%s AND NOT consumed', (device['id'],)).fetchone()['n']
    assert count == 1
    assert sorted(web().post(EXCHANGE, json=body).status_code for body in bodies) == [200, 410]


def test_secure_cookie_default_and_private_proof_storage(monkeypatch):
    from psycopg.errors import InsufficientPrivilege
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    with connection() as db:
        row = db.execute('SELECT * FROM desktop_app_logins WHERE device_id=%s', (device['id'],)).fetchone()
        assert row['token_hash'] != body['ticket'] and row['challenge'] != body['verifier']
    with pytest.raises(InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('SELECT * FROM desktop_app_logins')
    monkeypatch.delenv('LUMEN_COOKIE_SECURE', raising=False)
    response = web().post(EXCHANGE, json=body)
    assert response.status_code == 200
    assert 'secure' in response.headers['set-cookie'].lower()


def test_mobile_device_cannot_mint_desktop_session_even_with_matching_grant():
    owner, user, device, native = paired()
    with connection() as db:
        db.execute("UPDATE devices SET kind='mobile' WHERE id=%s", (device['id'],))
    response = native.post(ISSUE, json={'challenge': hashlib.sha256(b'test').hexdigest()})
    assert response.status_code == 403


def test_real_data_access_revocation_and_regrant_require_a_fresh_app_session():
    owner, user, device, native, client, body, result = connect()
    path = '/api/devices/' + device['id'] + '/data-access'
    current = owner.get(path).json()
    removed = owner.put(path, json={'areas': [], 'revision': current['revision']})
    assert removed.status_code == 200
    assert client.get('/api/documents').status_code == 403
    granted = owner.put(path, json={'areas': ['notes'], 'revision': removed.json()['revision']})
    assert granted.status_code == 200
    assert client.get('/api/documents').status_code == 403
    replacement = web()
    assert replacement.post(EXCHANGE, json=ticket(native, user, device)).status_code == 200
    assert replacement.get('/api/documents').status_code == 200
    assert owner.delete('/api/devices/' + device['id']).status_code == 200
    assert replacement.get('/api/documents').status_code == 401
    assert native.get('/bridge/me').status_code == 401
