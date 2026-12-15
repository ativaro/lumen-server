"""A paired phone survives session expiry, never a logout or revocation."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_auth import account
from test_mobile_push_reconnect import connect, recipients
from test_project_sync import paired as paired_desktop
from test_rust_mobile_push import (
    no_real_apns as no_real_apns,
    native_push_routes as native_push_routes,
    push_api as push_api,
    push_settings as push_settings,
    rust_server as rust_server,
    TOKEN,
    PATH as PUSH,
)
from database import connection
from database import digest

ROOT = '/api/auth/mobile'


def paired():
    owner, user = account()
    mobile, device = connect(owner)
    token = secrets.token_urlsafe(32)
    response = mobile.put(ROOT + '/renewal', json={'token': token})
    assert response.status_code == 200, response.text
    return owner, user, mobile, device, token


def rotation(device, token):
    return dict(device_id=device, token=token, next_token=secrets.token_urlsafe(32), operation_id=str(uuid4()))


@pytest.mark.parametrize('reader', ['browser', 'desktop', 'both'])
def test_device_lists_preserve_expired_mobile_pairing(reader):
    owner, _, mobile, device, token = paired()
    desktop, _ = paired_desktop(owner, ['device_control'])

    def state():
        with connection() as db:
            return db.execute('SELECT revoked,disconnected_at,permissions_revision FROM devices WHERE id=%s',
                              (device,)).fetchone()

    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (device,))
    before = state()
    assert not before['revoked'] and before['disconnected_at'] is None
    snapshots = []
    if reader in ('browser', 'both'):
        listing = owner.get('/api/devices')
        assert listing.status_code == 200
        phone = next(row for row in listing.json() if row['id'] == device)
        snapshots.append(state())
    if reader in ('desktop', 'both'):
        managed = desktop.get('/bridge/management')
        assert managed.status_code == 200
        assert device not in [row['id'] for row in managed.json()]
        snapshots.append(state())
    renewed = mobile.post(ROOT + '/renew', json=rotation(device, token))
    assert renewed.status_code == 200, snapshots
    assert all(snapshot == before for snapshot in snapshots)
    if reader in ('browser', 'both'):
        assert phone['session_active'] is False and phone['revoked'] is False
    rows = owner.get('/api/devices').json()
    assert next(row for row in rows if row['id'] == device)['session_active'] is True
    assert all('session_active' not in row for row in rows if row['kind'] == 'desktop')
    assert device in [row['id'] for row in desktop.get('/bridge/management').json()]


def test_expired_session_renews_same_device_and_reply_is_recoverable():
    owner, user, mobile, device, token = paired()
    old = digest(mobile.cookies['lumen_session'])
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s", (old,))
    assert mobile.get('/api/me').status_code == 401
    body = rotation(device, token)
    fresh = mobile.post(ROOT + '/renew', json=body)
    assert fresh.status_code == 200, fresh.text
    assert 'httponly' in fresh.headers['set-cookie'].lower()
    assert mobile.get('/api/me').json()['user']['device_id'] == device
    retried = mobile.post(ROOT + '/renew', json=body)
    assert retried.status_code == 200
    assert fresh.json() == retried.json()
    assert fresh.headers['set-cookie'] == retried.headers['set-cookie']
    assert mobile.post(ROOT + '/renew', json=rotation(device, token)).status_code == 401
    with connection() as db:
        assert not db.execute('SELECT 1 FROM sessions WHERE token_hash=%s', (old,)).fetchone()
        row = db.execute('SELECT * FROM mobile_renewals WHERE device_id=%s', (device,)).fetchone()
        assert row['token_hash'] == digest(body['next_token'])
        assert token not in str(row) and body['next_token'] not in str(row)
    assert mobile.post(ROOT + '/renew', json=rotation(device, body['next_token'])).status_code == 200


def test_expired_phone_without_renewal_counts_until_disconnected():
    owner, user = account()
    mobile, device = connect(owner)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (device,))
        db.execute("INSERT INTO devices(id,user_id,name,token_hash) "
                   "SELECT gen_random_uuid(),%s,'synthetic',gen_random_uuid()::text FROM generate_series(1,19)",
                   (user['id'],))
    row = next(row for row in owner.get('/api/devices').json() if row['id'] == device)
    assert row['session_active'] is False and row['revoked'] is False
    assert mobile.get('/api/me').status_code == 401
    credentials = dict(email=user['email'], password='a sufficiently long test phrase')
    assert mobile.post(ROOT + '/password', json=credentials).status_code == 409
    assert owner.delete(ROOT + '/sessions/' + device).status_code == 200
    assert mobile.post(ROOT + '/password', json=credentials).status_code == 200


@pytest.mark.parametrize('action', ['logout', 'revoke', 'delete_sessions', 'device_revoke', 'inactive'])
def test_revoked_authority_cannot_be_renewed(action):
    owner, user, mobile, device, token = paired()
    if action == 'logout':
        assert mobile.post('/api/auth/logout').status_code == 200
    elif action == 'revoke':
        with connection() as db:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device,))
    elif action == 'delete_sessions':
        with connection() as db:
            db.execute('DELETE FROM sessions WHERE user_id=%s', (user['id'],))
    elif action == 'device_revoke':
        assert owner.delete('/api/devices/' + device).status_code == 200
    else:
        with connection() as db:
            db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
    assert mobile.post(ROOT + '/renew', json=rotation(device, token)).status_code == 401


def test_only_current_mobile_session_can_register_and_concurrent_retry_is_one_session():
    owner, user, mobile, device, token = paired()
    assert owner.put(ROOT + '/renewal', json={'token': secrets.token_urlsafe(32)}).status_code == 403
    assert mobile.put(ROOT + '/renewal', json={'token': token}).status_code == 200
    body = rotation(device, token)
    from test_mobile_login import phone
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: phone().post(ROOT + '/renew', json=body), range(2)))
    assert [r.status_code for r in responses] == [200, 200]
    assert responses[0].headers['set-cookie'] == responses[1].headers['set-cookie']
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM sessions WHERE device_id=%s', (device,)).fetchone()['n'] == 1
    assert mobile.put(ROOT + '/renewal', json={'token': token}).status_code == 401
    assert phone().post(ROOT + '/renew', json={**body, 'device_id': str(uuid4())}).status_code == 401


def test_push_pairing_survives_expiry_and_renewal_but_keeps_current_permissions(native_push_routes):
    owner, user, mobile, device, token = paired()
    mobile.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE device_id=%s", (device,))
    assert owner.get('/api/devices').status_code == 200
    assert recipients(user) == ([device], [device])
    response = mobile.post(ROOT + '/renew', json=rotation(device, token))
    response.raise_for_status()
    mobile.headers['X-Lumen-CSRF'] = response.json()['csrf']
    assert mobile.get(PUSH).json()['enabled']
    assert recipients(user) == ([device], [device])
    owner.put('/api/devices/' + device + '/permissions', json={'capabilities': ['notifications']}).raise_for_status()
    assert recipients(user) == ([], [])


def test_reset_revokes_renewal():
    owner, user, mobile, device, token = paired()
    assert mobile.post(ROOT + '/renew', json=rotation(device, token)).status_code == 200
    recovery = 'A1B2C3D4E5F607182930ABCD'
    with connection() as db:
        db.execute('INSERT INTO recovery_codes VALUES (%s,%s)', (user['id'], digest(recovery)))
    assert owner.post('/api/auth/recover', json={'email': user['email'], 'code': recovery,
        'password': 'new and sufficiently long passphrase'}).status_code == 200
    assert mobile.get('/api/me').status_code == 401
    with connection() as db:
        assert not db.execute('SELECT 1 FROM mobile_renewals WHERE device_id=%s', (device,)).fetchone()


def test_late_qr_cancellation_preserves_renewal():
    owner, _, mobile, device, token = paired()
    first = rotation(device, token)
    assert mobile.post(ROOT + '/renew', json=first).status_code == 200
    assert owner.delete(ROOT + '/' + device).status_code == 200
    assert mobile.get('/api/me').status_code == 200
    assert mobile.post(ROOT + '/renew', json=rotation(device, first['next_token'])).status_code == 200


def test_renewal_keeps_csrf_and_stable_revoke_receipt_and_uses_current_scopes():
    owner, user = account()
    from test_mobile_login import start, phone
    ticket, claim = start(owner)
    mobile = phone()
    mobile.post(ROOT + '/claim', json=claim).raise_for_status()
    owner.post(ROOT + '/' + ticket['id'] + '/approve', json={}).raise_for_status()
    exchange = mobile.post(ROOT + '/exchange', json=claim).json()
    mobile.headers['X-Lumen-CSRF'] = exchange['csrf']
    token = secrets.token_urlsafe(32)
    mobile.put(ROOT + '/renewal', json={'token': token}).raise_for_status()
    owner.put('/api/devices/' + ticket['id'] + '/permissions', json={'capabilities': ['notifications']}).raise_for_status()
    reply = mobile.post(ROOT + '/renew', json=rotation(ticket['id'], token))
    assert reply.json()['csrf'] == exchange['csrf']
    assert mobile.get('/api/me').json()['user']['capabilities'] == ['notifications']
    assert mobile.get('/api/drive/inventory').status_code == 403
    assert phone().post(ROOT + '/revoke', json={'token': exchange['revoke_token']}).status_code == 200
    assert mobile.get('/api/me').status_code == 401


def test_revocation_racing_with_renewal_leaves_no_valid_pairing():
    owner, user, mobile, device, token = paired()
    with ThreadPoolExecutor(max_workers=2) as pool:
        renew = pool.submit(mobile.post, ROOT + '/renew', json=rotation(device, token))
        revoke = pool.submit(owner.delete, '/api/devices/' + device)
        assert renew.result().status_code in (200, 401)
        assert revoke.result().status_code == 200
    assert mobile.get('/api/me').status_code == 401
    with connection() as db:
        assert not db.execute('SELECT 1 FROM mobile_renewals WHERE device_id=%s', (device,)).fetchone()
