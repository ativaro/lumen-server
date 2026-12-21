"""Push follows the current device session, including owner-confirmed reconnections."""
import secrets
import pytest
from test_auth import account
from test_mobile_login import phone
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


def connect(owner, target=None):
    ticket = owner.post('/api/auth/mobile', json={'target_device_id': target}).json()
    proof = {'token': ticket['token'], 'verifier': secrets.token_hex(32)}
    mobile = phone()
    mobile.post('/api/auth/mobile/claim', json=proof).raise_for_status()
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).raise_for_status()
    exchange = mobile.post('/api/auth/mobile/exchange', json=proof)
    exchange.raise_for_status()
    mobile.headers['X-Lumen-CSRF'] = exchange.json()['csrf']
    return mobile, ticket['id']


def reconnected(capabilities):
    owner, user = account()
    old, device = connect(owner)
    old.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    old_hash = digest(old.cookies['lumen_session'])
    owner.put('/api/devices/' + device + '/permissions', json={'capabilities': capabilities}).raise_for_status()
    fresh, grant = connect(owner, device)
    assert grant != device
    assert old.get('/api/me').status_code == 401
    with connection() as db:
        row = db.execute('SELECT device_id,mobile_id FROM sessions WHERE token_hash=%s', (digest(fresh.cookies['lumen_session']),)).fetchone()
        assert str(row['device_id']) == device and str(row['mobile_id']) == grant
        assert not db.execute('SELECT 1 FROM sessions WHERE token_hash=%s', (old_hash,)).fetchone()
        assert not db.execute('SELECT 1 FROM mobile_push_tokens WHERE device_id=%s', (device,)).fetchone()
    return owner, user, fresh, device


def recipients(user):
    with connection(user['id']) as db:
        return ([str(row['device_id']) for row in db.execute('SELECT * FROM lumen_mobile_notification_recipients()')],
                [str(row['device_id']) for row in db.execute('SELECT * FROM lumen_mobile_push_recipients()')])


@pytest.mark.parametrize('vault', [False, True])
def test_reconnected_session_registers_only_with_fresh_optin_and_current_rights(native_push_routes, vault):
    owner, user, fresh, device = reconnected(['notifications'] + (['vault_sync'] if vault else []))
    outsider, other = account()
    assert recipients(user) == ([], [])
    assert fresh.get(PUSH).json() == {'available': True, 'enabled': False, 'revision': 0, 'voip': True}
    assert fresh.put(PUSH, json={'token': '12345678' * 8, 'revision': 0}).status_code == 200
    assert fresh.get(PUSH).json()['enabled']
    assert recipients(user) == ([device], [device] if vault else [])
    assert recipients(other) == ([], [])
    assert owner.get(PUSH).status_code == outsider.get(PUSH).status_code == 403


@pytest.mark.parametrize('block', ['notifications', 'vault_sync', 'revoked', 'expired', 'inactive', 'revision', 'browser_session', 'other_device', 'not_mobile', 'no_mobile_grant'])
def test_reconnected_push_rechecks_session_owner_device_and_capabilities(native_push_routes, block):
    owner, user, fresh, device = reconnected(['notifications', 'vault_sync'])
    fresh.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    proof = digest(fresh.cookies['lumen_session'])
    other = connect(owner)[0] if block == 'other_device' else None
    with connection() as db:
        if block in ('notifications', 'vault_sync'):
            db.execute('UPDATE devices SET capabilities=array_remove(capabilities,%s) WHERE id=%s', (block, device))
        elif block == 'revoked':
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device,))
        elif block == 'expired':
            db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s", (proof,))
        elif block == 'inactive':
            db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
        elif block == 'revision':
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device,))
        elif block in ('browser_session', 'other_device'):
            db.execute('UPDATE mobile_push_tokens SET session_hash=%s WHERE device_id=%s', (digest((other or owner).cookies['lumen_session']), device))
        elif block == 'not_mobile':
            db.execute("UPDATE devices SET kind='desktop' WHERE id=%s", (device,))
        else:
            db.execute('UPDATE sessions SET mobile_id=NULL WHERE token_hash=%s', (proof,))
    assert recipients(user) == (([device], []) if block == 'vault_sync' else ([], []))
    if block in ('notifications', 'revoked', 'expired', 'inactive', 'not_mobile', 'no_mobile_grant'):
        assert fresh.put(PUSH, json={'token': TOKEN, 'revision': 1}).status_code in (401, 403)
