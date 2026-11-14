"""Synthetic account/device fixtures shared by current Code, tool and automation contracts."""
import hashlib
import secrets
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_mobile_login import phone

@pytest.fixture
def case(isolated_database):
    owner,user=account();other,foreign=account()
    entry=owner.post('/api/code-library',json={'kind':'code','title':'Synthetic Code','definition':{'prompt':'Explain the project'}}).json()
    return owner,user,other,foreign,entry,{}

def native_device(client, areas):
    result = client.post('/api/devices', json={'name': 'Synthetic original coding device', 'capabilities': ['tasks', 'artifacts']})
    assert result.status_code == 200, result.text
    device = result.json()
    grant_native(client, device['id'], areas)
    return device


def grant_native(client, identity, areas):
    path = '/api/devices/' + str(identity) + '/data-access'
    result = client.put(path, json={'areas': areas, 'revision': client.get(path).json()['revision']})
    assert result.status_code == 200, result.text


def credential(case, channel, areas=('code', 'artifacts'), application='code'):
    owner, user = case[:2]
    if channel == 'browser':
        return owner, owner.get('/api/me').json()['user'], None
    if channel == 'mobile':
        client = phone()
        response = client.post('/api/auth/mobile/password', json={
            'email': user['email'], 'password': 'a sufficiently long test phrase'})
        response.raise_for_status()
        client.headers['X-Lumen-CSRF'] = response.json()['csrf']
        profile = client.get('/api/me').json()['user']
        grant_native(owner, profile['device_id'], list(areas))
        return client, client.get('/api/me').json()['user'], response.json()['revoke_token']
    device = native_device(owner, list(areas))
    if channel == 'native':
        from server.devices import token_user
        profile = token_user(device['token'])
        assert not {'csrf', 'device_kind', 'desktop_app'} & profile.keys()
        return TestClient(app, headers={'Authorization': 'Bearer ' + device['token']}), profile, None
    verifier = secrets.token_urlsafe(32)
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    ticket = native.post('/bridge/apps/session-ticket', json={
        'challenge': hashlib.sha256(verifier.encode()).hexdigest(), 'app': application})
    ticket.raise_for_status()
    client = phone()
    response = client.post('/api/auth/desktop/exchange', json={
        'ticket': ticket.json()['ticket'], 'verifier': verifier,
        'user_id': str(user['id']), 'device_id': device['id'], 'app': application})
    response.raise_for_status()
    client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    profile = client.get('/api/me').json()['user']
    assert profile['desktop_app'] == application and profile['capabilities'] == [application]
    return client, profile, None

