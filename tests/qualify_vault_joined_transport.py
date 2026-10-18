"""D0/readback/CAS only. Imported solely by the new private runner, never pytest discovery."""
import base64
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import resource
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

MAX_BYTES = 64 * 1024
MAX_REQUESTS = 40
MAX_VERSIONS = 3
FIXTURE_SHA = '807e16feee09a3aa3d149cad234ca3d072b5889c44f623f21ab24d409e72689c'
RUN = Path('/qualification/run')
STAGE = 'fixture-and-isolation'
DIAGNOSTICS = {'native': []}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def process(command, payload, env, diagnostic=None):
    assert len(payload) <= MAX_BYTES
    def child_limit():
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_BYTES, MAX_BYTES))
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=output,
                                 stderr=subprocess.DEVNULL, env=env, preexec_fn=child_limit)
        try:
            child.communicate(payload, timeout=20)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)
            if diagnostic is not None:
                diagnostic['child_returncode'] = child.returncode
            raise AssertionError('bounded child timeout') from None
        output.seek(0)
        data = output.read(MAX_BYTES + 1)
        if diagnostic is not None:
            diagnostic.update(child_returncode=child.returncode, stdout_bytes=len(data), stdout_sha256=digest(data))
        assert len(data) <= MAX_BYTES
        return child.returncode, data


def broker(root, commands):
    assert len(commands) <= 12
    wire = bytearray()
    for fields in [*commands, ['shutdown']]:
        assert len(fields) <= 32
        payload = struct.pack('>I', len(fields))
        for field in fields:
            value = field.encode()
            assert len(value) <= 8192
            payload += struct.pack('>I', len(value)) + value
        wire += struct.pack('>I', len(payload)) + payload
    code, data = process(['/qualification/broker', '--laboratory-only', str(root)], wire, dict(os.environ))
    assert code == 0
    replies = []
    while data:
        assert len(data) >= 4
        length = struct.unpack('>I', data[:4])[0]
        assert 4 <= length <= MAX_BYTES and len(data) >= 4 + length
        frame, data = data[4:4 + length], data[4 + length:]
        count = struct.unpack('>I', frame[:4])[0]
        frame = frame[4:]
        assert 1 <= count <= 128
        fields = []
        for _ in range(count):
            assert len(frame) >= 4
            size = struct.unpack('>I', frame[:4])[0]
            frame = frame[4:]
            assert size <= 8192 and len(frame) >= size
            fields.append(frame[:size].decode())
            frame = frame[size:]
        assert not frame and fields[0] == 'ok'
        replies.append(fields[1:])
    assert len(replies) == len(commands) + 1
    return replies[:-1]


def certificate_files(hostname=None):
    from cryptography import x509
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    now = datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Lumen owned Q10 temporary CA')])
    root = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Lumen owned TLS')]))
            .issuer_name(name).public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)] if hostname else [x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), True)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))
    ca, chain, private = RUN / 'ca.pem', RUN / 'chain.pem', RUN / 'leaf.key'
    ca.write_bytes(root.public_bytes(serialization.Encoding.PEM))
    chain.write_bytes(leaf.public_bytes(serialization.Encoding.PEM) + ca.read_bytes())
    private.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
    assert private.stat().st_mode & 0o077 == 0
    return ca, chain, private


class LimitedApp:
    def __init__(self, app):
        self.app, self.records = app, []

    async def __call__(self, scope, receive, send):
        assert scope['type'] == 'http' and len(self.records) < MAX_REQUESTS
        path, method = scope['path'], scope['method']
        assert (method == 'GET' and path in ('/bridge/me', '/bridge/vault')) or (
            method in ('GET', 'POST') and re.fullmatch(r'/bridge/vault/[0-9a-f-]{36}(/content)?', path))
        record = dict(method=method, path=path, input_bytes=0, output_bytes=0, status=None)
        self.records.append(record)
        body = hashlib.sha256()
        async def bounded_receive():
            message = await receive()
            if message['type'] == 'http.request':
                raw = message.get('body', b'')
                record['input_bytes'] += len(raw)
                assert record['input_bytes'] <= MAX_BYTES
                body.update(raw)
            return message
        async def bounded_send(message):
            if message['type'] == 'http.response.start':
                record['status'] = message['status']
            if message['type'] == 'http.response.body':
                record['output_bytes'] += len(message.get('body', b''))
                assert record['output_bytes'] <= MAX_BYTES
            await send(message)
        from server.db import connection
        with connection() as db:
            count = db.execute('SELECT count(*) n FROM vault_versions').fetchone()['n']
        assert count <= MAX_VERSIONS
        if method == 'POST' and count == MAX_VERSIONS:
            with connection() as db:
                assert db.execute('SELECT 1 FROM vault_versions WHERE id=%s', (path.rsplit('/', 1)[1],)).fetchone()
        await self.app(scope, bounded_receive, bounded_send)
        record['input_sha256'] = body.hexdigest()


def run(slice_name='d0-cas'):
    global STAGE
    # This sentinel is created by the reviewed private bootstrap, never by normal app/test imports.
    assert os.environ['HOME'] == str(RUN / 'home')
    assert os.environ['LUMEN_DATABASE_URL'].find('/qualification/run/socket') >= 0
    assert RUN.stat().st_dev != Path('/qualification/storage').stat().st_dev
    raw = (Path(__file__).parent / 'fixtures/q10_restored_vaults.json').read_bytes()
    assert len(raw) <= MAX_BYTES and digest(raw) == FIXTURE_SHA
    fixture = json.loads(raw)
    first = fixture['fixtures']['first']  # Exactly one ciphertext is decoded; other three remain oracle metadata.
    ciphertext = base64.b64decode(first['ciphertext_base64'], validate=True)
    assert len(ciphertext) == first['size'] <= MAX_BYTES and digest(ciphertext) == first['sha256']
    master, expected = fixture['master_passphrase'], first['expected']['fields']
    assert len(expected) == 7 and first['expected']['entry_count'] == 1
    STAGE = 'TLS-server-start'
    ca, chain, private = certificate_files()
    DIAGNOSTICS.update(ca_public_sha256=digest(ca.read_bytes()), leaf_chain_sha256=digest(chain.read_bytes()))
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(4)
    listener.set_inheritable(False)
    origin = 'https://127.0.0.1:' + str(listener.getsockname()[1])
    os.environ.update(LUMEN_ORIGIN=origin, LUMEN_COOKIE_SECURE='true',
                      LUMEN_STORAGE_ROOTS=json.dumps({'joined-fixture': {'path': '/qualification/storage', 'marker': 'joined'}}))
    Path('/qualification/storage/.lumen-storage').write_text('joined')
    from server.db import connection, migrate
    migrate()
    from server.identity import create_user
    from server.devices import issue_device
    from server.engine import cipher
    with connection() as db:
        user = create_user('joined-' + uuid4().hex + '@test.invalid', 'Lumen synthetic Q10',
                           'SYNTHETIC ACCOUNT PASSPHRASE ONLY', db=db)
        devices = [issue_device(db, user['id'], 'Lumen Q10 peer ' + str(i), ['vault_sync']) for i in range(2)]
        target = uuid4()
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'Owned Q10','filesystem',%s,now(),0,0)",
                   (target, cipher().encrypt(json.dumps({'root': 'joined-fixture'}).encode()).decode()))
        db.execute("INSERT INTO storage_classes VALUES('vault',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (target,))
    from server.app import app
    import uvicorn
    logging.disable(logging.CRITICAL)
    audited = LimitedApp(app)
    DIAGNOSTICS['http'] = audited.records
    application, options, lost_ack = audited, {}, None
    if slice_name == 'lost-ack':
        import importlib.util
        spec = importlib.util.spec_from_file_location('lost_ack_case', Path(__file__).with_name('qualify_vault_joined_lost_ack.py'))
        lost_ack = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lost_ack)
        application = lost_ack.LostAckApp(audited)
        options['http'] = 'h11'
    server = uvicorn.Server(uvicorn.Config(application, lifespan='off', access_log=False, log_config=None,
                            ssl_certfile=str(chain), ssl_keyfile=str(private), timeout_keep_alive=1, limit_concurrency=4, **options))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        assert thread.is_alive()
        time.sleep(0.025)
    assert server.started
    roots, envs = [], []
    try:
        for index, device in enumerate(devices):
            root = RUN / ('peer' + str(index))
            root.mkdir(mode=0o700)
            config = root / 'config/lumen-server'
            config.mkdir(parents=True, mode=0o700)
            (config / 'connection.json').write_text(json.dumps(dict(server=origin, token=device['token'], ca_file=str(ca))))
            roots.append(root)
            envs.append(dict(os.environ, XDG_CONFIG_HOME=str(root / 'config'), PYTHONPATH='/qualification/desktop'))
        def native(index, operation, failure=False, **args):
            diagnostic = dict(operation=operation, peer=index)
            if len(DIAGNOSTICS['native']) < MAX_REQUESTS:
                DIAGNOSTICS['native'].append(diagnostic)
            code, result = process([sys.executable, '-B', '/qualification/desktop/vault_sync.py'],
                                   json.dumps(dict(root=str(roots[index]), op=operation, **args)).encode(), envs[index], diagnostic)
            if failure:
                assert code != 0
                return
            assert code == 0
            return json.loads(result)
        STAGE = 'TLS-negatives'
        # TLS negatives finish at handshake; no request reaches the application.
        count = len(audited.records)
        for context, name in [(ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), '127.0.0.1'),
                              (ssl.create_default_context(cafile=str(ca)), 'wrong.invalid')]:
            try:
                with socket.create_connection(listener.getsockname(), timeout=2) as sock:
                    with context.wrap_socket(sock, server_hostname=name):
                        raise AssertionError('Invalid TLS accepted')
            except ssl.SSLCertVerificationError:
                pass
        assert len(audited.records) == count
        STAGE = 'Desktop-restore-readback'
        source = RUN / 'first.kdbx'
        source.write_bytes(ciphertext)
        broker(roots[0], [['restore-sync', str(source), master, first['sha256']]])
        row = broker(roots[0], [['open', master], ['list']])[1]
        assert len(row) == 6
        identity = row[0]
        fields = broker(roots[0], [['open', master], *[['get', identity, key] for key in expected]])[1:]
        assert {key: value[0] for key, value in zip(expected, fields)} == expected
        STAGE = 'D0-publish'
        a = native(0, 'info')
        assert a['versions'] == []
        d0 = str(uuid4())
        d0_hash = digest((roots[0] / 'vault.kdbx').read_bytes())
        assert a['local_hash'] == d0_hash
        uploaded = native(0, 'upload', scope=a['scope'], local_hash=a['local_hash'], id=d0, expected='')
        assert uploaded['applied'] and uploaded['head']['id'] == d0
        assert uploaded['version']['sha256'] == uploaded['head']['sha256'] == d0_hash
        b = native(1, 'info')
        incoming = native(1, 'download', scope=b['scope'], id=d0, sha256=d0_hash)
        assert incoming['sha256'] == digest(Path(incoming['path']).read_bytes()) == d0_hash
        broker(roots[1], [['restore-sync', incoming['path'], master, incoming['sha256']]])
        STAGE = 'D0-peer-readback'
        # Verify the received original before any put can replace its fields.
        initial_b = broker(roots[1], [['open', master], ['list']])[1]
        assert len(initial_b) == 6 and initial_b[0] == identity
        initial_fields_b = broker(roots[1], [['open', master], *[['get', identity, key] for key in expected]])[1:]
        assert {key: value[0] for key, value in zip(expected, initial_fields_b)} == expected
        if lost_ack is not None:
            STAGE = 'lost-ack'
            result = lost_ack.run(roots=roots, envs=envs, broker=broker, audited=audited,
                                  loss=application, expected=expected, identity=identity, d0=d0,
                                  diagnostics=DIAGNOSTICS, master=master, scope=a['scope'])
            result.update(fixture_sha256=FIXTURE_SHA, ciphertexts_decoded=1,
                          ca_public_sha256=digest(ca.read_bytes()), leaf_chain_sha256=digest(chain.read_bytes()),
                          tls_empty_trust_rejected=True, tls_wrong_hostname_rejected=True)
            return result
        STAGE = 'CAS-conflict'
        for index, note in [(0, 'Lumen independent Desktop A'), (1, 'Lumen independent Desktop B')]:
            updated = dict(expected, Notes=note)
            broker(roots[index], [['open', master], ['put', identity, *[v for item in updated.items() for v in item]]])
        a, b = native(0, 'info'), native(1, 'info')
        winner_id, branch_id = str(uuid4()), str(uuid4())
        winner = native(1, 'upload', scope=b['scope'], local_hash=b['local_hash'], id=winner_id, expected=d0)
        conflict = native(0, 'upload', scope=a['scope'], local_hash=a['local_hash'], id=branch_id, expected=d0)
        assert winner['applied'] and not conflict['applied'] and conflict['head']['id'] == winner_id
        assert conflict['version']['parent'] == d0 and conflict['version']['id'] == branch_id
        STAGE = 'negative-controls'
        # Same UUID with changed ciphertext must409, not another version or overwrite.
        native(0, 'upload', failure=True, scope=a['scope'], local_hash=a['local_hash'], id=d0, expected='')
        before = (roots[0] / 'vault.kdbx').read_bytes()
        native(0, 'download', failure=True, scope=a['scope'], id=winner_id, sha256='0' * 64)
        assert (roots[0] / 'vault.kdbx').read_bytes() == before
        STAGE = 'return-adopt'
        incoming = native(0, 'download', scope=a['scope'], id=winner_id, sha256=winner['version']['sha256'])
        broker(roots[0], [['open', master], ['adopt-sync', incoming['path'], incoming['sha256'], a['local_hash']]])
        values = broker(roots[0], [['open', master], *[['get', identity, key] for key in expected]])[1:]
        assert {key: value[0] for key, value in zip(expected, values)} == dict(expected, Notes='Lumen independent Desktop B')
        assert (roots[0] / ('sync-before-' + digest(before) + '.kdbx')).read_bytes() == before
        with connection() as db:
            rows = db.execute('SELECT id,parent,current,sha256,size FROM vault_versions').fetchall()
        assert len(rows) == MAX_VERSIONS and {str(v['id']) for v in rows} == {d0, winner_id, branch_id}
        assert [str(v['id']) for v in rows if v['current']] == [winner_id]
        assert any(r['status'] == 409 and r['method'] == 'POST' for r in audited.records)
        return dict(status='PASS_D0_TLS_CAS_ONLY', fixture_sha256=FIXTURE_SHA, ciphertexts_decoded=1,
                    ca_public_sha256=digest(ca.read_bytes()), leaf_chain_sha256=digest(chain.read_bytes()),
                    tls_empty_trust_rejected=True, tls_wrong_hostname_rejected=True, requests=audited.records,
                    version_count=len(rows), maximum_requests=MAX_REQUESTS, maximum_bytes=MAX_BYTES,
                    current_head=winner_id, retained_branch=branch_id, lost_ack_executed=False, mobile_executed=False,
                    actual_dedicated_volume_guard_unmodified=True, seven_current_fields_equal=True)
    finally:
        server.should_exit = True
        thread.join(timeout=3)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=2)
        listener.close()
        assert not thread.is_alive(), 'TLS server did not stop'
