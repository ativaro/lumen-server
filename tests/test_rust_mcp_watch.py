"""Native MCP over a real local TLS peer; no provider or personal account access."""
from server import mcp_gateway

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
from rust_tool_fixture import drive_tools as drive_tools
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

from test_auth import account
from server import service_access
from server.db import connection
from test_project_collections import create
from test_rust_api import rust_server as rust_server, auth
from test_inbox_tasks import inbox_target as inbox_target

class OAuthFixture:
    """Seed only synthetic encrypted provider responses; production storage is native."""
    def __init__(self, identity, user, revision):
        self.identity, self.user, self.revision = identity, user, revision

    def read(self):
        with connection(self.user['id']) as db:
            row = db.execute('SELECT * FROM service_access WHERE id=%s', (self.identity,)).fetchone()
        assert row['revision'] == self.revision
        return service_access.config(row).get('oauth_data', {})

    def write(self, value):
        with connection(self.user['id']) as db:
            row = db.execute('SELECT * FROM service_access WHERE id=%s FOR UPDATE', (self.identity,)).fetchone()
            assert row['revision'] == self.revision
            cfg = service_access.config(row)
            cfg['oauth_data'] = value
            db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',
                       (service_access.service_cipher().encrypt(json.dumps(cfg).encode()).decode(), self.identity))


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    # All storage and native-runtime fixtures must bind the same disposable database.
    yield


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
    state = {'methods': [], 'mode': request.param, 'reflect': False, 'refreshes': 0, 'reject_refresh': False, 'fail_call': False}
    state['call_ready'], state['call_release'] = threading.Event(), threading.Event()
    state['block_call'] = False

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *_args):
            pass
        def reply(self, status, value, extra=()):
            payload=json.dumps(value).encode()
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(payload)))
            for name,value in extra:
                self.send_header(name,value)
            self.end_headers()
            self.wfile.write(payload)
        def do_GET(self):
            state.setdefault('metadata_requests', []).append(self.path)
            transient = state.get('discovery_failure')
            if not state.get('oauth'):
                self.reply(405,{})
            elif transient == 'unavailable' or (transient in ('resource','both') and self.path == '/.well-known/oauth-protected-resource') or (transient in ('authorization','both') and self.path == '/.well-known/oauth-authorization-server'):
                self.reply(503,{})
            elif self.path.startswith('/.well-known/oauth-protected-resource'):
                self.reply(200,dict(resource=state['origin']+'/mcp',authorization_servers=[state['origin']],scopes_supported=['read']))
            elif self.path in ('/.well-known/oauth-authorization-server','/.well-known/openid-configuration'):
                self.reply(200,dict(issuer='https://wrong.invalid' if state.get('wrong_issuer') else state['origin'],authorization_endpoint=state['origin']+'/authorize',token_endpoint=state['origin']+'/token',registration_endpoint=state['origin']+'/register',response_types_supported=['code'],code_challenge_methods_supported=['S256'],scopes_supported=['read','offline_access'],authorization_response_iss_parameter_supported=True))
            else:
                self.reply(404,{})
        def do_PATCH(self):
            assert self.path == '/api/item/1'
            assert self.headers.get('Authorization') == 'Bearer synthetic-mcp-secret'
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state.setdefault('service_writes',[]).append(body)
            state['call_ready'].set()
            if state.get('block_call'):
                assert state['call_release'].wait(5)
            if state.get('service_drop'):
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            if state.get('service_redirect'):
                self.reply(302,{},[('Location',state['origin']+'/must-not-follow')])
                return
            self.reply(state.get('service_status',200),{'ok':True,'secret':'synthetic-mcp-secret','number':12,'body':body})

        def do_POST(self):
            if state.get('model_proxy'):
                raw = self.rfile.read(int(self.headers.get('Content-Length', '0')))
                state.setdefault('model_requests', []).append(dict(path=self.path, headers=dict(self.headers), body=raw))
                self.reply(state.get('model_status', 200), {'result': 'model-result', 'secret': state.get('model_echo', '')},
                           [('Location', state['origin']+'/must-not-follow')] if state.get('model_status') == 302 else [])
                return
            if self.path=='/register' and state.get('oauth'):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                assert body['redirect_uris']==['http://testserver/api/services/mcp/oauth/callback']
                assert not self.headers.get('Authorization')
                state['registrations']=state.get('registrations',0)+1
                self.reply(201,{**body,'client_id':'synthetic-client','issuer':'https://injected.invalid'})
                return
            if self.path == '/token':
                from urllib.parse import parse_qs
                body = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
                if body['grant_type']==['authorization_code'] and state.get('oauth'):
                    import hashlib
                    import base64
                    assert body['code']==['synthetic-code']
                    assert body['redirect_uri']==['http://testserver/api/services/mcp/oauth/callback']
                    assert base64.urlsafe_b64encode(hashlib.sha256(body['code_verifier'][0].encode()).digest()).decode().rstrip('=')==state['challenge']
                    state['code_exchanges']=state.get('code_exchanges',0)+1
                    self.reply(400 if state.get('reject_code') else 200,{'error':'invalid_grant'} if state.get('reject_code') else dict(access_token='synthetic-mcp-secret',token_type='Bearer',refresh_token='synthetic-refresh',expires_in=3600))
                    return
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
            if state.get('oauth') and self.headers.get('Authorization') != 'Bearer synthetic-mcp-secret':
                self.rfile.read(int(self.headers.get('Content-Length','0')))
                self.reply(401,{},[('WWW-Authenticate','Bearer resource_metadata="'+state['origin']+'/.well-known/oauth-protected-resource"')])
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
                if 'watch' in state:
                    result = {'tools': [
                        {'name': state['watch_tool'], 'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}, 'annotations': {'readOnlyHint': True}},
                        {'name': 'write_state', 'inputSchema': {'type': 'object'}, 'annotations': {'readOnlyHint': False}},
                    ]}
                if state['reflect']:
                    result['tools'][0]['description'] = 'synthetic-mcp-secret'
            elif method == 'tools/call':
                assert value['params']['name'] == state.get('watch_tool', 'read_state')
                assert value['params']['arguments'] == ({} if 'watch' in state else {'limit': 2})
                if 'watch' in state:
                    state['watch_calls'].append(value['params']['name'])
                if state['block_call']:
                    state['call_ready'].set()
                    if not state['call_release'].wait(4):
                        return
                if state['fail_call']:
                    self.send_response(500)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                result = {'content': [{'type': 'text', 'text': 'Read synthetic state'}], 'structuredContent': {'count': 2}}
                if 'watch' in state:
                    result = {'content': [{'type': 'text', 'text': json.dumps(state['watch'])}], 'isError': False}
            else:
                raise AssertionError(method)
            payload = json.dumps({'jsonrpc': '2.0', 'id': value['id'], **({'error': error} if error else {'result': result})}).encode()
            if state.get('sse') and method != 'initialize':
                payload = b'event: message\ndata: '+payload+b'\n\n'
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream' if state.get('sse') and method != 'initialize' else 'application/json')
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
        state['call_release'].set()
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


@pytest.mark.usefixtures('vault_storage', 'drive_tools')
def test_native_watch_proposal_uses_live_vault_grant(peer,rust_server,monkeypatch):
    from server import assistant_tools
    from rust_tool_fixture import running
    from test_projects import save
    owner,user,identity=vault_connection(peer,rust_server,monkeypatch)
    project=create(owner)['id']
    selected=owner.put('/api/services/mcp/'+identity+'/projects',json={'revision':1,'project_ids':[project],'allow_tools':True})
    selected.raise_for_status()
    renewal=rust_server.post('/api/services/mcp/'+identity+'/renew',headers=auth(owner)).json()
    approved=rust_server.post('/api/services/mcp/requests/'+renewal['id']+'/approve',headers=auth(owner),json={'origin':peer['origin'],'url':peer['origin']+'/mcp','token_secret':'synthetic-mcp-secret'})
    approved.raise_for_status()
    root=owner.get('/api/projects/'+project).json()['project']
    root=save(owner,project,root,goal='Notice selected service changes.').json()
    task=running(owner,user);call=uuid4()
    args={'project_id':project,'configuration':{'revision':0,'project_revision':root['revision'],'enabled':True,'prompt':'Notice real changes.','source_ids':[{'kind':'mcp','connection_id':identity,'tool':'read_state','arguments':{'limit':2}}]}}
    value=assistant_tools.execute(task,'lumen_project_watch_propose',args,call,lambda:None)
    assert value.get('active') is False,value
    assert len(value['snapshot']['external'])==1
    path=f'/api/projects/{project}/watch/proposals/{call}'
    reviewed=rust_server.get(path,headers=auth(owner))
    assert reviewed.status_code==200,reviewed.text
    assert reviewed.json()['snapshot']==value['snapshot']
    assert peer['methods'].count('tools/call')==2
    assert rust_server.post('/api/internal/source-proposal').status_code==403
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM routines WHERE project_id=%s',(project,)).fetchone()['n']==0
    rust_server.delete('/api/services/mcp/'+identity+'/grant',headers=auth(owner)).raise_for_status()
    assert rust_server.get(path,headers=auth(owner)).status_code in (403,409)
    assert peer['methods'].count('tools/call')==2


def test_source_proposals_bound_concurrency_and_reject_other_tools(peer,rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from rust_tool_fixture import running,receipt
    from test_projects import save
    owner,user,project,service=configured(peer)
    root=owner.get('/api/projects/'+project['id']).json()['project']
    root=save(owner,project['id'],root,goal='Read actual selected state.').json()
    args={'project_id':project['id'],'configuration':{'revision':0,'project_revision':root['revision'],'enabled':True,'prompt':'Notice change','source_ids':[{'kind':'mcp','connection_id':service['id'],'tool':'read_state','arguments':{'limit':2}}]}}
    def ticket(name='lumen_project_watch_propose',arguments=args):
        task=running(owner,user);identity=receipt(task,name,arguments)
        value={'purpose':'source-proposal','task':str(task['id']),'call':str(identity),'generation':1}
        return {'Authorization':'Bearer '+service_access.service_cipher().encrypt(json.dumps(value).encode()).decode()}
    path='/api/internal/source-proposal'
    blocked=ticket('lumen_project_create',{'title':'Must not run'})
    assert rust_server.post(path,headers=blocked).status_code==403
    peer['block_call']=True
    headers=[ticket() for _ in range(3)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending=[executor.submit(rust_server.post,path,headers=header,timeout=10) for header in headers[:2]]
        try:
            deadline=time.monotonic()+3
            while peer['methods'].count('tools/call')<2:
                assert time.monotonic()<deadline
                time.sleep(.01)
            response=rust_server.post(path,headers=headers[2])
            assert response.status_code==429,response.text
        finally:
            peer['call_release'].set()
        assert [p.result(timeout=5).status_code for p in pending]==[200,200]
    assert peer['methods'].count('tools/call')==2


def test_native_oauth_refresh_is_single_atomic_and_preserves_prior_scope(peer, rust_server):
    owner, user, project, service = configured(peer)
    updated = owner.post('/api/services/mcp', json=dict(id=service['id'], revision=service['revision'], title='Synthetic OAuth', oauth=True, headers={}, allow_tools=True))
    assert updated.status_code == 200, updated.text
    service = updated.json()
    store = OAuthFixture(service['id'], user, service['revision'])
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


def vault_connection(peer, rust_server, monkeypatch):
    from test_rust_vault_use import setup, tool
    owner, user, body, entry = setup(monkeypatch)
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS', peer['origin'])
    entry = {**entry, 'origin': peer['origin']}
    owner.put('/api/vault/assistant/catalogue', json={**body, 'entries': [entry]}).raise_for_status()
    proposed = tool(owner, user, 'lumen_vault_mcp_propose', dict(entry_id=entry['id'], title='Task proxy', path='/mcp',
                                                                reason='Synthetic task proxy'))
    service_access.service_cipher()
    approval = rust_server.post('/api/services/mcp/requests/'+str(proposed['id'])+'/approve', headers=auth(owner), json=dict(origin=peer['origin'], url=peer['origin']+'/mcp', token_secret='synthetic-mcp-secret'))
    assert approval.status_code == 200, approval.text
    identity = approval.json()['result']['connection_id']
    return owner, user, identity


@pytest.mark.usefixtures('vault_storage', 'drive_tools')
def test_vault_task_proxy_preserves_receipts_and_refuses_uncertain_replay(peer, rust_server, monkeypatch):
    from server.engine import cipher
    from test_native_tools import running
    owner, user, identity = vault_connection(peer, rust_server, monkeypatch)
    task = running(owner, user)
    token = mcp_gateway.ticket(task, {'id': identity, 'revision': 1})
    headers = {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'}
    path = '/api/internal/vault-mcp/'+identity
    assert rust_server.head(path, headers=headers).status_code == 204
    payload = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(name='read_state', arguments={'limit': 2}))
    from concurrent.futures import ThreadPoolExecutor
    peer['block_call'] = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        original = pool.submit(rust_server.post, path, headers=headers, json=payload)
        try:
            assert peer['call_ready'].wait(2)
            assert rust_server.post(path, headers=headers, json=payload).status_code == 409
            time.sleep(.05)
            with connection(user['id']) as db:
                assert db.execute('SELECT state FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()['state'] == 'started'
        finally:
            peer['call_release'].set()
        result = original.result(timeout=2)
    peer['block_call'] = False
    assert result.status_code == 200, result.text
    assert result.json()['result']['structuredContent'] == {'count': 2}
    with connection(user['id']) as db:
        receipt = db.execute('SELECT state,result,source_revisions FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()
    assert receipt['state'] == 'completed' and receipt['result']['uncertain'] is False
    decoded = json.loads(cipher().decrypt(receipt['result']['content_cipher'].encode()))
    assert decoded['structuredContent'] == {'count': 2}
    assert 'synthetic-mcp-secret' not in json.dumps(receipt)
    assert rust_server.post(path, headers=headers, json=payload).status_code == 409
    assert peer['methods'].count('tools/call') == 1
    peer['fail_call'] = True
    uncertain = {**payload, 'id': 2, 'params': {'name': 'read_state', 'arguments': {'limit': 2}}}
    # A completed read with another RPC id may run again; its failed response must block all later retries.
    assert rust_server.post(path, headers=headers, json=uncertain).status_code == 500
    deadline = time.monotonic()+2
    while True:
        with connection(user['id']) as db:
            pending = db.execute("SELECT 1 FROM assistant_tool_calls WHERE task_id=%s AND result->>'uncertain'='true'", (task['id'],)).fetchone()
        if pending:
            break
        assert time.monotonic() < deadline
        time.sleep(.02)
    assert rust_server.post(path, headers=headers, json={**uncertain, 'id': 3}).status_code == 409
    assert peer['methods'].count('tools/call') == 2


@pytest.mark.usefixtures('vault_storage', 'drive_tools')
def test_vault_task_lifetime_and_routine_are_current(peer, rust_server, monkeypatch):
    from test_native_tools import running
    owner, user, identity = vault_connection(peer, rust_server, monkeypatch)
    path = '/api/internal/vault-mcp/'+identity
    task = running(owner, user)
    token = mcp_gateway.ticket(task, {'id': identity, 'revision': 1})
    assert rust_server.head(path, headers={'Authorization': 'Bearer '+token}).status_code == 204
    with connection(user['id']) as db:
        db.execute('UPDATE tasks SET generation=generation+1 WHERE id=%s', (task['id'],))
    assert rust_server.head(path, headers={'Authorization': 'Bearer '+token}).status_code == 409

    routine = owner.post('/api/routines', json=dict(name='Native MCP routine', kind='assistant')).json()
    delegated = owner.put('/api/services/mcp/'+identity+'/routines', json=dict(revision=1, ids=[routine['id']], allow_tools=True))
    assert delegated.status_code == 200, delegated.text
    proposal = rust_server.post('/api/services/mcp/'+identity+'/renew', headers=auth(owner)).json()
    result = rust_server.post('/api/services/mcp/requests/'+proposal['id']+'/approve', headers=auth(owner), json=dict(origin=peer['origin'], url=peer['origin']+'/mcp', token_secret='synthetic-mcp-secret'))
    assert result.status_code == 200, result.text
    task = running(owner, user)
    with connection(user['id']) as db:
        task = db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true WHERE id=%s RETURNING *', (routine['id'], routine['revision'], task['id'])).fetchone()
    token = mcp_gateway.ticket(task, {'id': identity, 'revision': 3})
    assert rust_server.head(path, headers={'Authorization': 'Bearer '+token}).status_code == 204
    with connection(user['id']) as db:
        db.execute('UPDATE routines SET revision=revision+1 WHERE id=%s', (routine['id'],))
    assert rust_server.head(path, headers={'Authorization': 'Bearer '+token}).status_code in (403, 409)
    ordinary = running(owner, user)
    token = mcp_gateway.ticket(ordinary, {'id': identity, 'revision': 3})
    owner.post('/api/auth/logout').raise_for_status()
    assert rust_server.head(path, headers={'Authorization': 'Bearer '+token}).status_code == 409


def test_stored_task_proxy_reuses_native_transport_and_oauth(peer, rust_server):
    from test_native_tools import running
    owner, user, _, service = configured(peer)
    task = running(owner, user)
    def headers(revision):
        token = service_access.service_cipher().encrypt(json.dumps(dict(purpose='remote-mcp', user_id=str(user['id']), task_id=str(task['id']), generation=task['generation'], connection_id=service['id'], revision=revision)).encode()).decode()
        return {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'}
    payload = dict(jsonrpc='2.0', id=1, method='tools/call', params=dict(name='read_state', arguments={'limit': 2}))
    path = '/api/internal/remote-mcp/'+service['id']
    result = rust_server.post(path, headers=headers(service['revision']), json=payload)
    assert result.status_code == 200, result.text
    assert result.json()['result']['structuredContent'] == {'count': 2}
    assert rust_server.post('/api/internal/vault-mcp/'+service['id'], headers=headers(service['revision']), json=payload).status_code == 403
    changed = owner.post('/api/services/mcp', json=dict(id=service['id'], revision=service['revision'], title='Stored OAuth task', oauth=True, headers={}, allow_tools=True))
    assert changed.status_code == 200, changed.text
    service = changed.json()
    store = OAuthFixture(service['id'], user, service['revision'])
    store.write(dict(tokens={'access_token': 'expired', 'token_type': 'Bearer', 'refresh_token': 'synthetic-refresh', 'scope': 'read'}, expires_at=time.time()-1,
                     client={'client_id': 'synthetic-client', 'token_endpoint_auth_method': 'none'}, metadata={'token_endpoint': peer['origin']+'/token'}))
    result = rust_server.post(path, headers=headers(service['revision']), json={**payload, 'id': 2})
    assert result.status_code == 200, result.text
    assert peer['refreshes'] == 1
    assert store.read()['tokens']['refresh_token'] == 'synthetic-refresh'


@pytest.mark.parametrize('selection', ['text', 'note', 'note_event', 'tasks', 'changes', 'file', 'folder', 'inbox_tasks', 'conversation', 'project', 'service_event'])
def test_native_code_child_keeps_saved_source_and_cursor(inbox_target, peer, rust_server, selection):  # inbox-calendar: storage roots before the native owner starts
    from test_code_block_v3 import node, plan
    from test_code_runtime_v3 import entry, start, advance
    from test_code_content_api import project_tasks
    owner, user, _, service = configured(peer)
    note = None
    task_source = None
    file_source = None
    inbox_source = None
    conversation = None
    service_input = None
    if selection == 'text':
        source = dict(kind='text', text='Synthetic input')
    elif selection in ('note', 'note_event'):
        note = owner.post('/api/documents', json=dict(operation_id=str(uuid4()), title='Übung 🦀', body='Selected input', ai_allowed=True)).json()
        source = dict(kind='text', blocks=[dict(kind='sources', scope='selected', refs=[dict(kind='note', id=note['id'])])])
        if selection == 'note_event':
            source = dict(kind='file',ref=dict(kind='note',id=note['id'],revision=note['revision']),trigger=dict(kind='note',event='changed'))
    elif selection == 'folder':
        from test_code_folder_triggers import folder, upload, source as folder_source
        target=folder(owner,'Selected folder')
        file_source=upload(owner,target,'Selected.txt',b'Immutable selected content')
        source=folder_source(target,file_source)
    elif selection == 'file':
        file_source = owner.post('/api/files', files={'file': ('Source.txt', b'Approved content', 'text/plain')}).json()
        source = dict(kind='text', blocks=[dict(kind='sources', scope='selected', refs=[dict(kind='file', id=file_source['id'])])])
    elif selection == 'inbox_tasks':
        reply = owner.post('/api/inbox/tasks', json=dict(operation_id=str(uuid4()), title='Synthetic reminder', due='2026-11-15'))
        reply.raise_for_status()
        inbox_source = reply.json()
        source = dict(kind='text', blocks=[dict(kind='inbox_tasks',scope='selected',ids=[inbox_source['id']])])
    elif selection == 'conversation':
        from test_native_tools import running
        conversation = running(owner, user)
        with connection(user['id']) as db:
            db.execute("UPDATE tasks SET state='completed',result='Reviewed input',conversation_id=id WHERE id=%s", (conversation['id'],))
        source = dict(kind='text', blocks=[dict(kind='conversations', scope='all', ids=[str(conversation['id'])])])
    elif selection == 'service_event':
        incoming = owner.post('/api/services',json=dict(id=str(uuid4()),title='Incoming event',origin=peer['origin'],token_secret='synthetic-event-secret',always_on=True,operations=[dict(id='state',title='Read state',path='/state')]))
        incoming.raise_for_status()
        incoming=incoming.json()
        setup = owner.post('/api/code-library/service-inputs/'+incoming['id'],json={'revision':incoming['revision']})
        setup.raise_for_status()
        event = owner.post(setup.json()['path'],headers={'Authorization':'Bearer '+setup.json()['token']},json={'id':'synthetic-event','event':'ready','text':'Selected input'})
        event.raise_for_status()
        source = dict(kind='text',trigger=dict(kind='service',service_id=incoming['id'],revision=incoming['revision'],sample_id=event.json()['id'],event='ready'))
        service_input = incoming['id']
    else:
        project, tasks = project_tasks(owner)
        task_source = tasks[0]
        source = dict(kind='project',project_id=project,revision=owner.get('/api/project-collections/'+project).json()['project']['revision']) if selection=='project' else dict(kind='text', blocks=[dict(kind=selection, project_id=project, scope='selected' if selection=='tasks' else 'new', ids=[task_source['id']] if selection=='tasks' else [])])
    item = entry(owner, plan(source, node('agent', 'Use the selected service.')))
    url, run, _ = start(owner, item, False)
    run = advance(owner, url, run)
    run = advance(owner, url, run)
    identity = run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (identity,)).fetchone()
        # Match the existing caller's authority before the native relay checks it again.
        from server.remote_mcp import authority
        authority(db, task)
    token = service_access.service_cipher().encrypt(json.dumps(dict(purpose='remote-mcp', user_id=str(user['id']), task_id=identity, generation=1, connection_id=service['id'], revision=service['revision'])).encode()).decode()
    headers = {'Authorization': 'Bearer '+token}
    path = '/api/internal/remote-mcp/'+service['id']
    result = rust_server.head(path, headers=headers)
    assert result.status_code == 204, result.text
    with connection(user['id']) as db:
        if note:
            db.execute('UPDATE documents SET ai_allowed=false,revision=revision+1 WHERE id=%s', (note['id'],))
        elif file_source:
            db.execute('UPDATE files SET trashed=true WHERE id=%s', (file_source['id'],))
        elif inbox_source:
            db.execute('UPDATE inbox_tasks SET done=true,revision=revision+1 WHERE id=%s', (inbox_source['id'],))
        elif conversation:
            db.execute('UPDATE tasks SET dismissed=true WHERE id=%s', (conversation['id'],))
        elif service_input:
            db.execute('UPDATE code_service_inputs SET revision=revision+1 WHERE service_id=%s', (service_input,))
        elif task_source:
            db.execute('UPDATE project_items SET done=true,revision=revision+1,updated=clock_timestamp() WHERE id=%s', (task_source['id'],))
        else:
            db.execute("UPDATE code_block_runs SET state='paused' WHERE id=%s", (run['id'],))
    assert rust_server.head(path, headers=headers).status_code in (403, 409)


def test_code_policy_never_acquires_external_mcp(peer, rust_server):
    from test_code_block_v3 import node, plan
    from test_code_runtime_v3 import start, advance
    owner, user, _, service = configured(peer)
    result = owner.post('/api/code-library', json=dict(kind='automation', title='Read-only local sources', definition=dict(assistant_policy='read', flow=json.dumps(plan(dict(kind='text',text='Synthetic input'),node('agent','Read selected data.'))))))
    result.raise_for_status()
    url, run, _ = start(owner, result.json(), False)
    run = advance(owner, url, run)
    run = advance(owner, url, run)
    identity = run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s", (identity,))
    token = service_access.service_cipher().encrypt(json.dumps(dict(purpose='remote-mcp',user_id=str(user['id']),task_id=identity,generation=1,connection_id=service['id'],revision=service['revision'])).encode()).decode()
    assert rust_server.head('/api/internal/remote-mcp/'+service['id'],headers={'Authorization':'Bearer '+token}).status_code == 403
    assert not peer['methods']
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='completed',result='Local-only result' WHERE id=%s", (identity,))
    original=owner.get('/api/tasks/'+identity).json()
    rerun=owner.post('/api/tasks/'+identity+'/rerun',json=dict(revision=original['revision'],request_id=str(uuid4())))
    rerun.raise_for_status()
    repeated=rerun.json()['id']
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s", (repeated,))
    token=service_access.service_cipher().encrypt(json.dumps(dict(purpose='remote-mcp',user_id=str(user['id']),task_id=repeated,generation=1,connection_id=service['id'],revision=service['revision'])).encode()).decode()
    assert rust_server.head('/api/internal/remote-mcp/'+service['id'],headers={'Authorization':'Bearer '+token}).status_code==403


@pytest.mark.parametrize('change', ['revoke', 'restore', 'rerun'])
def test_native_code_device_binding_survives_only_the_original_grant(peer, rust_server, change):
    from test_desktop_code_delegation import environment
    from test_code_block_v3 import node, plan
    from test_code_runtime_v3 import entry, start, advance
    owner, user, device, native, code, actor = environment(('code','tasks','services','notes'))
    result = owner.post('/api/services/mcp', json=dict(id=str(uuid4()),revision=0,title='MCP grant',url=peer['origin']+'/mcp',headers={'Authorization':'Bearer synthetic-mcp-secret'},allow_tools=True))
    result.raise_for_status()
    service = result.json()
    item = entry(code, plan(dict(kind='text',text='Selected input'),node('agent','Use selected service.')))
    url, run, _ = start(code, item, False)
    run = advance(code,url,run)
    run = advance(code,url,run)
    identity = run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:
        db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s",(identity,))
    def header(identity):
        token = service_access.service_cipher().encrypt(json.dumps(dict(purpose='remote-mcp',user_id=str(user['id']),task_id=str(identity),generation=1,connection_id=service['id'],revision=service['revision'])).encode()).decode()
        return {'Authorization':'Bearer '+token}
    path='/api/internal/remote-mcp/'+service['id']
    assert rust_server.head(path,headers=header(identity)).status_code==204
    if change=='rerun':
        with connection(user['id']) as db:
            db.execute("UPDATE tasks SET state='completed',result='Done' WHERE id=%s",(identity,))
        original=owner.get('/api/tasks/'+identity).json()
        result=owner.post('/api/tasks/'+identity+'/rerun',json={'revision':original['revision'],'request_id':str(uuid4())})
        result.raise_for_status()
        identity=result.json()['id']
        with connection(user['id']) as db:
            db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s",(identity,))
        # A browser rerun has no authority to borrow the original device's saved grant.
        assert rust_server.head(path,headers=header(identity)).status_code==409
        return
    path_permissions='/api/devices/'+device['id']+'/data-access'
    current=owner.get(path_permissions).json()
    revoked=owner.put(path_permissions,json={'areas':['notes'],'revision':current['revision']})
    revoked.raise_for_status()
    if change=='restore':
        owner.put(path_permissions,json={'areas':['code','tasks','services','notes'],'revision':revoked.json()['revision']}).raise_for_status()
    assert rust_server.head(path,headers=header(identity)).status_code in (403,409)



def test_worker_gateway_sends_only_ticket_to_native_transport(peer, rust_server, monkeypatch, drive_tools):
    import httpx
    from test_native_tools import running
    from server import native_tools, remote_mcp
    from uuid import UUID
    owner, user, _, service = configured(peer)
    task = running(owner, user)
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL', str(rust_server.base_url).rstrip('/'))
    with native_tools.binding(task, lambda: None) as native:
        remote=native['remote_mcp'][remote_mcp.alias(UUID(service['id']))]
        assert peer['origin'] not in json.dumps(native['remote_mcp'])
        assert 'synthetic-mcp-secret' not in json.dumps(native['remote_mcp'])
        if peer['mode'] == 'handshake':
            import asyncio
            import httpx2
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
            async def exercise():
                async with httpx2.AsyncClient(headers=remote['headers'], trust_env=False, timeout=20) as client:
                    async with streamable_http_client(remote['url'], http_client=client) as streams:
                        async with ClientSession(streams[0], streams[1]) as session:
                            await session.initialize()
                            assert (await session.list_tools()).tools[0].name == 'read_state'
                            reply = await session.call_tool('read_state', {'limit': 2})
                            assert reply.structured_content == {'count': 2}
            asyncio.run(exercise())
            assert 'DELETE' in peer['methods']
        before = peer['methods'].count('tools/call')
        result=httpx.post(remote['url'],headers={**remote['headers'],'Content-Type':'application/json','Accept':'application/json'},json=dict(jsonrpc='2.0',id=50,method='tools/call',params=dict(name='read_state',arguments={'limit':2})),timeout=10,trust_env=False)
        assert result.status_code==200,result.text
        assert result.json()['result']['structuredContent']=={'count':2}
        assert peer['methods'].count('tools/call')==before+1
        owner.delete('/api/services/'+service['id']).raise_for_status()
        result=httpx.post(remote['url'],headers={**remote['headers'],'Content-Type':'application/json','Accept':'application/json'},json=dict(jsonrpc='2.0',id=51,method='tools/call',params=dict(name='read_state',arguments={'limit':2})),timeout=10,trust_env=False)
        assert result.status_code in (403,404,409)
        assert peer['methods'].count('tools/call')==before+1


def test_finished_stored_tasks_release_session_capacity(peer, rust_server):
    from test_native_tools import running
    peer['mode']='handshake'
    owner,user,_,service=configured(peer)
    path='/api/internal/remote-mcp/'+service['id']
    old_aliases=[]
    for index in range(18):
        task=running(owner,user)
        headers={'Authorization':'Bearer '+mcp_gateway.ticket(task,service,'remote-mcp'),'Content-Type':'application/json'}
        response=rust_server.post(path,headers=headers,json=dict(jsonrpc='2.0',id=index,method='initialize',params=dict(protocolVersion='2025-11-25',capabilities={},clientInfo=dict(name='Fixture',version='1'))))
        assert response.status_code==200,response.text
        alias=response.headers['Mcp-Session-Id']
        assert alias not in old_aliases and alias!='private-session-handle'
        if old_aliases:
            stale=rust_server.post(path,headers={**headers,'Mcp-Session-Id':old_aliases[-1]},json=dict(jsonrpc='2.0',id=100,method='tools/list'))
            assert stale.status_code==409
        old_aliases.append(alias)
        with connection(user['id']) as db:
            db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    assert len(old_aliases)==18


def test_desktop_project_app_reads_only_with_live_services_grant(peer,rust_server):
    import hashlib
    import secrets
    from fastapi.testclient import TestClient
    from gateway_app import app
    owner,user,project,service=configured(peer)
    device=owner.post('/api/devices',json=dict(name='MCP project picker',capabilities=['projects','services'])).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    verifier=secrets.token_urlsafe(32)
    ticket=native.post('/bridge/apps/session-ticket',json=dict(app='projects',challenge=hashlib.sha256(verifier.encode()).hexdigest())).json()
    web=TestClient(app,headers={'Origin':'http://testserver'})
    login=web.post('/api/auth/desktop/exchange',json=dict(app='projects',ticket=ticket['ticket'],verifier=verifier,user_id=str(user['id']),device_id=device['id']))
    login.raise_for_status()
    web.headers['X-Lumen-CSRF']=login.json()['csrf']
    path=f"/api/projects/{project['id']}/watch/mcp/{service['id']}/tools"
    result=rust_server.get(path,headers=auth(web))
    assert result.status_code==200,result.text
    assert result.json()[0]['name']=='read_state'
    current=owner.get('/api/devices/'+device['id']+'/data-access').json()
    owner.put('/api/devices/'+device['id']+'/data-access',json=dict(areas=['projects'],revision=current['revision'])).raise_for_status()
    before=len(peer['methods'])
    assert rust_server.get(path,headers=auth(web)).status_code==403
    assert len(peer['methods'])==before
