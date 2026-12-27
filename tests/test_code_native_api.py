"""Actual PostgreSQL contracts and isolated OpenCode, without a model-provider key."""
import hashlib
import os
from uuid import uuid4
import pytest
from database import connection
from test_auth import account
from fastapi.testclient import TestClient
from gateway_app import app

IMAGE = os.environ.get('LUMEN_CODE_RUNTIME_IMAGE')
pytestmark = pytest.mark.skipif(not IMAGE, reason='requires the built project runtime image')


@pytest.fixture(scope='module', autouse=True)
def project_runtime():
    """The real runtime container with the capability the API derives from its server key."""
    import hashlib, hmac
    from code_runtime_native import container
    token = hmac.new(os.environ['LUMEN_SECRET_KEY'].encode(), b'lumen-code-runtime/v1', hashlib.sha256).hexdigest()
    previous = {name: os.environ.get(name) for name in ('LUMEN_CODE_RUNTIME_TOKEN', 'LUMEN_CODE_RUNTIME_URL')}
    with container(IMAGE, token) as runtime:
        os.environ.update(LUMEN_CODE_RUNTIME_TOKEN=token, LUMEN_CODE_RUNTIME_URL=str(runtime.base_url).rstrip('/'))
        try:
            yield runtime
        finally:
            for name, value in previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


@pytest.fixture(autouse=True)
def explicit_test_models(monkeypatch):
    """Every account of these tests has a saved model connection, as the native owner reads it."""
    import json
    import test_auth
    import service_keys as engine
    created = test_auth.account

    def account(*args, **kwargs):
        client, user = created(*args, **kwargs)
        config = {'provider': 'synthetic', 'model': 'synthetic/test', 'api_key': 'synthetic-only-key'}
        with connection() as db:
            db.execute("INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s) ON CONFLICT(user_id) DO NOTHING",
                       (user['id'], engine.cipher().encrypt(json.dumps(config).encode()).decode()))
        return client, user
    monkeypatch.setitem(globals(), 'account', account)


@pytest.fixture(autouse=True)
def stop_disposable_project_processes(isolated_database):
    yield
    from code_runtime_client import client
    with connection() as db:
        projects=db.execute('SELECT owner_id,entry_id FROM code_native_projects').fetchall()
    if projects:
        with client() as http:
            response=http.post('/reconcile',json={'stop':[[str(row['owner_id']),str(row['entry_id'])] for row in projects]})
            assert response.status_code==200,response.text


def test_complete_project_edit_session_and_explicit_apply(isolated_database):
    client, user = account()
    foreign, _ = account()
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Synthetic native app'}).json()
    base = '/api/code-library/' + entry['id'] + '/runtime'
    assert foreign.post(base+'/cancel-git',json={}).status_code in (403,404)
    assert client.post(base+'/cancel-git',json={}).status_code==200
    response = client.post(base + '/create', json={'entry_revision': entry['revision']})
    assert response.status_code == 200, response.text
    original = response.json()['head']
    assert foreign.get(base + '/status').status_code in (403, 404)
    data = bytes(range(256)) * 40000
    response = client.put(base + '/file?path=assets/full.bin', content=data,
                          headers={'Content-Type': 'application/octet-stream'})
    assert response.status_code == 200, response.text
    assert response.json()['sha256'] == hashlib.sha256(data).hexdigest()
    assert client.get(base + '/file?path=assets/full.bin').content == data
    assert client.put(base + '/file?path=.env.example', content=b'EXAMPLE=1').status_code == 200
    assert client.put(base + '/file?path=.env.example', content=b'conflict').status_code == 409
    assert client.get(base + '/status').json()['head'] == original
    diff = client.get(base + '/diff').json()
    assert diff['head'] == original and '.env.example' in diff['output']
    patch=client.get(base+'/patch',params={'tree':diff['tree'],'head':diff['head']})
    assert patch.status_code==200 and patch.text==diff['output']
    applied = client.post(base + '/apply', json={'head': original, 'tree': diff['tree']})
    assert applied.status_code == 200, applied.text
    assert applied.json()['head'] != original
    assert client.post(base + '/apply', json={'head': original, 'tree': diff['tree']}).status_code == 409
    source = client.get(base + '/file?path=.env.example')
    note = {'operation_id': str(uuid4()), 'kind': 'note', 'path': '.env.example',
            'sha256': source.headers['etag'], 'title': 'Reviewed real project result', 'body': source.text}
    response = client.post(base + '/result', json=note)
    assert response.status_code == 200, response.text
    saved = response.json()['item']
    assert saved['body'] == 'EXAMPLE=1' and saved['ai_allowed'] is False
    assert client.post(base + '/result', json=note).json()['item']['id'] == saved['id']
    project = client.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Code result project'}).json()
    assert project['id'] in [item['id'] for item in client.get(base + '/targets').json()['items']]
    response = client.post(base + '/result', json={**note, 'operation_id': str(uuid4()), 'kind': 'task', 'project_id': project['id']})
    assert response.status_code == 200, response.text
    assert response.json()['item']['notes'] == 'EXAMPLE=1'
    assert client.post(base + '/result', json={**note, 'sha256': '0'*64}).status_code == 409
    response = client.post(base + '/open', json={'mode': 'build'})
    assert response.status_code == 200, response.text
    session = client.post(base + '/engine/session', json={'title': 'Native persistent conversation'})
    assert session.status_code == 200, session.text
    identity = session.json()['id']
    response = client.post(base + '/turns', json={'entry_revision': entry['revision'], 'prompt': 'Explain this project.',
        'session_id': identity, 'idempotency_key': str(uuid4()), 'mode': 'plan'})
    assert response.status_code == 200, response.text
    task = response.json()
    assert task['state'] == 'queued'
    assert client.get('/api/tasks/' + task['id']).status_code == 200
    with connection(user['id']) as db:
        assert db.execute('SELECT lumen_lock_code_native_turn(%s) valid', (task['id'],)).fetchone()['valid']
        assert db.execute('SELECT session_id FROM code_native_turns WHERE task_id=%s', (task['id'],)).fetchone()['session_id'] == identity
    assert client.post(base + '/engine/session/' + identity + '/message', json={'parts': []}).status_code == 403
    assert client.get(base + '/engine/config').status_code == 404


def device(client):
    response = client.post('/api/devices', json={'name': 'Synthetic native Code', 'capabilities': ['tasks', 'artifacts']})
    assert response.status_code == 200, response.text
    value = response.json()
    path = '/api/devices/' + value['id'] + '/data-access'
    response = client.put(path, json={'areas': ['code', 'tasks', 'artifacts'], 'revision': client.get(path).json()['revision']})
    assert response.status_code == 200, response.text
    return value, TestClient(app, headers={'Authorization': 'Bearer ' + value['token']})


def test_native_complete_folder_preview_assets_and_revocation(isolated_database):
    import io, tarfile, time
    client, _ = account()
    paired, native = device(client)
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Synthetic complete folder'}).json()
    base = '/bridge/code-library/' + entry['id']
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as archive:
        for name, data in [('index.html', b'<script type="module" src="/src/main.js"></script>'),
                           ('src/main.js', b'document.body.textContent="Whole app"'), ('.git/config', b'[core]\nrepositoryformatversion = 0\n')]:
            item = tarfile.TarInfo(name); item.size = len(data); item.mode = 0o755
            archive.addfile(item, io.BytesIO(data))
        item = tarfile.TarInfo('empty'); item.type = tarfile.DIRTYPE
        archive.addfile(item)
    response = native.post(base + '/runtime/import?revision=1', content=stream.getvalue(), headers={'Content-Type': 'application/x-tar'})
    assert response.status_code == 200, response.text
    exported = native.get(base + '/runtime/export')
    assert exported.status_code == 200, exported.text
    with tarfile.open(fileobj=io.BytesIO(exported.content)) as archive:
        assert archive.extractfile('.git/config').read().startswith(b'[core]')
        assert archive.extractfile('src/main.js').read() == b'document.body.textContent="Whole app"'
    assert native.post(base + '/runtime/open', json={'mode': 'build'}).status_code == 200
    # Without an SSH target the command runs on Lumen's computer, in the imported folder.
    started = native.post(base + '/runtime/jobs', json={'command': 'cat src/main.js'})
    assert started.status_code == 200, started.text
    deadline = time.monotonic() + 30
    while (job := native.get(base + '/runtime/jobs/' + started.json()['id']).json())['exit_code'] is None or job['more']:
        assert time.monotonic() < deadline, job
        time.sleep(0.1)
    assert (job['exit_code'], job['output']) == (0, 'document.body.textContent="Whole app"'), job
    assert native.get(base + '/preview/').status_code == 200
    assert native.get(base + '/preview/src/main.js').content == b'document.body.textContent="Whole app"'
    assert client.get(base + '/preview/').status_code == 401
    path = '/api/devices/' + paired['id'] + '/data-access'
    assert client.put(path, json={'areas': ['tasks', 'artifacts'], 'revision': client.get(path).json()['revision']}).status_code == 200
    assert native.get(base + '/preview/').status_code == 403


@pytest.mark.parametrize("delegate", [False, True])
def test_real_opencode_model_turn_writes_a_file_and_keeps_native_history(isolated_database, monkeypatch, tmp_path, delegate):
    import json, ssl, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import service_keys as engine
    import native_worker
    client, user = account()
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Synthetic model project'}).json()
    base = '/api/code-library/' + entry['id'] + '/runtime'
    assert client.post(base + '/create', json={'entry_revision': 1}).status_code == 200
    assert client.post(base + '/open', json={'mode': 'build'}).status_code == 200
    session = client.post(base + '/engine/session', json={'title': 'Real native tool loop'}).json()['id']
    note=client.post('/api/documents',json={'title':'Explicit selected material','body':'selected-container-material-canary','ai_allowed':True}).json()
    requests = []
    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.headers.get('Authorization'), body))
            results=[message for message in body['messages'] if message['role']=='tool']
            material=next((tool['function']['name'] for tool in body.get('tools',[]) if tool['function']['name'].endswith('code_material_read')),None)
            done=len(results)>=2
            name=material if not results and material else 'write'
            arguments={'id':note['id'],'kind':'note','revision':1,'offset':0} if name==material else {
                'path':'/code-projects/'+str(user['id'])+'/'+entry['id']+'/working/index.html',
                'content':'<h1>Actual native tool output</h1>'}
            final = "The full app file has been written."
            if delegate and len(results)==2 and len(requests)==3:
                name=next(tool["function"]["name"] for tool in body["tools"] if tool["function"]["name"].endswith("lumen_subtask"))
                arguments={"titel":"Check","auftrag":"Check the fixture.","quellen":[]}
                done=False
            if delegate and len(results)>=3 and "fixture-part-result" not in json.dumps(body["messages"]):
                final="Pending private wait."
            delta={'content':final} if done else {'tool_calls':[{
                'index':0,'id':'call_native_'+str(len(results)),'type':'function','function':{'name':name,'arguments':json.dumps(arguments)}}]}
            data = {'id': 'chatcmpl-native', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}
            finish = {**data, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop' if done else 'tool_calls'}],
                      'usage': {'prompt_tokens': 10, 'completion_tokens': 10, 'total_tokens': 20}}
            raw = ('data: ' + json.dumps(data) + '\n\ndata: ' + json.dumps(finish) + '\n\ndata: [DONE]\n\n').encode()
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
    # A test CA and a server certificate it issued, as a real provider presents them.
    import functools, ipaddress
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
    authority, leaf = rsa.generate_private_key(public_exponent=65537, key_size=2048), rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Synthetic provider')]), datetime.now(timezone.utc)
    issued = lambda key, *extensions: functools.reduce(lambda b, e: b.add_extension(*e), extensions,  # noqa: E731
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))).sign(authority, hashes.SHA256())
    ca = issued(authority, (x509.BasicConstraints(ca=True, path_length=None), True),
                (x509.KeyUsage(False, False, False, False, False, True, True, False, False), True))
    server = issued(leaf, (x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), False),
                    (x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False))
    cert, chain, key = tmp_path / 'ca.pem', tmp_path / 'provider.pem', tmp_path / 'provider.key'
    cert.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    chain.write_bytes(server.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(leaf.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.load_cert_chain(chain, key)
    provider.socket = tls.wrap_socket(provider.socket, server_side=True)
    thread = threading.Thread(target=provider.serve_forever, daemon=True); thread.start()
    monkeypatch.setenv('SSL_CERT_FILE', str(cert))
    monkeypatch.setenv('LUMEN_PROVIDER_ORIGINS', 'https://127.0.0.1:' + str(provider.server_port))
    configuration = {'model': 'fixture/test', 'api_key': 'synthetic-provider-key-stays-in-api',
                     'base_url': 'https://127.0.0.1:' + str(provider.server_port) + '/v1'}
    with connection() as db:
        db.execute('INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s) ON CONFLICT(user_id) DO UPDATE SET config_cipher=EXCLUDED.config_cipher',
                   (user['id'], engine.cipher().encrypt(json.dumps(configuration).encode()).decode()))
    task = client.post(base + '/turns', json={'entry_revision': 1, 'prompt': 'Write the application file.',
        'session_id': session, 'idempotency_key': str(uuid4()), 'mode': 'build',
        'attachments':[{'kind':'note','id':note['id'],'revision':1,'mode':'reference'}]}).json()
    try:
        assert 'id' in task, task
        native_worker.execute(task['id'])
        status = client.get('/api/tasks/' + str(task['id'])).json()
        if delegate:
            from test_rust_subtask import only_part, settle
            assert status['state'] == 'waiting_approval', (status['state'],status.get('error'),len(requests))
            assert 'code_wait' not in (status.get('engine_trace') or {})
            part = only_part(task['id'])
            monkeypatch.setattr(native_worker,'run',lambda task, context, check: 'fixture-part-result')
            native_worker.execute(part)
            assert settle(part)['state']=='completed'
            assert native_worker.step('subtasks')['continued']==1
            native_worker.execute(task['id'],generation=2)
            status=client.get('/api/tasks/' + str(task['id'])).json()
            assert status['state']=='completed', (status['state'],status.get('error'),len(requests))
            assert 'fixture-part-result' in json.dumps(requests[-1][1]['messages'])
            assert status['result']=='The full app file has been written.'
            assert only_part(task['id']) == part
        assert status['state'] == 'completed', (
            status['state'], status.get('error'), len(requests),
            [[msg.get('content') for msg in body['messages'] if msg['role'] == 'tool'] for _, body in requests],
        )
        assert client.get(base + '/file?path=index.html').content == b'<h1>Actual native tool output</h1>'
        history = client.get(base + '/engine/session/' + session + '/message').json()
        if delegate:
            assert 'fixture-part-result' not in json.dumps(history) and 'Pending private wait.' not in json.dumps(history)
            assert sum(part['type']=='tool' and part['tool']=='write' for message in history for part in message['parts'])==1
        assert any(part['type'] == 'tool' and part['tool'] == 'write' for message in history for part in message['parts'])
        assert any(part['type']=='tool' and part['tool'].endswith('code_material_read') and part['state']['status']=='completed' for message in history for part in message['parts'])
        assert 'selected-container-material-canary' in json.dumps(history)
        user_parts=[part for message in history if message['info']['role']=='user' for part in message['parts'] if part['type']=='text']
        assert [part['text'] for part in user_parts if not part.get('synthetic')] == ['Write the application file.']
        assert any(part.get('synthetic') and note['id'] in part['text'] for part in user_parts)
        assert note['id'] in json.dumps(requests[0][1]['messages'])
        question, = [message for message in history if message['info']['role'] == 'user']
        single = client.get(base + '/engine/session/' + session + '/message/' + question['info']['id'])
        assert single.status_code == 200 and single.json() == question
        assert 'synthetic-provider-key-stays-in-api' not in json.dumps(history)
        assert len(requests) >= 3
        assert all(header == 'Bearer synthetic-provider-key-stays-in-api' for header, _ in requests)
        assert client.get(base + '/status').json()['head'] == client.get(base + '/diff').json()['head']
    finally:
        provider.shutdown(); provider.server_close(); thread.join(timeout=5)


def test_whole_app_is_saved_separately_and_rejects_changed_review(isolated_database):
    import time
    client, _ = account()
    _, native = device(client)
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Complete published app'}).json()
    base = '/api/code-library/' + entry['id'] + '/runtime'
    assert client.post(base + '/create', json={'entry_revision': 1}).status_code == 200
    assert client.put(base + '/file?path=dist/index.html', content=b'<script src="/main.js"></script>').status_code == 200
    assert client.put(base + '/file?path=dist/main.js', content=b'window.published="reviewed"').status_code == 200
    snapshot = client.post(base + '/app-snapshot', json={'path': 'dist'})
    assert snapshot.status_code == 200, snapshot.text
    request = {'operation_id': str(uuid4()), 'title': 'Saved complete app', 'path': 'dist', 'sha256': snapshot.json()['sha256']}
    response = client.post(base + '/publish', json=request)
    assert response.status_code == 200, response.text
    app_id = response.json()['id']
    assert client.get('/api/code-library/'+app_id+'/runtime/execution').status_code==200
    assert client.post('/api/code-library/'+app_id+'/runtime/execution',json={'target':'unavailable'}).status_code==403
    assert response.json()['definition']['runtime'] == 'native'
    assert client.get('/api/code-library/'+response.json()['id']+'/template').status_code==422
    assert client.post(base + '/publish', json=request).json()['id'] == app_id
    listed = client.get('/api/code-library').json()['items']
    assert next(item for item in listed if item['id'] == app_id)['has_content']
    source = client.get(base + '/file?path=dist/main.js')
    assert client.put(base + '/file?path=dist/main.js', content=b'window.published="private-change"', headers={'If-Match': source.headers['etag']}).status_code == 200
    assert client.post(base + '/publish', json={**request, 'operation_id': str(uuid4())}).status_code == 409
    app_base = '/bridge/code-library/' + app_id
    response = native.post(app_base + '/runtime/launch', json={})
    assert response.status_code == 200, response.text
    LEGACY_STATIC_SERVER = 'python -m http.server "$PORT" --bind 127.0.0.1'  # The removed automatic static server.
    with connection() as db:
        db.execute('UPDATE code_native_apps SET command=%s WHERE entry_id=%s',(LEGACY_STATIC_SERVER,app_id))
    assert native.post(app_base+'/runtime/launch',json={}).status_code==200
    assert client.post(base+'/publish',json=request).json()['id']==app_id
    deadline = time.monotonic() + 10
    while True:
        response = native.get(app_base + '/preview/main.js')
        if response.status_code == 200 or time.monotonic() >= deadline: break
        time.sleep(.1)
    assert response.status_code == 200, response.text
    assert response.content == b'window.published="reviewed"'
    application_result = {'operation_id': str(uuid4()), 'kind': 'note', 'title': 'Result from the running app',
                          'body': 'A complete result waiting for explicit confirmation.'}
    with connection() as db:
        before = db.execute('SELECT count(*) n FROM documents').fetchone()['n']
    assert native.post(app_base + '/runtime/app-result', json=application_result).status_code == 403
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM documents').fetchone()['n'] == before
    confirmed = client.post('/api/code-library/' + app_id + '/runtime/app-result', json=application_result)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['item']['body'] == application_result['body']
    assert client.put('/api/code-library/' + app_id + '/runtime/file?path=main.js', content=b'overwrite').status_code == 409




def test_different_code_projects_dispatch_in_parallel_with_normal_chat(isolated_database):
    client, _ = account()
    tasks = []
    for title in ('First code project', 'Second code project'):
        entry = client.post('/api/code-library', json={'kind':'code','title':title}).json()
        base = '/api/code-library/' + entry['id'] + '/runtime'
        assert client.post(base + '/create', json={'entry_revision':1}).status_code == 200
        assert client.post(base + '/open', json={}).status_code == 200
        session = client.post(base + '/engine/session', json={}).json()['id']
        response = client.post(base + '/turns', json={'entry_revision':1,'prompt':'Explain',
            'session_id':session,'idempotency_key':str(uuid4())})
        assert response.status_code == 200, response.text
        tasks.append(response.json()['id'])
    response = client.post('/api/tasks', json={'prompt':'Ordinary chat','idempotency_key':str(uuid4())})
    assert response.status_code == 200, response.text
    tasks.append(response.json()['id'])
    from native_worker import pending_tasks
    statement = pending_tasks()
    with connection() as db:
        assert {str(row['task_id']) for row in db.execute(statement).fetchall()} == set(tasks)
        db.execute('UPDATE outbox SET queued=true WHERE task_id=%s',(tasks[0],))
        assert {str(row['task_id']) for row in db.execute(statement).fetchall()} == set(tasks[1:])


def test_file_capability_and_server_side_plan_fence_without_token_environment(isolated_database,monkeypatch,tmp_path):
    import io,tarfile
    token=os.environ['LUMEN_CODE_RUNTIME_TOKEN']
    capability=tmp_path/'capability';capability.write_text(token)
    monkeypatch.setenv('LUMEN_CODE_RUNTIME_TOKEN_FILE',str(capability))
    monkeypatch.delenv('LUMEN_CODE_RUNTIME_TOKEN')
    client,_=account();_,native=device(client)
    entry=client.post('/api/code-library',json={'kind':'code','title':'File capability and Plan'}).json()
    base='/api/code-library/'+entry['id']+'/runtime'
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode='w') as archive:
        item=tarfile.TarInfo('index.html');data=b'<h1>Retained</h1>';item.size=len(data);archive.addfile(item,io.BytesIO(data))
    response=native.post('/bridge/code-library/'+entry['id']+'/runtime/import?revision=1',content=stream.getvalue(),headers={'Content-Type':'application/x-tar'})
    assert response.status_code==200,response.text
    assert client.post(base+'/open',json={}).status_code==200
    source=client.get(base+'/file?path=index.html');assert source.content==data
    assert client.post(base+'/mode',json={'mode':'plan'}).status_code==200
    assert client.get(base+'/status').json()['mode']=='plan'
    assert client.put(base+'/file?path=index.html',content=b'forbidden',headers={'If-Match':source.headers['etag']}).status_code==403
    assert client.post(base+'/ports',json={'connect':[5432]}).status_code==403
    diff=client.get(base+'/diff').json()
    assert client.post(base+'/apply',json={'head':diff['head'],'tree':diff['tree']}).status_code==403
    assert client.get(base+'/file?path=index.html').content==data
    assert client.post(base+'/mode',json={'mode':'build'}).status_code==200
    assert client.put(base+'/file?path=index.html',content=b'<h1>Explicit build</h1>',headers={'If-Match':source.headers['etag']}).status_code==200


def test_native_history_questions_and_continuation_keep_material_authority(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,_=account()
    entry=client.post('/api/code-library',json={'kind':'code','title':'Separate native conversations'}).json()
    base='/api/code-library/'+entry['id']+'/runtime'
    assert client.post(base+'/create',json={'entry_revision':1}).status_code==200
    first=client.post(base+'/engine/session',json={'title':'Referenced source'}).json()['id']
    assert client.post(base+'/engine/session',json={'parentID':first}).status_code==422
    note=client.post('/api/documents',json={'title':'Selected reference','body':'Private source','ai_allowed':True}).json()
    request={'entry_revision':1,'prompt':'Read selected source','session_id':first,'idempotency_key':str(uuid4()),
             'attachments':[{'kind':'note','id':note['id'],'revision':1,'mode':'reference'}]}
    response=client.post(base+'/turns',json=request)
    assert response.status_code==200,response.text
    assert client.post(base+'/engine/session',json={}).status_code==409
    assert client.post('/api/tasks/'+response.json()['id']+'/cancel',json={}).status_code==200
    second=client.post(base+'/engine/session',json={'title':'No reference'}).json()['id']
    for kind in ('question','permission'):
        assert client.get(base+'/engine/'+kind).status_code==422
        assert client.get(base+'/engine/'+kind+'?session='+first).json()==[]
        assert client.post(base+'/engine/'+kind+'/unknown/reply?session='+first,json={}).status_code==404
    assert client.get(base+'/engine/event').status_code==404
    changed=client.patch('/api/documents/'+note['id'],json={'revision':1,'title':note['title'],'body':note['body'],'ai_allowed':False})
    assert changed.status_code==200,changed.text
    for path in ('session/'+first,'session/'+first+'/message','question?session='+first,'permission?session='+first):
        assert client.get(base+'/engine/'+path).status_code==403,path
    assert client.post(base+'/engine/question/unknown/reply?session='+first,json={}).status_code==403
    assert client.post(base+'/turns',json={**request,'idempotency_key':str(uuid4())}).status_code==403
    assert [v['id'] for v in client.get(base+'/engine/session?limit=50').json()]==[second]
    assert client.get(base+'/engine/session/'+second+'/message').status_code==200


def test_history_filter_rolls_back_denied_source_area_before_next_session(isolated_database):
    client,_=account();paired,native=device(client)
    entry=client.post('/api/code-library',json={'kind':'code','title':'Source-area history filter'}).json()
    base='/api/code-library/'+entry['id']+'/runtime';bridge='/bridge/code-library/'+entry['id']+'/runtime'
    assert client.post(base+'/create',json={'entry_revision':1}).status_code==200
    first=client.post(base+'/engine/session',json={'title':'Requires selected Note'}).json()['id']
    note=client.post('/api/documents',json={'title':'Explicit source','body':'Private reference','ai_allowed':True}).json()
    job=client.post(base+'/turns',json={'entry_revision':1,'session_id':first,'prompt':'Read Note','idempotency_key':str(uuid4()),
        'attachments':[{'kind':'note','id':note['id'],'revision':1,'mode':'reference'}]}).json()
    assert client.post('/api/tasks/'+job['id']+'/cancel',json={}).status_code==200
    second=client.post(base+'/engine/session',json={'title':'No selected sources'}).json()['id']
    response=native.get(bridge+'/engine/session?limit=1')
    assert response.status_code==200,response.text
    assert [v['id'] for v in response.json()]==[second]
    assert native.get(bridge+'/engine/session/'+first+'/message').status_code==403
    assert native.get(bridge+'/engine/session/'+second+'/message').status_code==200
    path='/api/devices/'+paired['id']+'/data-access'
    assert client.put(path,json={'areas':['code','tasks','artifacts','memory'],'revision':client.get(path).json()['revision']}).status_code==200
    assert {v['id'] for v in native.get(bridge+'/engine/session').json()}=={first,second}
    visible = native.get(bridge+'/engine/session/'+first+'/message')
    assert visible.status_code == 200, visible.text
    assert visible.json() == []
    # A turn that was handed out and then stopped published nothing either: the conversation reads as it stood before it.
    # That it was asked, and that it ended, stands with the project's turns; what it did is told to the next turn.
    with connection() as db:
        assert db.execute("UPDATE outbox SET queued=true WHERE task_id=%s AND NOT queued", (job['id'],)).rowcount == 1
    stopped = native.get(bridge+'/engine/session/'+first+'/message')
    assert (stopped.status_code, stopped.json()) == (200, []), stopped.text
    assert [(t['prompt'], t['state']) for t in client.get(base+'/turns').json()['items'] if t['id'] == job['id']] == [('', 'cancelled')]


def test_actual_native_child_cannot_acquire_independent_material_grants(isolated_database,project_runtime):
    import json,subprocess
    from test_task_context import task_publication_snapshot
    client,user=account();paired,native=device(client)
    grant='/api/devices/'+paired['id']+'/data-access'
    assert client.put(grant,json={'areas':['code','tasks','artifacts','notes'],'revision':client.get(grant).json()['revision']}).status_code==200
    entry=client.post('/api/code-library',json={'kind':'code','title':'Actual native child boundary'}).json()
    base='/bridge/code-library/'+entry['id']+'/runtime'
    assert native.post(base+'/create',json={'entry_revision':1}).status_code==200
    created=native.post(base+'/engine/session',json={'title':'Registered root'})
    assert created.status_code==200,created.text
    root=created.json()['id']
    # A conversation is made in the engine when that first works in it: open it as a turn does, without a prompt.
    opened=project_runtime.post(f"/projects/{user['id']}/{entry['id']}/open",json={'session_id':root,'configuration':{
        'model':'synthetic/test','enabled_providers':['synthetic'],
        'provider':{'synthetic':{'npm':'@ai-sdk/openai-compatible','models':{'test':{'name':'test'}},
                                 'options':{'baseURL':'http://127.0.0.1:9/v1','apiKey':'synthetic'}}},
        'agent':{'lumen-code':{'mode':'primary','description':'Lumen Code'}}}})
    assert opened.status_code==200,opened.text
    # Test-only administration of our disposable engine, without printing its credentials.
    script='''import base64,hashlib,json,sys,urllib.request
from pathlib import Path
working='/code-projects/'+sys.argv[1]+'/'+sys.argv[2]+'/working'
index=Path(working).parent/'.sessions-v2.json'
if len(sys.argv)==3:
 print(hashlib.sha256(index.read_bytes()).hexdigest());sys.exit()
for candidate in Path('/proc').iterdir():
 if not candidate.name.isdecimal():continue
 try:
  env=dict(v.split('=',1) for v in (candidate/'environ').read_text().split(chr(0)) if '=' in v)
  if env.get('LUMEN_CODE_DIRECTORY')!=working or 'OPENCODE_SERVER_PASSWORD' not in env:continue
  args=(candidate/'cmdline').read_text().split(chr(0))
  if '--port' not in args:continue
 except (OSError,ValueError):continue
 port=int(args[args.index('--port')+1]);address='127.0.0.1'
 auth=base64.b64encode(('opencode:'+env['OPENCODE_SERVER_PASSWORD']).encode()).decode()
 request=urllib.request.Request('http://'+address+':'+str(port)+'/api/session',data=json.dumps({'parentID':sys.argv[3],'title':'Native child'}).encode(),headers={'Authorization':'Basic '+auth,'Content-Type':'application/json'})
 with urllib.request.urlopen(request) as response:child=json.load(response)["data"]
 print(json.dumps({'id':child['id'],'parentID':child['parentID'],'index':hashlib.sha256(index.read_bytes()).hexdigest()}));break
else:raise RuntimeError('Own synthetic engine not found')
'''
    command=['docker','exec',project_runtime.container,'python','-c',script,str(user['id']),entry['id']]
    created_child = subprocess.run([*command, root], text=True, timeout=20, capture_output=True)
    if created_child.returncode:
        pytest.fail('The isolated engine failed to create the test child session')
    child = json.loads(created_child.stdout)
    assert child['parentID']==root
    note=client.post('/api/documents',json={'title':'Independent source','body':'Not inherited','ai_allowed':True}).json()
    before=task_publication_snapshot(user);access=client.get(grant).json()
    assert native.get(base+'/engine/session/'+child['id']+'/message').status_code==404
    response=native.post(base+'/turns',json={'entry_revision':1,'session_id':child['id'],'prompt':'Read an additional source',
        'idempotency_key':str(uuid4()),'attachments':[{'id':note['id'],'kind':'note','revision':1,'mode':'reference'}]})
    assert response.status_code in (404,422),response.text
    assert task_publication_snapshot(user)==before and client.get(grant).json()==access
    assert subprocess.check_output(command,text=True,timeout=20).strip()==child['index']
    assert [v['id'] for v in native.get(base+'/engine/session').json()]==[root]
