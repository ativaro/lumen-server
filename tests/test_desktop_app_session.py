"""Paired app sessions and publication fences use real HTTP and PostgreSQL."""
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
RENEW = '/bridge/apps/session-renew'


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


@pytest.mark.parametrize('expired', [False, True])
def test_native_renewal_keeps_the_same_cookie_csrf_and_app(expired):
    owner, user, device, native, client, body, result = connect()
    token = client.cookies.get('lumen_session')
    session_hash = hashlib.sha256(token.encode()).hexdigest()
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()+(%s * interval '1 second') WHERE token_hash=%s", (-1 if expired else 10, session_hash))
    renewal = native.post(RENEW, json={'app': 'notes', 'session_hash': session_hash})
    assert renewal.status_code == 200, renewal.text
    assert renewal.headers['cache-control'] == 'no-store'
    assert renewal.json()['user_id'] == str(user['id'])
    assert renewal.json()['device_id'] == device['id'] and renewal.json()['app'] == 'notes'
    assert token not in renewal.text and device['token'] not in renewal.text
    profile = client.get('/api/me').json()['user']
    assert profile['csrf'] == result.json()['csrf'] and profile['admin'] is False
    assert profile['capabilities'] == ['notes'] and client.cookies.get('lumen_session') == token
    assert client.post(RENEW, json={'app': 'notes', 'session_hash': session_hash}).status_code == 401


@pytest.mark.parametrize('change', ['logout', 'revoked', 'disabled', 'permissions', 'wrong_device', 'wrong_app', 'origin'])
def test_renewal_cannot_restore_withdrawn_or_foreign_access(change, rust_server):
    owner, user, device, native, client, body, result = connect()
    session_hash = hashlib.sha256(client.cookies.get('lumen_session').encode()).hexdigest()
    if change == 'logout':
        assert client.post('/api/auth/logout').status_code == 200
    elif change == 'wrong_device':
        _, _, _, native = paired()
    elif change == 'origin':
        # The native API reads its origin at start, like a redeployed server.
        rust_server.rust_env['LUMEN_ORIGIN'] = 'https://other.invalid'
        rust_server.rust_restart()
    else:
        with connection() as db:
            if change == 'revoked': db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
            elif change == 'disabled': db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
            elif change == 'permissions': db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
    response = native.post(RENEW, json={'app': 'code' if change == 'wrong_app' else 'notes', 'session_hash': session_hash})
    assert response.status_code in (401, 403, 410), response.text
    assert session_hash not in response.text and device['token'] not in response.text


@pytest.mark.parametrize('app_name,area', [('notes','notes'),('projects','projects'),('code','code'),('compose','translate'),('audio','media'),('vault','vault_sync'),('inbox','inbox')])
def test_each_app_renews_and_rejects_a_rotated_session(app_name, area):
    owner, user, device, native = paired()
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=%s', (list({'notes',area}),device['id']))
    verifier=secrets.token_urlsafe(32)
    issued=native.post(ISSUE,json={'app':app_name,'challenge':hashlib.sha256(verifier.encode()).hexdigest()}).json()
    client=web()
    exchanged=client.post(EXCHANGE,json={'app':app_name,'ticket':issued['ticket'],'verifier':verifier,'user_id':str(user['id']),'device_id':device['id']})
    assert exchanged.status_code==200,exchanged.text
    token_hash=hashlib.sha256(client.cookies.get('lumen_session').encode()).hexdigest()
    assert native.post(RENEW,json={'app':app_name,'session_hash':token_hash}).status_code==200
    assert client.get('/api/me').json()['user']['capabilities']==[area]
    # Once explicitly rotated, the old proof can never be revived.
    verifier=secrets.token_urlsafe(32)
    issued=native.post(ISSUE,json={'app':app_name,'challenge':hashlib.sha256(verifier.encode()).hexdigest()}).json()
    assert web().post(EXCHANGE,json={'app':app_name,'ticket':issued['ticket'],'verifier':verifier,'user_id':str(user['id']),'device_id':device['id']}).status_code==200
    assert native.post(RENEW,json={'app':app_name,'session_hash':token_hash}).status_code==410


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
    assert client.post('/api/documents', json={'kind': 'memory', 'title': 'Forbidden'}).status_code == 403
    assert client.patch('/api/documents/' + note['id'], json={'title': 'Forbidden', 'body': '', 'revision': 1}, headers={'X-Lumen-CSRF': 'invalid'}).status_code == 403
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
def test_active_session_does_not_retain_revoked_access(mode, monkeypatch, rust_server):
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
        # The native API reads its origin at start, like a redeployed server.
        rust_server.rust_env['LUMEN_ORIGIN'] = 'https://changed.invalid'
        rust_server.rust_restart()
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


def test_secure_cookie_default_and_private_proof_storage(rust_server):
    from psycopg.errors import InsufficientPrivilege
    owner, user, device, native = paired()
    body = ticket(native, user, device)
    with connection() as db:
        row = db.execute('SELECT * FROM desktop_app_logins WHERE device_id=%s', (device['id'],)).fetchone()
        assert row['token_hash'] != body['ticket'] and row['challenge'] != body['verifier']
    with pytest.raises(InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('SELECT * FROM desktop_app_logins')
    # The native owner reads the cookie policy at start.
    rust_server.rust_env.pop('LUMEN_COOKIE_SECURE', None)
    rust_server.rust_restart()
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


def test_notes_write_roundtrip_receipts_conflicts_and_collection_lifecycle():
    owner, user, device, native, client, _, result = connect()
    assert result.json()['access'] == 'read_write'
    assert client.post('/api/note-collections', json={'collection': 'Focus'}).status_code == 200
    value = {'title': 'Lumen synthetic note', 'body': 'First version', 'collection': 'Focus', 'operation_id': str(uuid4())}
    first = client.post('/api/documents', json=value)
    assert first.status_code == 200, first.text
    note = first.json()
    assert owner.get('/api/documents/' + note['id']).json()['body'] == 'First version'
    assert client.post('/api/documents', json=value).json()['id'] == note['id']
    route = '/api/documents/' + note['id']
    change = {'title': note['title'], 'body': 'Second version', 'revision': note['revision'], 'operation_id': str(uuid4())}
    changed = client.patch(route, json=change)
    assert changed.status_code == 200, changed.text
    assert client.patch(route, json=change).json()['revision'] == changed.json()['revision']
    assert client.patch(route, json={**change, 'operation_id': str(uuid4())}).status_code == 409
    assert client.patch(route, json={**change, 'body': 'Reused operation'}).status_code == 409
    renamed = client.patch('/api/note-collections?document_id=' + note['id'], json={'collection': 'Focus', 'target': 'Reviewed'})
    assert renamed.status_code == 200, renamed.text
    latest = client.get(route).json()
    assert latest['collection'] == 'Reviewed' and latest['body'] == 'Second version'
    assert client.request('DELETE', '/api/note-collections', json={'collection': 'Reviewed'}).status_code == 409
    assert client.delete(route, params={'revision': latest['revision']}).status_code == 200
    assert client.get(route).status_code == 404
    assert client.request('DELETE', '/api/note-collections', json={'collection': 'Reviewed'}).status_code == 200


def test_notes_daily_template_and_tags_use_existing_server_operations():
    owner, user, device, native, client, _, _ = connect()
    daily = client.post('/api/notes/daily', json={'day': '2026-10-20'})
    assert daily.status_code == 200, daily.text
    assert client.post('/api/notes/daily', json={'day': '2026-10-20'}).json()['id'] == daily.json()['id']
    assert client.get('/api/note-templates').status_code == 200
    draft = client.post('/api/note-drafts/template', json={'title': 'Review', 'now': '2026-10-20T12:00:00Z', 'builtin': 'project'})
    assert draft.status_code == 200, draft.text
    assert client.post('/api/note-drafts/tags', json={'body': 'Synthetic', 'tag': 'review', 'action': 'add'}).status_code == 200


def test_notes_session_cannot_write_other_areas_even_when_device_has_their_grants():
    owner, user, device, native = paired()
    assert owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['notes', 'memory_sync', 'projects', 'tasks']}).status_code == 200
    client = web()
    result = client.post(EXCHANGE, json=ticket(native, user, device))
    assert result.status_code == 200
    client.headers['X-Lumen-CSRF'] = result.json()['csrf']
    for kind in ('memory', 'project'):
        result = client.post('/api/documents', json={'kind': kind, 'title': 'No cross-area write', 'body': 'Forbidden'})
        assert result.status_code == 403, result.text
    assert client.post('/api/tasks', json={'prompt': 'Forbidden', 'idempotency_key': str(uuid4())}).status_code == 403
    foreign, _ = account()
    note = foreign.post('/api/documents', json={'title': 'Foreign note', 'body': 'Retained'}).json()
    assert client.patch('/api/documents/' + note['id'], json={'revision': 1, 'title': 'No', 'body': 'No'}).status_code == 404
    assert client.delete('/api/documents/' + note['id'], params={'revision': 1}).status_code == 404
    assert foreign.get('/api/documents/' + note['id']).json()['body'] == 'Retained'


@pytest.mark.parametrize('route', ['/api/documents', '/api/note-collections', '/api/notes/daily'])
def test_notes_write_still_requires_csrf(route):
    owner, user, device, native, client, _, _ = connect()
    client.headers.pop('X-Lumen-CSRF')
    assert client.post(route, json={'title': 'No', 'collection': 'No', 'day': '2026-10-20'}).status_code == 403


@pytest.mark.parametrize('mode', ['grants', 'logout', 'expired', 'replacement'])
@pytest.mark.parametrize('route', ['/api/documents', '/api/note-collections', '/api/notes/daily'])
def test_entitlement_changed_after_auth_cannot_publish(monkeypatch, mode, route):
    from server import mobile_devices
    owner, user, device, native, client, _, _ = connect()
    guard = mobile_devices.lock
    reached = []
    csrf = client.headers['X-Lumen-CSRF']

    def revoke_before_guard(db, actor, area):
        if str(actor.get('device_id')) == device['id']:
            reached.append(area)
            if mode == 'grants':
                path = '/api/devices/' + device['id'] + '/data-access'
                revision = owner.get(path).json()['revision']
                assert owner.put(path, json={'areas': [], 'revision': revision}).status_code == 200
            elif mode == 'logout':
                assert client.post('/api/auth/logout').status_code == 200
            elif mode == 'replacement':
                assert web().post(EXCHANGE, json=ticket(native, user, device)).status_code == 200
            else:
                with connection() as admin:
                    admin.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE user_id=%s AND csrf=%s", (user['id'], csrf))
        return guard(db, actor, area)

    monkeypatch.setattr(mobile_devices, 'lock', revoke_before_guard)
    payload = {'title': 'Must not publish'} if route == '/api/documents' else {'collection': 'Must not publish'} if route == '/api/note-collections' else {'day': '2026-10-20'}
    result = client.post(route, json=payload)
    assert reached == ['notes'], result.text
    assert result.status_code == 403, result.text
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM documents').fetchone()
        assert not db.execute('SELECT 1 FROM note_collections').fetchone()


@pytest.mark.parametrize('action', ['edit', 'delete', 'rename', 'remove_collection'])
def test_existing_notes_are_unchanged_when_session_ends_before_publish(monkeypatch, action):
    from server import mobile_devices
    owner, user, device, native, client, _, _ = connect()
    assert owner.post('/api/note-collections', json={'collection': 'Keep'}).status_code == 200
    note = owner.post('/api/documents', json={'title': 'Keep', 'body': 'Retained', 'collection': 'Keep'}).json()
    csrf = client.headers['X-Lumen-CSRF']
    guard = mobile_devices.lock
    reached = []

    def expire_before_guard(db, actor, area):
        if str(actor.get('device_id')) == device['id']:
            reached.append(area)
            with connection() as admin:
                admin.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE user_id=%s AND csrf=%s", (user['id'], csrf))
        return guard(db, actor, area)

    monkeypatch.setattr(mobile_devices, 'lock', expire_before_guard)
    if action == 'edit':
        result = client.patch('/api/documents/' + note['id'], json={'title': 'Changed', 'body': 'Changed', 'revision': 1})
    elif action == 'delete':
        result = client.delete('/api/documents/' + note['id'], params={'revision': 1})
    elif action == 'rename':
        result = client.patch('/api/note-collections', json={'collection': 'Keep', 'target': 'Changed'})
    else:
        result = client.request('DELETE', '/api/note-collections', json={'collection': 'Keep'})
    assert reached == ['notes'] and result.status_code == 403, result.text
    saved = owner.get('/api/documents/' + note['id']).json()
    assert saved['body'] == 'Retained' and saved['collection'] == 'Keep' and saved['revision'] == 1


@pytest.mark.parametrize('mode', ['grants', 'logout'])
def test_acquired_publish_lock_orders_write_before_concurrent_revocation(monkeypatch, mode):
    from threading import Event
    from time import monotonic
    from server import mobile_devices
    owner, user, device, native, client, _, _ = connect()
    guarded, release = Event(), Event()
    guard = mobile_devices.lock
    writers = []

    def hold_guard(db, actor, area):
        guard(db, actor, area)
        if str(actor.get('device_id')) == device['id']:
            writers.append(db.info.backend_pid)
            guarded.set()
            assert release.wait(5)

    monkeypatch.setattr(mobile_devices, 'lock', hold_guard)
    path = '/api/devices/' + device['id'] + '/data-access'
    current = owner.get(path).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        save = pool.submit(client.post, '/api/documents', json={'title': 'Ordered write', 'body': 'Retained'})
        try:
            assert guarded.wait(5) and len(writers) == 1
            revoke = pool.submit(owner.put, path, json={'areas': [], 'revision': current['revision']}) if mode == 'grants' else pool.submit(client.post, '/api/auth/logout')
            deadline = monotonic() + 4
            blocked = False
            while monotonic() < deadline:
                with connection() as db:
                    blocked = db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (writers[0],)).fetchone()
                if blocked:
                    break
                release.wait(0.01)
            assert blocked and not revoke.done(), 'Revocation must wait for the acquired write transaction'
            with connection(user['id']) as db:
                assert not db.execute("SELECT 1 FROM documents WHERE title='Ordered write'").fetchone()
        finally:
            release.set()
        result, revoked = save.result(timeout=5), revoke.result(timeout=5)
    assert result.status_code == 200 and revoked.status_code == 200
    assert owner.get('/api/documents/' + result.json()['id']).json()['body'] == 'Retained'
    assert client.get('/api/documents').status_code in (401, 403)


def test_sql_write_guard_rechecks_expiry_at_lock_time_and_tenant():
    from time import sleep
    from psycopg.errors import InsufficientPrivilege
    owner, user, device, native, client, _, _ = connect()
    csrf = client.headers['X-Lumen-CSRF']
    with connection(user['id']) as db:
        db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)', (device['id'], csrf, 'http://testserver', 'notes'))
    other, foreign = account()
    with pytest.raises(InsufficientPrivilege):
        with connection(foreign['id']) as db:
            db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)', (device['id'], csrf, 'http://testserver', 'notes'))
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '250 milliseconds' WHERE user_id=%s AND csrf=%s", (user['id'], csrf))
    with pytest.raises(InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('SELECT now()')
            sleep(0.3)
            db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)', (device['id'], csrf, 'http://testserver', 'notes'))


def test_notes_session_connections_keep_note_identity_kind_and_current_access_guards():
    owner, _, device, _, client, _, _ = connect()
    foreign, _ = account()
    hidden = foreign.post('/api/documents', json={'title': 'Foreign', 'body': 'Hidden'}).json()
    target = owner.post('/api/documents', json={'title': 'Linked', 'body': 'Visible'}).json()
    note = owner.post('/api/documents', json={
        'title': 'Source', 'body': '[own](/?document=' + target['id'] + ') [foreign](/?document=' + hidden['id'] + ')',
    }).json()
    path = '/api/documents/' + note['id'] + '/connections'
    result = client.get(path)
    assert result.status_code == 200, result.text
    assert [row['id'] for row in result.json()] == [target['id']]
    memory = owner.post('/api/documents', json={'kind': 'memory', 'title': 'Private memory', 'body': 'Retained'}).json()
    deleted = owner.post('/api/documents', json={'title': 'Deleted', 'body': 'Retained'}).json()
    assert owner.delete('/api/documents/' + deleted['id'], params={'revision': deleted['revision']}).status_code == 200
    for identity in (hidden['id'], memory['id'], deleted['id'], str(uuid4()), 'invalid'):
        assert client.get('/api/documents/' + identity + '/connections').status_code == 404, identity
    assert client.post('/api/proposals/' + str(uuid4()) + '/approve', json={}).status_code == 403
    assert owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': []}).status_code == 200
    assert client.get(path).status_code in (401, 403)


def test_notes_session_reads_current_collection_rules_without_changing_human_consent():
    owner, _, _, _, client, _, _ = connect()
    route = '/api/knowledge-permissions'
    note = owner.post('/api/documents', json={'title': 'Own', 'collection': 'Own collection'}).json()
    assert owner.put(route, json={'collection': 'Own collection', 'allowed': True, 'revision': 0}).status_code == 200
    foreign, _ = account()
    hidden = foreign.post('/api/documents', json={'title': 'Foreign', 'collection': 'Foreign collection'}).json()
    assert foreign.put(route, json={'collection': 'Foreign collection', 'allowed': True, 'revision': 0}).status_code == 200
    assert client.get(route).json() == owner.get(route).json()
    result = client.get(route, params={'document_id': note['id']})
    assert result.status_code == 200, result.text
    assert [row['collection'] for row in result.json()] == ['Own collection']
    memory = owner.post('/api/documents', json={'kind': 'memory', 'title': 'Memory'}).json()
    for identity in (hidden['id'], memory['id'], str(uuid4())):
        assert client.get(route, params={'document_id': identity}).status_code == 404
    assert client.put(route, json={'collection': 'Own collection', 'allowed': False, 'revision': 1}).status_code == 403
    assert owner.get(route).json()[0]['allowed'] is True


@pytest.mark.parametrize('app_name,area', [('projects', 'projects'), ('code', 'code'), ('compose', 'translate')])
def test_other_desktop_app_sessions_cannot_read_note_connections_or_collection_rules(app_name, area):
    owner, user, device, native = paired()
    note = owner.post('/api/documents', json={'title': 'Own note', 'body': 'Retained'}).json()
    access = '/api/devices/' + device['id'] + '/data-access'
    revision = owner.get(access).json()['revision']
    assert owner.put(access, json={'areas': ['notes', area], 'revision': revision}).status_code == 200
    verifier = secrets.token_urlsafe(32)
    issued = native.post(ISSUE, json={'app': app_name, 'challenge': hashlib.sha256(verifier.encode()).hexdigest()})
    assert issued.status_code == 200, issued.text
    client = web()
    result = client.post(EXCHANGE, json={'app': app_name, 'ticket': issued.json()['ticket'], 'verifier': verifier,
                                         'user_id': str(user['id']), 'device_id': device['id']})
    assert result.status_code == 200, result.text
    assert client.get('/api/documents/' + note['id'] + '/connections').status_code == 403
    assert client.get('/api/knowledge-permissions').status_code == 403
