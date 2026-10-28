"""Live preview sockets retain the HTTP preview's origin and revocation boundary."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import shlex
import sys
import threading
import time
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
import httpx
import pytest
from starlette.websockets import WebSocketDisconnect
from websockets.sync.server import serve
from websockets.exceptions import WebSocketException

from server.app import app
from server import code_browser_preview as preview
from server import code_runner
from test_auth import account
from test_code_external_execution import ssh_target


@pytest.fixture(autouse=True)
def isolated(isolated_database, monkeypatch):
    monkeypatch.setenv('LUMEN_CODE_PREVIEW_ORIGIN', 'https://preview.testserver')
    preview.tickets.clear()


@contextmanager
def echo_server():
    seen = []
    def echo(socket):
        seen.append(socket.request)
        socket.send('server-ready')
        for message in socket:
            socket.send(message)
    with serve(echo, '127.0.0.1', 0, subprotocols=['lumen-preview']) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.socket.getsockname()[1], seen
        finally:
            server.shutdown()
            thread.join(timeout=5)


def prepare(*, server=True):
    client, user = account()
    entry = client.post('/api/code-library', json=dict(kind='code', title='WebSocket preview')).json()
    response = client.post('/api/code-library/'+entry['id']+'/runtime/preview', json={'server': server})
    response.raise_for_status()
    url = response.json()['url']
    host = urlsplit(url).netloc
    browser = TestClient(app, base_url='https://'+host)
    response = browser.get(url, follow_redirects=False)
    assert response.status_code == 303
    cookie = response.cookies.get(preview.COOKIE)
    return client, user, entry, host, browser, cookie


def test_preview_socket_echo_and_session_revocation(monkeypatch):
    client, user, entry, host, browser, cookie = prepare()
    with echo_server() as (port, seen):
        calls = []
        def target(*args):
            calls.append(args)
            return {'port': port}
        monkeypatch.setattr(preview, 'runtime', target, raising=False)
        headers = {'Origin': 'https://'+host,
                   'Cookie': preview.COOKIE+'='+cookie+'; lumen_session=private; application=kept',
                   'Authorization': 'Bearer private'}
        with browser.websocket_connect('wss://'+host+'/hmr?revision=2', headers=headers,
                                       subprotocols=['lumen-preview']) as socket:
            assert socket.accepted_subprotocol == 'lumen-preview'
            assert socket.receive_text() == 'server-ready'
            socket.send_text('changed'); assert socket.receive_text() == 'changed'
            socket.send_bytes(b'\0binary'); assert socket.receive_bytes() == b'\0binary'
            assert seen[0].path == '/hmr?revision=2'
            assert seen[0].headers['Host'] == host
            assert seen[0].headers['Origin'] == 'https://'+host
            assert seen[0].headers['Cookie'] == 'application=kept'
            assert 'Authorization' not in seen[0].headers
            assert calls == [(str(user['id']), entry['id'], 'GET', 'preview-socket')]
            client.post('/api/auth/logout').raise_for_status()
            with pytest.raises(WebSocketDisconnect) as denied:
                socket.receive_text()
            assert denied.value.code == 1008


@pytest.mark.parametrize('case', ['missing-cookie', 'wrong-origin', 'missing-origin', 'account-host', 'static'])
def test_preview_socket_rejects_before_connecting(monkeypatch, case):
    client, user, entry, host, browser, cookie = prepare(server=case != 'static')
    browser.cookies.clear()
    monkeypatch.setattr(preview, 'runtime', lambda *a: pytest.fail('Unapproved upstream connection'), raising=False)
    headers = {'Origin': 'https://'+host, 'Cookie': preview.COOKIE+'='+cookie}
    if case == 'missing-cookie': headers.pop('Cookie')
    if case == 'wrong-origin': headers['Origin'] = 'https://foreign.test'
    if case == 'missing-origin': headers.pop('Origin')
    if case == 'account-host': host = 'testserver'
    with pytest.raises(WebSocketDisconnect):
        with browser.websocket_connect('wss://'+host+'/hmr', headers=headers):
            pytest.fail('Unapproved WebSocket was accepted')


def test_preview_socket_capacity_is_bounded(monkeypatch):
    client, user, entry, host, browser, cookie = prepare()
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(preview, 'socket_slots', slots)
    monkeypatch.setattr(preview, 'runtime', lambda *a: pytest.fail('Capacity exceeded'))
    with pytest.raises(WebSocketDisconnect):
        with browser.websocket_connect('wss://'+host+'/', headers={'Origin': 'https://'+host}):
            pytest.fail('Capacity exceeded')
    slots.release()


def test_preview_socket_rejects_oversize_and_releases_capacity(monkeypatch):
    client, user, entry, host, browser, cookie = prepare()
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(preview, 'socket_slots', slots)
    with echo_server() as (port, seen):
        monkeypatch.setattr(preview, 'runtime', lambda *a: {'port': port})
        with browser.websocket_connect('wss://'+host+'/', headers={'Origin': 'https://'+host},
                                       subprotocols=['lumen-preview']) as socket:
            assert socket.receive_text() == 'server-ready'
            socket.send_text('x' * (1024*1024+1))
            with pytest.raises(WebSocketDisconnect) as denied:
                socket.receive_text()
            assert denied.value.code == 1009
    assert slots.acquire(blocking=False)
    slots.release()


def test_preview_socket_over_real_selected_ssh_target(ssh_target, monkeypatch):
    repo = ssh_target
    (repo.root/'.ready').write_text('test')
    (repo.working/'echo.py').write_text('''import os
from websockets.sync.server import serve
def echo(socket):
    for message in socket: socket.send(message)
with serve(echo, '127.0.0.1', int(os.environ['PORT'])) as server: server.serve_forever()
''')
    projects = code_runner.Projects(repo.root.parents[1])
    server = ThreadingHTTPServer(('127.0.0.1', 0), code_runner.Handler)
    server.projects, server.token = projects, 's'*40
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url='http://127.0.0.1:'+str(server.server_port),
                          headers={'Authorization': 'Bearer '+server.token}) as http:
            base = '/projects/'+repo.root.parent.name+'/'+repo.root.name
            assert http.get(base+'/preview-socket').status_code == 409
            job = projects.run(repo, shlex.join([sys.executable, 'echo.py']))
            from websockets.sync.client import connect
            deadline = time.monotonic()+10
            while time.monotonic() < deadline:
                response = http.get(base+'/preview-socket')
                if response.status_code == 200:
                    try:
                        with connect('ws://127.0.0.1:'+str(response.json()['port']), proxy=None, open_timeout=1) as socket:
                            socket.send('via SSH')
                            assert socket.recv() == 'via SSH'
                            break
                    except (OSError, WebSocketException, TimeoutError): pass
                time.sleep(.1)
            else: pytest.fail('Selected SSH preview did not become ready: '+projects.job(repo, job)['path'].read_text())
            assert http.get(base+'/preview-socket', headers={'Authorization': 'Bearer wrong'}).status_code == 403
            (repo.root/'.execution.json').unlink()
            assert http.get(base+'/preview-socket').status_code == 409
    finally:
        for jobs in projects.jobs.values():
            for job in jobs.values(): projects.stop(job['process'])
        for box in projects.boxes.values(): box['service'].terminate()
        server.shutdown(); server.server_close(); thread.join(timeout=5)
