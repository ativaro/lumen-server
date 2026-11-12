"""Only a full operator browser session can manage execution targets; the native owner relays to the runtime."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest
from server.db import connection
from test_auth import account
from test_desktop_app_session import connect

TOKEN = 'synthetic-runtime-capability-' + 'x' * 16
IDENTITY = 'build-' + '1' * 24


@pytest.fixture
def runtime(monkeypatch):
    """Synthetic code runtime: records every relayed call and replies with the configured answer."""
    state = dict(calls=[], items=[], reply=lambda method, path, body: (200, {'id': IDENTITY}))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def answer(self):
            size = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            state['calls'].append((self.command, self.path, body, self.headers.get('Authorization')))
            if state.get('drop'):
                self.connection.shutdown(2)
                return
            status, value = (200, {'items': state['items']}) if self.command == 'GET' else state['reply'](self.command, self.path, body)
            raw = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = do_DELETE = answer

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_URL', 'http://127.0.0.1:%d' % server.server_address[1])
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN', TOKEN)
    state['server'] = server
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def operator(isolated_database, runtime):
    client, user = account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    return client, user


def test_user_csrf_and_device_sessions_cannot_reach_target_management(operator, runtime):
    admin, _ = operator
    ordinary, _ = account()
    assert ordinary.get('/api/code-build-targets').status_code == 403
    assert ordinary.post('/api/code-build-targets', json={}).status_code == 403
    _, person, _, _, desktop, _, _ = connect()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (person['id'],))
    assert desktop.get('/api/code-build-targets').status_code == 403
    admin.headers.pop('X-Lumen-CSRF')
    assert admin.post('/api/code-build-targets', json={}).status_code == 403
    assert runtime['calls'] == []


def test_listing_adds_active_owners_and_uses_the_private_capability(operator, runtime):
    admin, user = operator
    _, inactive = account()
    with connection() as db:
        db.execute('UPDATE users SET active=false WHERE id=%s', (inactive['id'],))
    runtime['items'] = [{'id': IDENTITY, 'owner': str(user['id'])}]
    listed = admin.get('/api/code-build-targets')
    assert listed.status_code == 200, listed.text
    assert listed.json()['items'] == runtime['items']
    owners = {row['id'] for row in listed.json()['owners']}
    assert str(user['id']) in owners and str(inactive['id']) not in owners
    assert runtime['calls'] == [('GET', '/ssh-targets', None, 'Bearer ' + TOKEN)]


def test_operator_creation_owner_validation_and_nonreflecting_errors(operator, runtime):
    admin, user = operator
    value = dict(title='Builder', owner=str(user['id']).upper(), hostname='host.invalid', port=22, user='builder', root='/srv/build', host_key='public test key')
    created = admin.post('/api/code-build-targets', json=value)
    assert created.status_code == 200 and created.json() == {'id': IDENTITY}
    assert runtime['calls'][0][:3] == ('POST', '/ssh-targets', value | {'owner': str(user['id'])})
    bad = admin.post('/api/code-build-targets', json=value | {'private_key': 'synthetic-private-material'})
    assert bad.status_code == 422 and 'synthetic-private-material' not in bad.text
    assert admin.post('/api/code-build-targets', content=b'{' + b' ' * 17000 + b'}').status_code == 413
    _, other = account()
    with connection() as db:
        db.execute('UPDATE users SET active=false WHERE id=%s', (other['id'],))
    refused = admin.post('/api/code-build-targets', json=value | {'owner': str(other['id'])})
    assert refused.status_code == 422 and refused.json()['detail'] == 'Dieses Lumen-Konto ist nicht aktiv.'
    assert len(runtime['calls']) == 1
    with connection() as db:
        db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
    assert admin.get('/api/code-build-targets').status_code == 401


def test_revision_validation_happens_before_runtime(operator, runtime):
    admin, _ = operator
    for payload in ({'revision': True}, {'revision': 0}, {'revision': 1, 'owner': 'another'}):
        assert admin.post('/api/code-build-targets/' + IDENTITY + '/activate', json=payload).status_code == 422
    assert admin.post('/api/code-build-targets/not-a-target/activate', json={'revision': 1}).status_code == 422
    assert admin.post('/api/code-build-targets/' + IDENTITY + '/other', json={'revision': 1}).status_code == 422
    assert runtime['calls'] == []


def test_inactive_owner_cannot_receive_a_new_grant(operator, runtime):
    admin, _ = operator
    _, owner = account()
    with connection() as db:
        db.execute('UPDATE users SET active=false WHERE id=%s', (owner['id'],))
    runtime['items'] = [{'id': IDENTITY, 'owner': str(owner['id'])}]
    response = admin.post('/api/code-build-targets/' + IDENTITY + '/activate', json={'revision': 1})
    assert response.status_code == 422 and [call[0] for call in runtime['calls']] == ['GET']


def test_runtime_errors_revocation_and_connection_drops(operator, runtime):
    admin, user = operator
    runtime['items'] = [{'id': IDENTITY, 'owner': str(user['id'])}]
    runtime['reply'] = lambda method, path, body: (409, {'detail': 'Diese Fassung ist veraltet.'})
    stale = admin.post('/api/code-build-targets/' + IDENTITY + '/check', json={'revision': 3})
    assert stale.status_code == 409 and stale.json()['detail'] == 'Diese Fassung ist veraltet.'
    runtime['reply'] = lambda method, path, body: (500, b'not json')
    failed = admin.post('/api/code-build-targets/' + IDENTITY + '/activate', json={'revision': 3})
    assert failed.status_code == 500 and failed.json()['detail'] == 'Der Buildrechner konnte nicht verwaltet werden.'
    runtime['reply'] = lambda method, path, body: (200, {'removed': True})
    removed = admin.request('DELETE', '/api/code-build-targets/' + IDENTITY, json={'revision': 3})
    assert removed.status_code == 200 and removed.json() == {'removed': True}
    assert runtime['calls'][-1][:3] == ('DELETE', '/ssh-targets/' + IDENTITY, {'revision': 3})
    runtime['drop'] = True
    dropped = admin.post('/api/code-build-targets/' + IDENTITY + '/check', json={'revision': 3})
    assert dropped.status_code == 503 and dropped.json()['detail'] == 'Die Code-Laufzeit ist nicht erreichbar.'
    runtime['server'].shutdown()
    runtime['server'].server_close()
    assert admin.get('/api/code-build-targets').status_code == 503


def test_browser_program_is_operator_only_validated_and_revisioned(operator, runtime):
    admin, _ = operator
    ordinary, _ = account()
    runtime['reply'] = lambda method, path, body: (200, {})
    path = '/api/code-build-targets/' + IDENTITY + '/browser'
    program = {'title': 'Browser', 'command': ['/home/test/browser']}
    assert ordinary.post(path, json={'revision': 1, 'program': program}).status_code == 403
    assert admin.post(path, json={'revision': True, 'program': program}).status_code == 422
    assert admin.post(path, json={'revision': 1, 'program': {'command': ['bad']}}).status_code == 422
    assert admin.post(path, json={'revision': 1}).status_code == 422
    assert admin.post(path, json={'revision': 1, 'program': program}).status_code == 200
    assert admin.post(path, json={'revision': 2, 'program': None}).status_code == 200
    assert [call[2] for call in runtime['calls']] == [{'revision': 1, 'program': program}, {'revision': 2, 'program': None}]
