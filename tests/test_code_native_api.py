"""Actual PostgreSQL contracts and isolated OpenCode, without a model-provider key."""
import hashlib
import os
from uuid import uuid4
import pytest
from server.db import connection
from test_auth import account
from fastapi.testclient import TestClient
from server.app import app

pytestmark = pytest.mark.skipif(not os.getenv('LUMEN_CODE_RUNTIME_TOKEN'), reason='requires private test runtime')


@pytest.fixture(autouse=True)
def stop_disposable_project_processes(isolated_database):
    yield
    from server.code_runtime_client import client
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
        assert archive.extractfile('./.git/config').read().startswith(b'[core]')
        assert archive.extractfile('./src/main.js').read() == b'document.body.textContent="Whole app"'
    assert native.post(base + '/runtime/open', json={'mode': 'build'}).status_code == 200
    response = native.post(base + '/runtime/jobs', json={'command': 'python -m http.server "$PORT" --bind 127.0.0.1'})
    assert response.status_code == 200, response.text
    response_job_id = response.json()['id']
    try:
        deadline = time.monotonic() + 10
        while True:
            response = native.get(base + '/preview/')
            if response.status_code == 200 or time.monotonic() > deadline: break
            time.sleep(.1)
        assert response.status_code == 200, response.text
        assert b'/src/main.js' in response.content
        assert native.get(base + '/preview/src/main.js').content == b'document.body.textContent="Whole app"'
        assert client.get(base + '/preview/').status_code == 401
        assert native.delete(base + '/runtime/jobs/' + response_job_id).status_code == 200
        websocket = b'''import asyncio,os
from websockets.asyncio.server import serve
async def echo(socket):
    await socket.send("ready")
    async for message in socket:
        await socket.send(message)
async def main():
    async with serve(echo,"127.0.0.1",int(os.environ["PORT"]),compression=None):
        await asyncio.Future()
asyncio.run(main())
'''
        assert native.put(base + '/runtime/file?path=ws.py', content=websocket).status_code == 200
        response = native.post(base + '/runtime/jobs', json={'command': 'python ws.py'})
        assert response.status_code == 200, response.text
        deadline = time.monotonic() + 10
        while native.get(base + '/preview/').status_code != 426 and time.monotonic() < deadline:
            time.sleep(.1)
        with native.websocket_connect(base + '/preview/') as socket:
            assert socket.receive_text() == 'ready'
            socket.send_text('Live application connection')
            assert socket.receive_text() == 'Live application connection'
        path = '/api/devices/' + paired['id'] + '/data-access'
        assert client.put(path, json={'areas': ['tasks', 'artifacts'], 'revision': client.get(path).json()['revision']}).status_code == 200
        assert native.get(base + '/preview/').status_code == 403
    finally:
        # The disposable runtime container owns all fixture processes and is removed after this suite.
        pass


def test_real_opencode_model_turn_writes_a_file_and_keeps_native_history(isolated_database, monkeypatch, tmp_path):
    import json, ssl, subprocess, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from server import engine
    from server.code_native_turns import process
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
                'filePath':'/code-projects/'+str(user['id'])+'/'+entry['id']+'/working/index.html',
                'content':'<h1>Actual native tool output</h1>'}
            delta={'content':'The full app file has been written.'} if done else {'tool_calls':[{
                'index':0,'id':'call_native_'+str(len(results)),'type':'function','function':{'name':name,'arguments':json.dumps(arguments)}}]}
            data = {'id': 'chatcmpl-native', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test',
                    'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]}
            finish = {**data, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop' if done else 'tool_calls'}],
                      'usage': {'prompt_tokens': 10, 'completion_tokens': 10, 'total_tokens': 20}}
            raw = ('data: ' + json.dumps(data) + '\n\ndata: ' + json.dumps(finish) + '\n\ndata: [DONE]\n\n').encode()
            self.send_response(200); self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
                    '-addext', 'subjectAltName=IP:127.0.0.1', '-days', '1', '-keyout', str(key), '-out', str(cert)],
                   check=True, capture_output=True)
    provider = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.load_cert_chain(cert, key)
    provider.socket = tls.wrap_socket(provider.socket, server_side=True)
    thread = threading.Thread(target=provider.serve_forever, daemon=True); thread.start()
    monkeypatch.setenv('SSL_CERT_FILE', str(cert))
    monkeypatch.setattr(engine, 'provider_origin_allowed', lambda url: url == 'https://127.0.0.1:' + str(provider.server_port) + '/v1')
    configuration = {'model': 'fixture/test', 'api_key': 'synthetic-provider-key-stays-in-api',
                     'base_url': 'https://127.0.0.1:' + str(provider.server_port) + '/v1'}
    with connection() as db:
        db.execute('INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)',
                   (user['id'], engine.cipher().encrypt(json.dumps(configuration).encode()).decode()))
    task = client.post(base + '/turns', json={'entry_revision': 1, 'prompt': 'Write the application file.',
        'session_id': session, 'idempotency_key': str(uuid4()), 'mode': 'build',
        'attachments':[{'kind':'note','id':note['id'],'revision':1,'mode':'reference'}]}).json()
    try:
        with connection() as db:
            task = db.execute("UPDATE tasks SET state='running',lease_until=clock_timestamp()+interval '5 minutes' WHERE id=%s RETURNING *", (task['id'],)).fetchone()
        process(task, lambda: None, lambda message: None)
        assert client.get(base + '/file?path=index.html').content == b'<h1>Actual native tool output</h1>'
        assert client.get('/api/tasks/' + str(task['id'])).json()['state'] == 'completed'
        history = client.get(base + '/engine/session/' + session + '/message').json()
        assert any(part['type'] == 'tool' and part['tool'] == 'write' for message in history for part in message['parts'])
        assert any(part['type']=='tool' and part['tool'].endswith('code_material_read') and part['state']['status']=='completed' for message in history for part in message['parts'])
        assert 'selected-container-material-canary' in json.dumps(history)
        user_parts=[part for message in history if message['info']['role']=='user' for part in message['parts'] if part['type']=='text']
        assert [part['text'] for part in user_parts if not part.get('synthetic')] == ['Write the application file.']
        assert any(part.get('synthetic') and note['id'] in part['text'] for part in user_parts)
        assert note['id'] in json.dumps(requests[0][1]['messages'])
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


def test_history_survives_grant_revision_but_execution_and_current_read_stay_fenced(isolated_database):
    from server.desktop_app_tasks import worker_lock, Denied
    client, user = account()
    paired, native = device(client)
    entry = client.post('/api/code-library', json={'kind': 'code', 'title': 'Durable history'}).json()
    base = '/bridge/code-library/' + entry['id'] + '/runtime'
    assert native.post(base + '/create', json={'entry_revision': 1}).status_code == 200
    assert native.post(base + '/open', json={}).status_code == 200
    session = native.post(base + '/engine/session', json={}).json()['id']
    response = native.post(base + '/turns', json={'entry_revision': 1, 'prompt': 'Explain',
        'session_id': session, 'idempotency_key': str(uuid4()), 'mode': 'plan'})
    assert response.status_code == 200, response.text
    task = response.json()
    grant = '/api/devices/' + paired['id'] + '/data-access'
    assert client.put(grant, json={'areas': ['code','tasks','artifacts','notes'],
        'revision': client.get(grant).json()['revision']}).status_code == 200
    assert native.get(base + '/engine/session/' + session + '/message').status_code == 200
    with connection(user['id']) as db:
        with pytest.raises(Denied):
            with db.transaction():worker_lock(db, task['id'])
    assert client.put(grant, json={'areas': ['tasks','artifacts'],
        'revision': client.get(grant).json()['revision']}).status_code == 200
    assert native.get(base + '/engine/session/' + session + '/message').status_code == 403


def test_different_code_projects_dispatch_in_parallel_with_normal_chat(isolated_database):
    import ast
    from pathlib import Path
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
    tree = ast.parse((Path(__file__).parents[1]/'server/worker.py').read_text())
    statement = ast.literal_eval(next(n.value for n in tree.body if isinstance(n,ast.Assign)
        and any(isinstance(t,ast.Name) and t.id=='PENDING_TASKS' for t in n.targets)))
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
    assert native.get(bridge+'/engine/session/'+first+'/message').status_code==200


@pytest.mark.skipif(not os.getenv('LUMEN_CODE_TEST_CONTAINER'),reason='requires own disposable runtime container')
def test_actual_native_child_cannot_acquire_independent_material_grants(isolated_database):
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
    # Test-only administration of our disposable engine, without printing its credentials.
    script='''import base64,hashlib,json,sys,urllib.request
from pathlib import Path
working='/code-projects/'+sys.argv[1]+'/'+sys.argv[2]+'/working'
index=Path(working).parent/'.sessions.json'
if len(sys.argv)==3:
 print(hashlib.sha256(index.read_bytes()).hexdigest());sys.exit()
from code_containers import Containers
from urllib.parse import urlencode
control=Containers('/code-projects')
labels=control.labels(Path(working).parent)
query=urlencode({'all':'true','filters':json.dumps({'label':[k+'='+v for k,v in labels.items()]})})
for item in control.api('GET','/containers/json?'+query):
 info=control.api('GET','/containers/'+item['Id']+'/json')
 env=dict(v.split('=',1) for v in info['Config']['Env'])
 if 'OPENCODE_SERVER_PASSWORD' not in env:continue
 port=int(info['Config']['Entrypoint'][3]);address=next(iter(info['NetworkSettings']['Networks'].values()))['IPAddress']
 auth=base64.b64encode(('opencode:'+env['OPENCODE_SERVER_PASSWORD']).encode()).decode()
 request=urllib.request.Request('http://'+address+':'+str(port)+'/session',data=json.dumps({'parentID':sys.argv[3],'title':'Native child'}).encode(),headers={'Authorization':'Basic '+auth,'Content-Type':'application/json'})
 with urllib.request.urlopen(request) as response:child=json.load(response)
 print(json.dumps({'id':child['id'],'parentID':child['parentID'],'index':hashlib.sha256(index.read_bytes()).hexdigest()}));break
else:raise RuntimeError('Own synthetic engine not found')
'''
    command=['docker','exec',os.environ['LUMEN_CODE_TEST_CONTAINER'],'python','-c',script,str(user['id']),entry['id']]
    child=json.loads(subprocess.check_output([*command,root],text=True,timeout=20))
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


def test_api_cancel_bypasses_clone_writer_lock_and_ends_real_git_before_binding(isolated_database,monkeypatch,tmp_path):
    import json,threading,time
    from contextlib import contextmanager
    from concurrent.futures import ThreadPoolExecutor
    from http.server import ThreadingHTTPServer
    import httpx
    from server import code_runtime_client
    from server.code_runner import Projects,Handler
    class SlowClone(Projects):
        def execute(self,args,cwd,*,env=None):
            if 'clone' in args:
                # A real Git subprocess stands in for the stalled remote transport.
                args=['git','-c','alias.delayed=!sleep 60','delayed']
            return super().execute(args,cwd,env=env)
    projects=SlowClone(tmp_path/'projects')
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.projects,server.token=projects,'synthetic-concurrent-cancel-runtime-capability'
    listener=threading.Thread(target=server.serve_forever,daemon=True);listener.start()
    @contextmanager
    def local_runtime():
        with httpx.Client(base_url='http://127.0.0.1:'+str(server.server_port),timeout=None,
                headers={'Authorization':'Bearer '+server.token}) as client:yield client
    monkeypatch.setattr(code_runtime_client,'client',local_runtime)
    client,user=account();foreign,_=account()
    project=client.post('/api/project-collections',json={'id':str(uuid4()),'title':'Cancellation association'}).json()
    entry=client.post('/api/code-library',json={'kind':'code','title':'Slow clone cancellation','project_id':project['id']}).json()
    base='/api/code-library/'+entry['id']+'/runtime'
    repo=projects.project(str(user['id']),entry['id']);pool=ThreadPoolExecutor(max_workers=2)
    future=pool.submit(client.post,base+'/create',json={'entry_revision':1,'remote':'https://example.invalid/slow.git'})
    try:
        deadline=time.monotonic()+5
        while not projects.git_processes.get(str(repo.root)) and time.monotonic()<deadline:time.sleep(.01)
        assert projects.git_processes.get(str(repo.root)), 'Create did not enter the real Git process'
        with connection() as db:
            # The normal create path still holds its writer lock.
            row=db.execute("SELECT count(*) count FROM pg_locks WHERE relation='code_library'::regclass AND mode='RowShareLock'").fetchone()
            assert row['count']>0
        assert foreign.post(base+'/cancel-git',json={}).status_code in (403,404)
        started=time.monotonic()
        cancelled=pool.submit(client.post,base+'/cancel-git',json={}).result(timeout=3)
        assert cancelled.status_code==200,cancelled.text
        assert time.monotonic()-started<3
        result=future.result(timeout=3)
        assert result.status_code==409,result.text
        with connection() as db:
            assert db.execute('SELECT count(*) count FROM code_native_projects WHERE entry_id=%s',(entry['id'],)).fetchone()['count']==0
        assert client.get('/api/code-library/'+entry['id']).json()['revision']==1
        assert not projects.git_processes
    finally:
        projects.cancel_git(repo.root)
        pool.shutdown(wait=True,cancel_futures=True)
        server.shutdown();server.server_close();listener.join(timeout=5)


def test_streamed_write_polls_and_health_share_one_asgi_loop_without_deadlock(isolated_database,monkeypatch):
    import asyncio,json,socket,threading,time
    from concurrent.futures import ThreadPoolExecutor
    from http.server import ThreadingHTTPServer
    import httpx,uvicorn
    from server.code_runner import Handler
    release=threading.Event();received=threading.Event()
    class Runtime(Handler):
        def route(self):
            if self.command=='POST':
                list(self.chunks());received.set();assert release.wait(12)
                return self.json(200,{'id':'synthetic-job'})
            return self.json(200,{'items':[]})
    runtime=ThreadingHTTPServer(('127.0.0.1',0),Runtime)
    rt=threading.Thread(target=runtime.serve_forever,daemon=True);rt.start()
    original=httpx.AsyncClient
    def local_async_client(*args,**kwargs):
        if kwargs.get('base_url')=='http://127.0.0.1:8033':kwargs['base_url']='http://127.0.0.1:'+str(runtime.server_port)
        return original(*args,**kwargs)
    monkeypatch.setattr(httpx,'AsyncClient',local_async_client)
    browser,user=account()
    entry=browser.post('/api/code-library',json={'kind':'code','title':'One-loop write authority'}).json()
    with connection() as db:db.execute('INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)',(entry['id'],user['id'],'a'*40))
    sock=socket.socket();sock.bind(('127.0.0.1',0));sock.listen()
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=sock.getsockname()[1],lifespan='off',log_level='error'))
    def serve():
        loop=asyncio.new_event_loop();asyncio.set_event_loop(loop)
        # The lock owner must release even when all inspection workers are waiting.
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        try:loop.run_until_complete(server.serve(sockets=[sock]))
        finally:loop.run_until_complete(loop.shutdown_default_executor());loop.close()
    api=threading.Thread(target=serve,daemon=True);api.start()
    until=time.monotonic()+5
    while not server.started and time.monotonic()<until:time.sleep(.01)
    assert server.started
    origin='http://127.0.0.1:'+str(sock.getsockname()[1]);base='/api/code-library/'+entry['id']+'/runtime'
    headers={'Origin':'http://testserver','X-Lumen-CSRF':browser.headers['X-Lumen-CSRF'],
             'Cookie':'lumen_session='+browser.cookies.get('lumen_session')}
    pool=ThreadPoolExecutor(max_workers=5)
    def call(method,path,**kwargs):
        with httpx.Client(base_url=origin,headers=headers,timeout=10) as client:return client.request(method,path,**kwargs)
    writer=pool.submit(call,'POST',base+'/jobs',json={'command':'true'})
    try:
        assert received.wait(5),'Write did not reach its delayed upstream response'
        polls=[pool.submit(call,'GET',base+'/jobs') for _ in range(3)]
        time.sleep(.15)
        with httpx.Client(base_url=origin,timeout=2) as client:status=client.get('/api/status')
        assert status.status_code==200
        release.set()
        assert writer.result(timeout=5).status_code==200
        assert all(p.result(timeout=5).status_code==200 for p in polls)
    finally:
        release.set()
        # A deliberately failing old implementation can leave the disposable loop in SQL wait.
        with connection() as db:
            for row in db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND cardinality(pg_blocking_pids(pid))>0').fetchall():
                db.execute('SELECT pg_cancel_backend(%s)',(row['pid'],))
        pool.shutdown(wait=True,cancel_futures=True)
        server.should_exit=True;api.join(timeout=5)
        runtime.shutdown();runtime.server_close();rt.join(timeout=5)
        assert not api.is_alive()
        with connection() as db:db.execute('DELETE FROM code_native_projects WHERE entry_id=%s',(entry['id'],))
