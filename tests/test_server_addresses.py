"""One API and its disposable database, reached under different names."""
import base64
import hashlib
import json
import secrets
import socket
import ssl
import subprocess
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import pytest

from database import connection, origin
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server
from test_rust_auth import PHRASE

SECOND = 'http://second.invalid'
IP = '192.0.2.4:8123'
CASES = [
    ('second.invalid', ['second.invalid'], True),
    ('different.invalid', ['second.invalid'], True),
    (IP, [IP], True),
    ('[2001:db8::1]', ['[2001:db8::1]'], True),
    ('foreign.invalid', ['foreign.invalid'], False),
    ('second.invalid', ['null'], False),
    ('second.invalid', [], False),
    ('second.invalid', ['second.invalid', 'second.invalid'], False),
    ('second.invalid', ['testserver', 'foreign.invalid'], False),
    ('foreign.invalid', [IP], False),
    ('192.0.2.4:8124', [IP], False),
    ('second.invalid', ['preview.invalid'], False),
    ('second.invalid', ['window.preview.invalid'], False),
]


def add(address):
    with connection() as db:
        db.execute('INSERT INTO server_addresses(address) VALUES (%s)', (address,))


def remove(address):
    with connection() as db:
        db.execute('DELETE FROM server_addresses WHERE address=%s', (address,))


def cases(scheme):
    for host, names, allowed in CASES:
        yield [('Host', host), ('X-Forwarded-Host', IP)] + [
            ('Origin', name if name == 'null' else scheme + '://' + name) for name in names
        ], allowed
    yield [('Host', IP), ('Origin', ('http' if scheme == 'https' else 'https') + '://' + IP)], False


def addresses(server, scheme):
    server.rust_env.update(LUMEN_ORIGIN=scheme + '://testserver',
                           LUMEN_CODE_PREVIEW_ORIGIN='https://preview.invalid')
    server.rust_restart()
    for name in ('second.invalid', 'preview.invalid', 'window.preview.invalid'):
        add(scheme + '://' + name)


@pytest.mark.parametrize('login', [False, True])
def test_browser_addresses(isolated_database, rust_server, login):
    owner, user = account()
    addresses(rust_server, 'http')
    for headers, allowed in cases('http'):
        if login:
            result = rust_server.post('/api/auth/login', headers=headers,
                                      json={'email': user['email'], 'password': PHRASE})
            rust_server.cookies.clear()
        else:
            proof = [(k, v) for k, v in auth(owner).items() if k != 'Origin']
            result = rust_server.post('/api/auth/logout', headers=headers + proof)
            if allowed:
                owner, _ = account()
        assert result.status_code == (200 if allowed else 403), headers
    assert rust_server.post('/api/auth/logout', headers={**auth(owner), 'Origin': SECOND,
                                                        'X-Lumen-CSRF': 'bad'}).status_code == 403


def test_installation_without_address_table(isolated_database, rust_server):
    owner, user = account()
    with connection() as db:
        db.execute('ALTER TABLE server_addresses RENAME TO unavailable')
    assert owner.post('/api/auth/logout').status_code == 200
    response = rust_server.post('/api/auth/login', headers={'Origin': origin()},
                                json={'email': user['email'], 'password': PHRASE})
    assert response.status_code == 200


@pytest.mark.parametrize('path', ['/api/auth/login', '/api/auth/mobile/password', '/api/auth/desktop/exchange'])
def test_https_cookie_on_http_installation(isolated_database, rust_server, path):
    from test_desktop_app_session import paired, ticket
    _, user, device, native = paired()
    body = (ticket(native, user, device) if path.endswith('exchange')
            else {'email': user['email'], 'password': PHRASE})
    add('https://second.invalid')
    rust_server.rust_env.update(LUMEN_COOKIE_SECURE='false')
    rust_server.rust_restart()
    headers = {'Host': 'second.invalid', 'Origin': 'https://second.invalid', 'X-Forwarded-Proto': 'http'}
    result = rust_server.post(path, headers=headers, json=body)
    assert result.status_code == 200
    flags = result.headers['set-cookie'].split('; ')[1:]
    assert 'Secure' in flags and 'HttpOnly' in flags and 'SameSite=strict' in flags
    if path.endswith('login'):
        logout = rust_server.post('/api/auth/logout', headers={
            **headers, 'Cookie': result.headers['set-cookie'].split(';')[0], 'X-Lumen-CSRF': result.json()['csrf']})
        assert logout.status_code == 200 and 'Secure' in logout.headers['set-cookie'].split('; ')[1:]


@pytest.mark.parametrize('address', [SECOND, 'http://' + IP])
def test_device_belongs_to_server(isolated_database, rust_server, address):
    owner, _ = account()
    add(SECOND)
    host = address.split('://')[1]
    result = owner.post('/api/devices', headers={'Origin': address, 'Host': host}, json={'name': 'Desktop'})
    assert result.status_code == 200
    authz = {'Authorization': 'Bearer ' + result.json()['token']}
    for name in (host, 'testserver'):
        assert rust_server.get('/bridge/me', headers={**authz, 'Host': name}).status_code == 200
    remove(SECOND)
    assert rust_server.get('/bridge/me', headers={**authz, 'Host': 'testserver'}).status_code == 200
    assert owner.post('/api/auth/logout', headers={'Origin': SECOND}).status_code == 403


@contextmanager
def mail_screen(tmp_path):
    """A disposable TLS endpoint on the bridge's service port sends a frame through the upgrade."""
    host = '127.' + '.'.join(str(secrets.randbelow(254) + 1) for _ in range(3))
    issuer, signing = tmp_path / 'ca.crt', tmp_path / 'ca.key'
    cert, key = tmp_path / 'mail.crt', tmp_path / 'mail.key'

    def openssl(*args):
        subprocess.run(['openssl', *args], check=True, capture_output=True)

    generate = ['req', '-new', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes']
    openssl(*generate, '-x509', '-days', '1', '-subj', '/CN=Fixture CA', '-addext', 'basicConstraints=critical,CA:TRUE',
            '-keyout', signing, '-out', issuer)
    csr = tmp_path / 'mail.csr'
    openssl(*generate, '-subj', '/CN=fixture', '-addext', 'subjectAltName=IP:' + host, '-keyout', key, '-out', csr)
    openssl('x509', '-req', '-in', csr, '-CA', issuer, '-CAkey', signing, '-days', '1',
            '-copy_extensions', 'copy', '-out', cert)

    class Screen(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def do_GET(self):
            data = self.headers['Sec-WebSocket-Key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
            self.send_response(101)
            self.send_header('Connection', 'Upgrade')
            self.send_header('Upgrade', 'websocket')
            self.send_header('Sec-WebSocket-Accept', base64.b64encode(hashlib.sha1(data.encode()).digest()).decode())
            self.end_headers()
            self.wfile.write(b'\x81\x02OK')
            self.close_connection = True

    with ThreadingHTTPServer((host, 8443), Screen) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield dict(id=str(uuid4()), mail=host, dav='dav.invalid', ca=issuer.read_text(),
                       client=cert.read_text() + key.read_text())
        finally:
            server.shutdown()
            thread.join()


def test_mail_login_socket(inbox_target, rust_server, tmp_path):
    owner, _ = account()
    rust_server.rust_env.update(LUMEN_DATA=str(tmp_path))
    addresses(rust_server, 'https')
    with mail_screen(tmp_path) as slot:
        pool = tmp_path / 'inbox-bridges' / 'pool.json'
        pool.parent.mkdir(exist_ok=True)
        pool.write_text(json.dumps([slot]))
        pool.chmod(0o600)
        result = rust_server.post('/api/inbox/bridges/prepare',
                                  headers={**auth(owner), 'Origin': 'https://testserver'}, json={})
        assert result.status_code == 200
        second = 'https://second.invalid'
        advertised = rust_server.get('/api/inbox/bridges', headers={**auth(owner), 'Host': 'second.invalid'}).json()[0]
        for kind in ('mail_login', 'dav_login'):
            assert advertised[kind] == result.json()[kind].replace('https://testserver', second)
        path = result.json()['mail_login'].removeprefix('https://testserver') + 'screen'
        for headers, allowed in cases('https'):
            request = [f'GET {path} HTTP/1.1', 'Connection: Upgrade', 'Upgrade: websocket',
                       'Sec-WebSocket-Version: 13', 'Sec-WebSocket-Key: ' + base64.b64encode(secrets.token_bytes(16)).decode(),
                       'Cookie: ' + auth(owner)['Cookie']] + [f'{k}: {v}' for k, v in headers]
            with socket.create_connection(('127.0.0.1', rust_server.base_url.port), timeout=5) as sock, sock.makefile('rb') as stream:
                sock.sendall(('\r\n'.join(request) + '\r\n\r\n').encode())
                status = int(stream.readline().split()[1])
                assert status == (101 if allowed else 422), headers
                if allowed:
                    while stream.readline() not in (b'\r\n', b''):
                        pass
                    assert stream.read(4) == b'\x81\x02OK'


def test_mcp_and_event_origins_preserve_token_boundaries(isolated_database, rust_server):
    owner, _ = account()
    device = owner.post('/api/devices', json={'name': 'Desktop', 'capabilities': ['tasks']}).json()
    add(SECOND)
    ping = {'jsonrpc': '2.0', 'method': 'ping', 'id': 1}
    headers = [('Host', 'second.invalid'), ('Accept', 'application/json, text/event-stream'),
               ('Authorization', 'Bearer ' + device['token'])]
    for origins, status in [([], 200), ([''], 200), ([SECOND], 200), ([SECOND, SECOND], 403), (['null'], 403)]:
        response = rust_server.post('/mcp/', headers=headers + [('Origin', o) for o in origins], json=ping)
        assert response.status_code == status
    path = '/api/code-library/service-events/' + str(uuid4())
    assert rust_server.post(path, headers={'Origin': SECOND}, json={}).status_code == 422
    assert rust_server.post(path, headers=[('Origin', origin()), ('Origin', SECOND)], json={}).status_code == 403


def test_installation_inside_preview_parent_keeps_its_login(isolated_database, rust_server):
    owner, _ = account()
    here = 'http://lumen.example.org'
    rust_server.rust_env.update(LUMEN_ORIGIN=here, LUMEN_CODE_PREVIEW_ORIGIN='https://example.org')
    rust_server.rust_restart()
    headers = {**auth(owner), 'Host': 'lumen.example.org', 'Origin': here}
    assert rust_server.post('/api/auth/logout', headers=headers).status_code == 200
