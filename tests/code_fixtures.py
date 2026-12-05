"""Synthetic account/device fixtures shared by current Code, tool and automation contracts."""
import hashlib
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_mobile_login import phone

@pytest.fixture
def fake_runtime(monkeypatch):
    """A synthetic private Code runtime: records every request, `answer(method, path, body)` returns (status, value)."""
    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            assert self.headers['Authorization'] == 'Bearer ' + 'r' * 40
            raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            body = json.loads(raw) if raw else None
            self.server.calls.append((self.command, self.path, body))
            status, value = self.server.answer(self.command, self.path, body)
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = do_PATCH = do_DELETE = respond
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.calls = []
    server.answer = lambda method, path, body: (200, {'items': []} if method == 'GET' else {})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_URL', 'http://127.0.0.1:' + str(server.server_port))
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN', 'r' * 40)
    yield server
    server.shutdown()
    server.server_close()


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
        from paired_mcp import token_user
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

