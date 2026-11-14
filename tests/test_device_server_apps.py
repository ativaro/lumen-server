"""Public pairing/permissions callers must accept the server-owned desktop apps."""
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_desktop_app_session import EXCHANGE, web
from test_desktop_app_scopes import app_ticket


@pytest.mark.parametrize('app_name,area', [('code', 'code'), ('audio', 'media'), ('compose', 'translate'),
                                          ('vault', 'vault_sync'), ('inbox', 'inbox')])
@pytest.mark.parametrize('method', ['device', 'pairing'])
def test_real_pairing_permissions_bridge_and_app_session(app_name, area, method):
    owner, user = account()
    rights = [area, 'tasks']
    if method == 'device':
        response = owner.post('/api/devices', json={'name': 'Lumen paired app', 'capabilities': rights})
        assert response.status_code == 200, response.text
        device = response.json()
    else:
        response = owner.post('/api/device-pairings', json={'name': 'Lumen paired app', 'capabilities': rights})
        assert response.status_code == 200, response.text
        pending = response.json()
        remote = TestClient(app)
        proof = {'id': pending['id'], 'code': pending['code']}
        preview = remote.post('/bridge/pairings/preview', json=proof)
        assert preview.status_code == 200 and preview.json()['capabilities'] == rights
        assert remote.post('/bridge/pairings/approve', json={**proof, 'capabilities': rights + ['manage']}).status_code == 403
        approved = remote.post('/bridge/pairings/approve', json={**proof, 'capabilities': rights})
        assert approved.status_code == 200, approved.text
        value = approved.json()
        device = {'id': value['device_id'], 'token': value['token']}
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    assert native.get('/bridge/me').json()['capabilities'] == rights
    permission = '/api/devices/' + device['id'] + '/permissions'
    assert owner.put(permission, json={'capabilities': rights}).status_code == 200
    client = web()
    result = client.post(EXCHANGE, json=app_ticket(native, user, device, app_name))
    assert result.status_code == 200, result.text
    assert client.get('/api/me').json()['user']['capabilities'] == [area]
    assert client.get('/api/devices').status_code == 403
    assert owner.put(permission, json={'capabilities': ['tasks']}).status_code == 200
    assert native.get('/bridge/me').json()['capabilities'] == ['tasks']
    assert client.get('/api/me').status_code == 403
    assert owner.put(permission, json={'capabilities': rights}).status_code == 200
    assert native.get('/bridge/me').json()['capabilities'] == rights
    assert web().post(EXCHANGE, json=app_ticket(native, user, device, app_name)).status_code == 200


def test_new_device_defaults_include_apps_but_explicit_opt_out_is_preserved():
    from server.devices import CAPABILITIES
    owner, _ = account()
    assert {'code', 'translate', 'media'} <= set(CAPABILITIES)
    default = owner.post('/api/devices', json={'name': 'Lumen default apps'})
    assert default.status_code == 200
    native = TestClient(app, headers={'Authorization': 'Bearer ' + default.json()['token']})
    assert set(native.get('/bridge/me').json()['capabilities']) == set(CAPABILITIES)
    selected = owner.post('/api/devices', json={'name': 'Lumen no app access', 'capabilities': ['tasks']})
    assert selected.status_code == 200
    limited = TestClient(app, headers={'Authorization': 'Bearer ' + selected.json()['token']})
    assert limited.get('/bridge/me').json()['capabilities'] == ['tasks']
