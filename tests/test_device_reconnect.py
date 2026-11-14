"""Owner-selected reconnection keeps identity and replaces access, never matches names."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from test_auth import account
from test_mobile_login import phone, start


def desktop_request(owner, device):
    response = owner.post('/api/device-pairings', json={
        'name': device['name'], 'capabilities': ['notes'], 'target_device_id': device['id'],
    })
    assert response.status_code == 200, response.text
    ticket = response.json()
    return {'id': ticket['id'], 'code': ticket['code']}


def test_remove_hides_device_without_deleting_data_or_allowing_old_disconnect_to_unhide():
    owner, _ = account()
    device = owner.post('/api/devices', json={'name': 'Retired'}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    assert owner.delete('/api/devices/' + device['id'] + '?remove=true').status_code == 200
    assert native.post('/bridge/disconnect').status_code == 200
    assert owner.get('/api/devices').json() == []
    with connection() as db:
        row = db.execute('SELECT revoked,removed,backup_hash FROM devices WHERE id=%s', (device['id'],)).fetchone()
        assert row['revoked'] and row['removed'] and row['backup_hash']


def test_desktop_reconnect_preserves_id_backup_and_revokes_both_old_keys():
    owner, _ = account()
    old = owner.post('/api/devices', json={'name': 'Desktop', 'capabilities': ['notes']}).json()
    device = owner.get('/api/devices').json()[0]
    owner.delete('/api/devices/' + old['id'])
    ticket = desktop_request(owner, device)
    native = TestClient(app)
    result = native.post('/bridge/pairings/approve', json=ticket)
    assert result.status_code == 200, result.text
    fresh = result.json()
    assert fresh['device_id'] == old['id']
    assert len(owner.get('/api/devices').json()) == 1
    assert fresh['token'] != old['token'] and fresh['backup_token'] != old['backup_token']
    assert native.get('/bridge/me', headers={'Authorization': 'Bearer ' + old['token']}).status_code == 401
    assert native.get('/bridge/me', headers={'Authorization': 'Bearer ' + fresh['token']}).status_code == 200
    assert native.post('/bridge/pairings/approve', json=ticket).status_code == 410


def test_reconnect_rejects_foreign_removed_kind_mismatch_and_changed_grant():
    owner, _ = account()
    other, _ = account()
    device = owner.post('/api/devices', json={'name': 'Desktop'}).json()
    body = {'name': 'Desktop', 'target_device_id': device['id']}
    assert other.post('/api/device-pairings', json=body).status_code == 404
    assert owner.post('/api/auth/mobile', json={'target_device_id': device['id']}).status_code == 409
    ticket = desktop_request(owner, {**device, 'name': 'Desktop'})
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['notes']})
    assert TestClient(app).post('/bridge/pairings/approve', json=ticket).status_code == 409
    owner.delete('/api/devices/' + device['id'] + '?remove=true')
    assert owner.post('/api/device-pairings', json=body).status_code == 404


def test_mobile_reconnect_preserves_id_rights_and_replaces_old_session():
    owner, _ = account()
    ticket, body = start(owner)
    old = phone()
    old.post('/api/auth/mobile/claim', json=body)
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={})
    assert old.post('/api/auth/mobile/exchange', json=body).status_code == 200
    identity = ticket['id']
    owner.put('/api/devices/' + identity + '/permissions', json={'capabilities': ['notes']})
    response = owner.post('/api/auth/mobile', json={'target_device_id': identity})
    assert response.status_code == 200, response.text
    replacement = response.json()
    proof = {'token': replacement['token'], 'verifier': secrets.token_hex(32)}
    fresh = phone()
    fresh.post('/api/auth/mobile/claim', json=proof)
    owner.post('/api/auth/mobile/' + replacement['id'] + '/approve', json={})
    assert fresh.post('/api/auth/mobile/exchange', json=proof).status_code == 200
    assert old.get('/api/me').status_code == 401
    assert fresh.get('/api/me').status_code == 200
    rows = owner.get('/api/devices').json()
    assert len(rows) == 1 and rows[0]['id'] == identity and rows[0]['capabilities'] == ['notes']
    owner.delete('/api/auth/mobile/' + ticket['id'])
    assert fresh.get('/api/me').status_code == 200  # cancelling the old grant cannot revoke its replacement


def test_desktop_latest_request_wins_and_concurrent_confirmation_rotates_once():
    owner, _ = account()
    device = owner.post('/api/devices', json={'name': 'Same name', 'capabilities': ['notes']}).json()
    first = desktop_request(owner, {**device, 'name': 'Same name'})
    second = desktop_request(owner, {**device, 'name': 'Same name'})
    assert TestClient(app).post('/bridge/pairings/approve', json=first).status_code == 410
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda _: TestClient(app).post('/bridge/pairings/approve', json=second).status_code, range(2)))
    assert sorted(codes) == [200, 410]
    # A genuinely new, equally named computer must remain a separate device.
    assert owner.post('/api/devices', json={'name': 'Same name'}).status_code == 200
    assert len(owner.get('/api/devices').json()) == 2


def test_mobile_cancel_keeps_old_connection_and_remove_blocks_pending_reconnect():
    owner, _ = account()
    ticket, body = start(owner)
    old = phone()
    old.post('/api/auth/mobile/claim', json=body)
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={})
    receipt = old.post('/api/auth/mobile/exchange', json=body).json()
    identity = ticket['id']
    response = owner.post('/api/auth/mobile', json={'target_device_id': identity}).json()
    owner.delete('/api/auth/mobile/' + response['id'])
    assert old.get('/api/me').status_code == 200
    response = owner.post('/api/auth/mobile', json={'target_device_id': identity}).json()
    proof = {'token': response['token'], 'verifier': secrets.token_hex(32)}
    new = phone()
    new.post('/api/auth/mobile/claim', json=proof)
    owner.post('/api/auth/mobile/' + response['id'] + '/approve', json={})
    owner.delete('/api/devices/' + identity + '?remove=true')
    assert new.post('/api/auth/mobile/exchange', json=proof).status_code == 404
    assert old.get('/api/me').status_code == 401
    assert old.post('/api/auth/mobile/revoke', json={'token': receipt['revoke_token']}).status_code == 200
    assert owner.get('/api/devices').json() == []


def test_desktop_reconnect_at_active_device_limit_preserves_permissions_by_default():
    owner, _ = account()
    devices = [owner.post('/api/devices', json={'name': f'Computer {n}', 'capabilities': ['notes']}).json() for n in range(20)]
    target = devices[0]
    request = owner.post('/api/device-pairings', json={'name': 'Computer 0', 'target_device_id': target['id']}).json()
    result = TestClient(app).post('/bridge/pairings/approve', json={'id': request['id'], 'code': request['code']})
    assert result.status_code == 200 and result.json()['capabilities'] == ['notes']
    assert len(owner.get('/api/devices').json()) == 20
