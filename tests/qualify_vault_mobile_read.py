"""Owned real Mobile-session/TLS read only; imported by the private namespace launcher."""
import base64
import hashlib
import http.client
from http.cookies import SimpleCookie
import json
import logging
import os
from pathlib import Path
import re
import select
import socket
import ssl
import sys
import threading
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).parent))
from qualify_vault_joined_transport import certificate_files, FIXTURE_SHA, RUN
from vault_e3_connect import FixedConnect

STAGE = 'fixture-and-isolation'
DIAGNOSTICS = {}


class LimitedReadApp:
    def __init__(self, app, version):
        self.app, self.version, self.records = app, str(version), []
        self.native = False

    async def __call__(self, scope, receive, send):
        root = '/api/vault/personal/versions'
        path, method = scope['path'], scope['method']
        permitted = {('GET', root), ('GET', root + '/' + self.version + '/content')}
        if not self.native:
            permitted |= {('POST', '/api/auth/mobile/password'), ('GET', '/api/me'), ('POST', root + '/' + self.version)}
        assert scope['type'] == 'http' and (method, path) in permitted and len(self.records) < 40
        row = {'method': method, 'path': path, 'input_bytes': 0, 'output_bytes': 0, 'status': None}
        self.records.append(row)
        async def bounded_receive():
            message = await receive()
            row['input_bytes'] += len(message.get('body', b''))
            assert row['input_bytes'] <= 65536
            return message
        async def bounded_send(message):
            if message['type'] == 'http.response.start':
                row['status'] = message['status']
            row['output_bytes'] += len(message.get('body', b''))
            assert row['output_bytes'] <= 65536
            await send(message)
        await self.app(scope, bounded_receive, bounded_send)


def run(nonce, pin):
    global STAGE
    assert re.fullmatch('[0-9a-f]{12}', nonce)
    assert os.environ['HOME'] == str(RUN / 'home') and '/qualification/run/socket' in os.environ['LUMEN_DATABASE_URL']
    assert RUN.stat().st_dev != Path('/qualification/storage').stat().st_dev
    assert Path('/qualification/transport').stat().st_mode & 0o077 == 0
    deadline = time.monotonic() + 170  # Outer launcher bounds the complete session to180 seconds.
    raw = (Path(__file__).parent / 'fixtures/q10_restored_vaults.json').read_bytes()
    assert len(raw) <= 65536 and hashlib.sha256(raw).hexdigest() == FIXTURE_SHA
    first = json.loads(raw)['fixtures']['first']
    ciphertext = base64.b64decode(first['ciphertext_base64'], validate=True)
    assert len(ciphertext) == first['size'] <= 65536
    assert hashlib.sha256(ciphertext).hexdigest() == first['sha256']
    hostname = 'q12-' + nonce + '.invalid'
    origin = 'https://' + hostname
    ca, chain, key = certificate_files(hostname)
    DIAGNOSTICS.update(ca_public_sha256=hashlib.sha256(ca.read_bytes()).hexdigest(), leaf_chain_sha256=hashlib.sha256(chain.read_bytes()).hexdigest())
    os.environ.update(LUMEN_ORIGIN=origin, LUMEN_COOKIE_SECURE='true',
                      LUMEN_STORAGE_ROOTS=json.dumps({'e3': {'path': '/qualification/storage', 'marker': 'e3'}}))
    Path('/qualification/storage/.lumen-storage').write_text('e3')
    from server.db import connection, migrate
    from server.identity import create_user
    from server.engine import cipher
    migrate()
    password = 'SYNTHETIC E3 ACCOUNT PASSPHRASE ONLY'
    with connection() as db:
        user = create_user('e3-' + nonce + '@test.invalid', 'Lumen E3 synthetic', password, admin=False, db=db)
        target = uuid4()
        config = cipher().encrypt(json.dumps({'root': 'e3'}).encode()).decode()
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'E3 synthetic','filesystem',%s,now(),0,0)", (target, config))
        db.execute("INSERT INTO storage_classes VALUES('vault',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (target,))
    from server.app import app
    import uvicorn
    logging.disable(logging.CRITICAL)
    version = uuid4()
    audited = LimitedReadApp(app, version)
    DIAGNOSTICS['http'] = audited.records
    listener = socket.socket(); listener.bind(('127.0.0.1', 0)); listener.listen(4)
    server = uvicorn.Server(uvicorn.Config(audited, lifespan='off', access_log=False, log_config=None,
                            ssl_certfile=str(chain), ssl_keyfile=str(key), timeout_keep_alive=1, limit_concurrency=4))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    gate = None
    try:
        STAGE = 'TLS-server-start'
        thread.start()
        until = time.monotonic() + 10
        while not server.started and time.monotonic() < until:
            assert thread.is_alive(); time.sleep(.025)
        assert server.started
        context = ssl.create_default_context(cafile=str(ca))
        def request(method, path, body=None, token=None, csrf=None):
            connection = http.client.HTTPConnection(hostname, 443, timeout=5)
            connection.sock = context.wrap_socket(socket.create_connection(listener.getsockname(), timeout=5), server_hostname=hostname)
            headers = {'Origin': origin, 'Content-Type': 'application/json' if path.endswith('/password') else 'application/octet-stream'}
            if token: headers['Cookie'] = 'lumen_session=' + token
            if csrf: headers['X-Lumen-CSRF'] = csrf
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                data = response.read(65537)
                assert response.status == 200 and len(data) <= 65536
                return response, json.loads(data)
            finally:
                connection.close()
        response, login = request('POST', '/api/auth/mobile/password', json.dumps({'email': user['email'], 'password': password}).encode())
        cookie = SimpleCookie(); cookie.load(response.getheader('Set-Cookie'))
        assert cookie['lumen_session']['secure'] and cookie['lumen_session']['httponly']
        token, csrf = cookie['lumen_session'].value, login['csrf']
        _, profile = request('GET', '/api/me', token=token)
        profile = profile['user']
        assert profile['id'] == str(user['id']) and profile['admin'] is False
        assert profile['device_kind'] == 'mobile' and profile['device_id'] and 'vault_sync' in profile['capabilities']
        _, receipt = request('POST', '/api/vault/personal/versions/' + str(version), ciphertext, token, csrf)
        assert receipt['applied'] and receipt['head']['sha256'] == first['sha256']
        with connection() as db:
            expiry = db.execute('SELECT expires FROM sessions WHERE csrf=%s AND user_id=%s', (csrf, user['id'])).fetchone()['expires'].timestamp()
        gate = FixedConnect('/qualification/transport/connect.sock', hostname, listener.getsockname(), deadline).start()
        audited.native = True
        bootstrap = {'schema': 1, 'nonce': nonce, 'server_pin': pin,
                     'ca_der': base64.b64encode(ssl.PEM_cert_to_DER_cert(ca.read_text())).decode(),
                     'credential': {'origin': origin, 'token': token, 'csrf': csrf, 'user': str(user['id']),
                                    'version': str(version), 'expires': expiry}}
        wire = json.dumps(bootstrap).encode() + b'\n'
        assert len(wire) <= 16384
        sys.stdout.buffer.write(wire); sys.stdout.buffer.flush()  # Private pipe to launcher, never stdout/logs.
        assert select.select([sys.stdin], [], [], max(0, deadline - time.monotonic()))[0]
        assert sys.stdin.buffer.readline(16) == b'DONE\n'
        expected = [('POST', '/api/auth/mobile/password'), ('GET', '/api/me'),
                    ('POST', '/api/vault/personal/versions/' + str(version)),
                    ('GET', '/api/vault/personal/versions'),
                    ('GET', '/api/vault/personal/versions/' + str(version) + '/content')]
        assert [(r['method'], r['path']) for r in audited.records] == expected
        assert all(r['status'] == 200 for r in audited.records)
        assert not gate.errors and 1 <= len(gate.records) <= 4
        with connection() as db:
            rows = db.execute('SELECT id,sha256,size,current FROM vault_versions').fetchall()
        assert len(rows) == 1 and rows[0]['id'] == version and rows[0]['current']
        assert rows[0]['sha256'] == first['sha256'] and rows[0]['size'] == first['size']
        return {'status': 'PASS_MOBILE_TLS_READ_ONLY', 'requests': audited.records, 'http_count': 5,
                'native_get_count': 2, 'native_write_count': 0, 'real_mobile_admin': False,
                'ciphertext_sha256': first['sha256'], 'ciphertext_size': first['size'],
                'version': str(version), 'connect': gate.records,
                'ca_public_sha256': hashlib.sha256(ca.read_bytes()).hexdigest(),
                'leaf_chain_sha256': hashlib.sha256(chain.read_bytes()).hexdigest(),
                'native_negative_controls': False, 'swift_login': False, 'whole_ui': False}
    finally:
        if gate is not None: gate.close()
        server.should_exit = True
        thread.join(3)
        listener.close()
        assert not thread.is_alive()
