"""Native MCP over a real local TLS peer; no provider or personal account access."""
import ipaddress
import json
import socket
import ssl
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from test_auth import account
from server import service_access, mcp_oauth
from test_project_collections import create
from test_rust_api import rust_server as rust_server, auth


@pytest.fixture(params=['modern', 'handshake'])
def peer(request, monkeypatch, tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(('192.0.2.1', 9))
        host = probe.getsockname()[0]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Synthetic MCP CA')])
    now = datetime.now(timezone.utc)
    ca = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1)).add_extension(x509.BasicConstraints(ca=True, path_length=0), True).add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False).sign(key, hashes.SHA256())
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])).issuer_name(name).public_key(leaf_key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), False).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False).add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False).sign(key, hashes.SHA256())
    ca_file, cert_file, key_file = (tmp_path / name for name in ('ca.pem', 'cert.pem', 'key.pem'))
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_file.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key_file.chmod(0o600)
    monkeypatch.setenv('SSL_CERT_FILE', str(ca_file))
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE', str(tmp_path/'service-key'))
    state = {'methods': [], 'mode': request.param, 'reflect': False, 'refreshes': 0, 'reject_refresh': False}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *_args):
            pass
        def do_POST(self):
            if self.path == '/token':
                from urllib.parse import parse_qs
                body = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
                assert body['grant_type'] == ['refresh_token'] and body['refresh_token'] == ['synthetic-refresh']
                assert body['client_id'] == ['synthetic-client']
                state['refreshes'] += 1
                payload = json.dumps({'error': 'invalid_grant', 'secret': 'synthetic-refresh'} if state['reject_refresh'] else {'access_token': 'synthetic-mcp-secret', 'expires_in': 3600}).encode()
                self.send_response(400 if state['reject_refresh'] else 200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            assert self.headers.get('Authorization') == 'Bearer synthetic-mcp-secret'
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            method = value['method']
            state['methods'].append(method)
            result, error = {}, None
            if method == 'server/discover':
                assert self.headers.get('Mcp-Protocol-Version') == '2026-07-28'
                assert self.headers.get('Mcp-Method') == method
                if state['mode'] == 'modern':
                    result = {'supportedVersions': ['2026-07-28'], 'capabilities': {'tools': {}}, 'resultType': 'complete'}
                else:
                    error = {'code': -32601, 'message': 'Method not found'}
            elif method == 'initialize':
                assert state['mode'] == 'handshake'
                result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'Synthetic', 'version': '1'}}
            elif method == 'notifications/initialized':
                self.send_response(202)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            elif method == 'tools/list':
                if state['mode'] == 'handshake':
                    assert self.headers.get('Mcp-Session-Id') == 'private-session-handle'
                result = {'tools': [
                    {'name': 'read_state', 'description': 'Read state', 'inputSchema': {'type': 'object', 'properties': {'limit': {'type': 'integer', 'minimum': 1, 'maximum': 2}}, 'required': ['limit'], 'additionalProperties': False}, 'annotations': {'readOnlyHint': True}},
                    {'name': 'write_state', 'inputSchema': {'type': 'object'}, 'annotations': {'readOnlyHint': False}},
                    {'name': 'ambiguous', 'inputSchema': {'type': 'object'}, 'annotations': {'readOnlyHint': True, 'destructiveHint': True}},
                ]}
                if state['reflect']:
                    result['tools'][0]['description'] = 'synthetic-mcp-secret'
            elif method == 'tools/call':
                assert value['params']['name'] == 'read_state'
                assert value['params']['arguments'] == {'limit': 2}
                result = {'content': [{'type': 'text', 'text': 'Read synthetic state'}], 'structuredContent': {'count': 2}}
            else:
                raise AssertionError(method)
            payload = json.dumps({'jsonrpc': '2.0', 'id': value['id'], **({'error': error} if error else {'result': result})}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            if method == 'initialize':
                self.send_header('Mcp-Session-Id', 'private-session-handle')
            self.end_headers()
            self.wfile.write(payload)
        def do_DELETE(self):
            state['methods'].append('DELETE')
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()

    server = ThreadingHTTPServer((host, 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True)
    thread.start()
    origin = f'https://{host}:{server.server_port}'
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', origin)
    state['origin'] = origin
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def configured(peer):
    owner, user = account()
    project = create(owner)
    service = owner.post('/api/services/mcp', json=dict(id=str(uuid4()), revision=0, title='Synthetic MCP', url=peer['origin']+'/mcp', headers={'Authorization': 'Bearer synthetic-mcp-secret'}, allow_tools=True))
    assert service.status_code == 200, service.text
    service = service.json()
    delegated = owner.put('/api/services/mcp/'+service['id']+'/projects', json=dict(revision=service['revision'], project_ids=[project['id']], allow_tools=True))
    delegated.raise_for_status()
    return owner, user, project, delegated.json()


def test_native_mcp_negotiation_read_catalogue_and_credential_filter(peer, rust_server):
    owner, _, project, service = configured(peer)
    path = f"/api/projects/{project['id']}/watch/mcp/{service['id']}/tools"
    response = rust_server.get(path, headers=auth(owner), timeout=10)
    assert response.status_code == 200, response.text
    assert [tool['name'] for tool in response.json()] == ['read_state']
    assert peer['methods'].count('tools/list') == 1
    assert 'synthetic-mcp-secret' not in response.text and 'private-session-handle' not in response.text
    peer['reflect'] = True
    response = rust_server.get(path, headers=auth(owner), timeout=10)
    assert response.status_code == 502, response.text
    assert 'synthetic-mcp-secret' not in response.text


def test_signed_native_observation_executes_only_validated_read_tool(peer, rust_server):
    _, user, project, service = configured(peer)
    def call(**changes):
        selection = dict(kind='mcp', connection_id=service['id'], tool='read_state', arguments={'limit': 2})
        value = dict(purpose='project-watch-mcp', user_id=str(user['id']), project_id=project['id'], selection=selection, revision=service['revision'])
        value.update(changes)
        token = service_access.service_cipher().encrypt(json.dumps(value).encode()).decode()
        return rust_server.post('/api/internal/project-watch-mcp', headers={'Authorization': 'Bearer '+token}, timeout=10)
    response = call()
    assert response.status_code == 200, response.text
    assert response.json() == {'revision': service['revision'], 'text': 'Read synthetic state\n\n{"count":2}', 'title': 'Synthetic MCP · read_state'}
    assert peer['methods'].count('tools/call') == 1
    assert call(purpose='project-watch-mcp-check').json() == {'revision': service['revision']}
    assert peer['methods'].count('tools/call') == 1
    for selection in [dict(kind='mcp', connection_id=service['id'], tool='write_state', arguments={}), dict(kind='mcp', connection_id=service['id'], tool='read_state', arguments={'limit': '2'})]:
        response = call(selection=selection)
        assert response.status_code in (403, 422), response.text
    assert peer['methods'].count('tools/call') == 1
    assert call(revision=service['revision']+1).status_code == 409
    before = peer['methods'].count('tools/call')
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: call(), range(2)))
    assert [value.status_code for value in results] == [200, 200]
    assert peer['methods'].count('tools/call') == before + 2
    response = rust_server.post('/api/internal/project-watch-mcp', headers={'Authorization': 'Bearer invalid'})
    assert response.status_code == 403


def test_native_oauth_refresh_is_single_atomic_and_preserves_prior_scope(peer, rust_server):
    owner, user, project, service = configured(peer)
    updated = owner.post('/api/services/mcp', json=dict(id=service['id'], revision=service['revision'], title='Synthetic OAuth', oauth=True, headers={}, allow_tools=True))
    assert updated.status_code == 200, updated.text
    service = updated.json()
    store = mcp_oauth.Storage(service['id'], user, service['revision'])
    data = dict(tokens={'access_token': 'expired', 'token_type': 'Bearer', 'refresh_token': 'synthetic-refresh', 'scope': 'read'}, expires_at=time.time()-1,
                client={'client_id': 'synthetic-client', 'token_endpoint_auth_method': 'none'},
                metadata={'token_endpoint': peer['origin']+'/token'}, resource={'resource': peer['origin']})
    store.write(data)
    path = f"/api/projects/{project['id']}/watch/mcp/{service['id']}/tools"
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: rust_server.get(path, headers=auth(owner), timeout=10), range(2)))
    assert [value.status_code for value in results] == [200, 200], [value.text for value in results]
    assert peer['refreshes'] == 1
    stored = store.read()
    assert stored['tokens']['access_token'] == 'synthetic-mcp-secret'
    assert stored['tokens']['refresh_token'] == 'synthetic-refresh' and stored['tokens']['scope'] == 'read'
    assert stored['expires_at'] > time.time()+3000
    peer['reject_refresh'] = True
    store.write(data)
    response = rust_server.get(path, headers=auth(owner), timeout=10)
    assert response.status_code == 409, response.text
    assert 'synthetic-refresh' not in response.text
    assert store.read() == data
