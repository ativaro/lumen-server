"""No Apple credentials or devices: protected synthetic keys, mock APNs, real local HTTP/2."""
import logging

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from server import mobile_push
from server.db import connection
from server.engine import cipher
from server.identity import digest
from test_vault_remote_unlock import make, mobile
from test_vault_remote_unlock import vault as vault
from test_vault_remote_unlock import private_key as private_key

TOKEN = 'abcdef01' * 8
PUSH = '/api/mobile/push'


@pytest.fixture(autouse=True)
def no_live_provider(monkeypatch):
    for key in ('KEY_FILE', 'KEY_ID', 'TEAM_ID', 'TOPIC', 'ENVIRONMENT'):
        monkeypatch.delenv('LUMEN_APNS_' + key, raising=False)


@pytest.fixture
def provider(monkeypatch, tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    path = tmp_path / 'synthetic-apns.p8'
    path.write_bytes(pem)
    path.chmod(0o600)
    for suffix, value in {'KEY_FILE': str(path), 'KEY_ID': 'A123456789', 'TEAM_ID': 'B123456789',
                          'TOPIC': 'li.example.Lumen', 'ENVIRONMENT': 'sandbox'}.items():
        monkeypatch.setenv('LUMEN_APNS_' + suffix, value)
    records = []

    class Client:
        def __init__(self, **kwargs):
            assert kwargs == {'http1': False, 'http2': True, 'timeout': 3, 'trust_env': False, 'follow_redirects': False}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            records.append({'url': url, **kwargs})
            return httpx.Response(200)

    monkeypatch.setattr(mobile_push.httpx, 'Client', Client)
    return key, path, records, Client


def test_missing_provider_does_not_claim_push_or_break_vault(vault):
    owner, _, phone, _, _ = vault
    assert phone.get(PUSH).json() == {'available': False, 'enabled': False, 'revision': 0}
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).status_code == 409
    assert owner.get(PUSH).status_code == 403
    assert make(vault)['state'] == 'pending'
    assert phone.delete(PUSH).json() == {'available': False, 'enabled': False, 'revision': 1}


def test_optin_is_explicit_encrypted_and_never_echoes_token(vault, provider):
    owner, _, phone, _, _ = vault
    assert phone.get(PUSH).json() == {'available': True, 'enabled': False, 'revision': 0}
    response = phone.put(PUSH, json={'token': TOKEN.upper(), 'revision': 0})
    assert response.status_code == 200 and response.json() == {'available': True, 'enabled': True, 'revision': 1}
    assert TOKEN not in response.text
    with connection() as db:
        stored = db.execute('SELECT token_cipher FROM mobile_push_tokens WHERE user_id=%s', (vault[1]['id'],)).fetchone()['token_cipher']
        assert TOKEN not in stored and cipher().decrypt(stored.encode()).decode() == TOKEN
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 1, 'environment': 'production'}).status_code == 422
    for value in ('not-private-token', 'a' * 63, 'a' * 65, 'a' * 202, '../' * 30):
        response = phone.put(PUSH, json={'token': value, 'revision': 1})
        assert response.status_code == 422 and value not in response.text
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 0}, headers={'X-Lumen-CSRF': 'wrong'}).status_code == 403
    assert phone.delete(PUSH).json() == {'available': True, 'enabled': False, 'revision': 2}
    assert phone.get(PUSH).json()['enabled'] is False
    assert owner.put(PUSH, json={'token': TOKEN, 'revision': 0}).status_code == 403


def test_only_current_opted_in_mobile_receives_generic_bound_hint(vault, provider):
    _, user, phone, _, _ = vault
    key, _, records, _ = provider
    phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    other = mobile(user)
    # A second paired device has not opted in.
    assert other.get(PUSH).json()['enabled'] is False
    row = make(vault)
    assert len(records) == 1
    sent = records[0]
    assert sent['url'] == 'https://api.sandbox.push.apple.com/3/device/' + TOKEN
    assert sent['json'] == {'aps': {'alert': 'Lumen: Eine Entsperranfrage wartet auf Freigabe.'}, 'lumen_vault_unlock_request': row['id']}
    assert set(sent['headers']) == {'authorization', 'apns-topic', 'apns-push-type', 'apns-priority', 'apns-expiration'}
    token = sent['headers']['authorization'].removeprefix('bearer ')
    assert jwt.get_unverified_header(token) == {'alg': 'ES256', 'kid': 'A123456789', 'typ': 'JWT'}
    claims = jwt.decode(token, key.public_key(), algorithms=['ES256'], issuer='B123456789')
    assert set(claims) == {'iss', 'iat'}
    assert sent['headers']['apns-topic'] == 'li.example.Lumen'
    assert sent['headers']['apns-expiration'].isdigit()
    assert TOKEN not in str(phone.get(PUSH).json())


@pytest.mark.parametrize('mode', ['revoked', 'session_expired', 'revision', 'notifications', 'vault_sync', 'logout'])
def test_revoked_or_changed_mobile_grants_receive_no_hint(vault, provider, mode):
    _, user, phone, _, _ = vault
    phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    proof = digest(phone.cookies['lumen_session'])
    if mode == 'logout':
        phone.post('/api/auth/logout').raise_for_status()
    else:
        with connection() as db:
            if mode == 'session_expired':
                db.execute("UPDATE sessions SET expires=now()-interval '1 second' WHERE token_hash=%s", (proof,))
            else:
                device = db.execute('SELECT device_id FROM sessions WHERE token_hash=%s', (proof,)).fetchone()['device_id']
                if mode == 'revoked':
                    db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device,))
                elif mode == 'revision':
                    db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device,))
                else:
                    db.execute('UPDATE devices SET capabilities=array_remove(capabilities,%s) WHERE id=%s', (mode, device))
    assert make(vault)['state'] == 'pending'
    assert provider[2] == []
    if mode == 'notifications':
        assert phone.get(PUSH).status_code == 403
    elif mode == 'vault_sync':
        # Generic push remains available; the Vault recipient check below must still exclude it.
        assert phone.get(PUSH).status_code == 200
    with connection(user['id']) as db:
        assert db.execute('SELECT * FROM lumen_mobile_push_recipients()').fetchall() == []


def test_provider_failure_is_advisory_and_unregistered_token_fenced(vault, provider, monkeypatch, caplog):
    _, _, phone, _, _ = vault
    phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
    def failed(*args, **kwargs):
        raise httpx.ConnectError(TOKEN)

    with caplog.at_level(logging.INFO):
        monkeypatch.setattr(provider[3], 'post', failed)
        assert make(vault)['state'] == 'pending'
    assert TOKEN not in caplog.text
    monkeypatch.setattr(provider[3], 'post', lambda *a, **kw: httpx.Response(410, json={'reason': 'Unregistered'}))
    assert make(vault)['state'] == 'pending'
    assert phone.get(PUSH).json() == {'available': True, 'enabled': False, 'revision': 2}
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 1}).status_code == 409
    with connection() as db:
        row = db.execute('SELECT revision,token_cipher FROM mobile_push_tokens WHERE user_id=%s', (vault[1]['id'],)).fetchone()
        assert row == {'revision': 2, 'token_cipher': None}


def test_provider_key_validation_and_fixed_host(vault, provider, monkeypatch):
    _, path, _, _ = provider
    assert mobile_push.config()['host'] == 'api.sandbox.push.apple.com'
    path.chmod(0o644)
    assert mobile_push.config() is None
    path.chmod(0o600)
    monkeypatch.setenv('LUMEN_APNS_ENVIRONMENT', 'https://attacker.invalid')
    assert mobile_push.config() is None
    monkeypatch.setenv('LUMEN_APNS_ENVIRONMENT', 'production')
    assert mobile_push.config()['host'] == 'api.push.apple.com'
    monkeypatch.setenv('LUMEN_APNS_TOPIC', 'invalid\r\nheader')
    assert mobile_push.config() is None


def test_http_client_log_filter_hides_token_url(caplog):
    with caplog.at_level(logging.DEBUG):
        logging.getLogger('httpx').info('HTTP Request: POST %s', 'https://api.push.apple.com/3/device/' + TOKEN)
        logging.getLogger('hpack.hpack').debug('Encoded header %s', TOKEN)
    assert TOKEN not in caplog.text


def test_real_http2_client_negotiates_local_tls(tmp_path):
    import socket
    import ssl
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from h2.config import H2Configuration
    from h2.connection import H2Connection
    from h2.events import RequestReceived

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.oid.NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
            .not_valid_after(now+timedelta(minutes=1)).add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path/'cert.pem', tmp_path/'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    server_tls.set_alpn_protocols(['h2'])
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(5)

        def serve():
            raw, _ = listener.accept()
            with server_tls.wrap_socket(raw, server_side=True) as sock:
                sock.settimeout(5)
                assert sock.selected_alpn_protocol() == 'h2'
                protocol = H2Connection(config=H2Configuration(client_side=False))
                protocol.initiate_connection()
                sock.sendall(protocol.data_to_send())
                while True:
                    data = sock.recv(65536)
                    if not data:
                        return
                    for event in protocol.receive_data(data):
                        if isinstance(event, RequestReceived):
                            protocol.send_headers(event.stream_id, [(':status', '200')], end_stream=True)
                            sock.sendall(protocol.data_to_send())
                            # Keep reading until the client closes; unread SETTINGS can cause a reset.
                    sock.sendall(protocol.data_to_send())

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(serve)
            with httpx.Client(http1=False, http2=True, trust_env=False, verify=ssl.create_default_context(cafile=str(cert_path)), timeout=5) as client:
                response = client.get(f'https://localhost:{listener.getsockname()[1]}/synthetic')
                assert response.status_code == 200 and response.http_version == 'HTTP/2'
            future.result(timeout=5)


def test_provider_jwt_is_reused_for_thirty_minutes_after_issue(provider, monkeypatch):
    settings = mobile_push.config()
    wall, monotonic = [1799], [5000]
    monkeypatch.setattr(mobile_push.time, 'time', lambda: wall[0])
    monkeypatch.setattr(mobile_push.time, 'monotonic', lambda: monotonic[0])
    monkeypatch.setattr(mobile_push, '_provider_tokens', {})
    args = settings['pem'], settings['team'], settings['key_id']
    first = mobile_push.provider_token(*args)
    wall[0], monotonic[0] = 1801, 5002
    assert mobile_push.provider_token(*args) == first
    wall[0], monotonic[0] = 3599, 6800
    second = mobile_push.provider_token(*args)
    assert second != first
    assert jwt.decode(second, provider[0].public_key(), algorithms=['ES256'], options={'verify_iat': False})['iat'] == 3599


@pytest.mark.parametrize('already_enabled', [False, True])
def test_delayed_put_cannot_reenable_after_explicit_disable(vault, provider, monkeypatch, already_enabled):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    _, user, phone, _, _ = vault
    expected = 0
    if already_enabled:
        phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).raise_for_status()
        expected = 1
    entered, release = Event(), Event()
    original = mobile_push.principal

    def delayed(db, request):
        result = original(db, request)
        if request.method == 'PUT':
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(mobile_push, 'principal', delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(phone.put, PUSH, json={'token': TOKEN, 'revision': expected})
        try:
            assert entered.wait(5)
            disabled = phone.delete(PUSH)
            assert disabled.status_code == 200
            assert disabled.json() == {'available': True, 'enabled': False, 'revision': expected+1}
        finally:
            release.set()
        assert pending.result(timeout=5).status_code == 409
    assert phone.get(PUSH).json() == {'available': True, 'enabled': False, 'revision': expected+1}
    with connection(user['id']) as db:
        assert db.execute('SELECT * FROM lumen_mobile_push_recipients()').fetchall() == []
    # A later explicit opt-in with the new revision still works.
    enabled = phone.put(PUSH, json={'token': TOKEN, 'revision': expected+1})
    assert enabled.status_code == 200 and enabled.json()['revision'] == expected+2


def test_registration_revision_validation_and_delete_is_unconditional(vault, provider):
    _, _, phone, _, _ = vault
    for revision in (-1, True, '0', 0.5, None):
        assert phone.put(PUSH, json={'token': TOKEN, 'revision': revision}).status_code == 422
    assert phone.put(PUSH, json={'token': TOKEN}).status_code == 422
    assert phone.delete(PUSH).json()['revision'] == 1
    assert phone.delete(PUSH).json()['revision'] == 2
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 0}).status_code == 409
    assert phone.put(PUSH, json={'token': TOKEN, 'revision': 2}).json()['revision'] == 3
