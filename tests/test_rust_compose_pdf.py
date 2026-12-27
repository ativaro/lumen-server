"""Real native Compose PDF admission, source bytes and session-bound receipts."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_compose_pdf_jobs import ready as ready
from test_desktop_app_tasks import environment as environment
from test_own_model import ENGINE, MODEL, server as server  # noqa: F401
from test_rust_api import auth, rust_server as rust_server
from test_rust_provider import allow


def submit(rust,ready,key=None,client=None,raw=None,query='mode=correct'):
    return rust.post('/api/translate/pdf?'+query,headers={**auth(client or ready['client']),
        'Content-Type':'application/pdf','X-Lumen-Operation':key or str(uuid4())},
        content=ready['raw'] if raw is None else raw)


def test_native_pdf_admission_history_parts_cancel_and_exact_replay(ready,request):
    rust=request.getfixturevalue('rust_server')
    key=str(uuid4())
    created=submit(rust,ready,key)
    assert created.status_code==200,created.text
    task=created.json()
    path='/api/translate/pdf/'+task['id']
    assert task['kind']=='compose_pdf' and not task['tools_enabled']
    assert submit(rust,ready,key).json()==task
    assert submit(rust,ready,key,query='mode=rewrite').status_code==409
    assert submit(rust,ready,key,client=ready['owner']).status_code==403
    detail=rust.get(path,headers=auth(ready['client']))
    assert detail.status_code==200,detail.text
    assert detail.json()==ready['client'].get(path).json()
    history=rust.get('/api/translate/pdf',headers=auth(ready['client']))
    assert history.status_code==200,history.text
    assert any(row['id']==task['id'] for row in history.json())
    original=rust.get(path+'/original',headers=auth(ready['client']))
    assert original.status_code==200,original.text
    assert original.content==ready['raw'] and original.headers['content-type']=='application/pdf'
    partial=rust.get(path+'/original',headers={**auth(ready['client']),'Range':'bytes=0-4'})
    assert partial.status_code==206 and partial.content==b'%PDF-'
    assert rust.get(path+'/result',headers=auth(ready['client'])).status_code==409
    other,_=account()
    assert rust.get(path,headers=auth(other)).status_code in (403,404)
    cancelled=rust.post(path+'/cancel',headers=auth(ready['client']))
    assert cancelled.status_code==200,cancelled.text
    assert cancelled.json()['state']=='cancelled'
    assert rust.post(path+'/cancel',headers=auth(ready['client'])).json()==cancelled.json()
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
        proof=db.execute('SELECT * FROM compose_pdf_jobs WHERE task_id=%s',(task['id'],)).fetchone()
        assert str(proof['device_id'])==ready['device']['id'] and proof['output_id'] is None




def test_native_pdf_stream_limit_and_mobile_deny_publish_nothing(ready,request):
    from test_mobile_scopes import paired_mobile
    rust=request.getfixturevalue('rust_server')
    def chunks():
        yield b'%PDF-'
        for _ in range(401):
            yield b'x'*(128*1024)
    result=rust.post('/api/translate/pdf?mode=correct',headers={**auth(ready['client']),
        'Content-Type':'application/pdf','X-Lumen-Operation':str(uuid4())},content=chunks())
    assert result.status_code==413,result.text
    _,_,mobile,_=paired_mobile()
    assert submit(rust,ready,client=mobile).status_code==403
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files WHERE author_id=%s',(ready['user']['id'],)).fetchone()['n']==0
        assert db.execute('SELECT count(*) n FROM tasks WHERE actor_id=%s',(ready['user']['id'],)).fetchone()['n']==0


@pytest.mark.parametrize('english', [False, True])
def test_native_pdf_upload_runs_actual_queue_layout_and_publication(ready,request,monkeypatch,english):
    import json
    from test_rust_document_export import text
    import native_worker as task_execution
    ready['owner'].put('/api/sync-preferences', json={
        'revision': 0, 'enabled': False, 'profile': {'language': 'en' if english else 'de'},
    }).raise_for_status()
    rust=request.getfixturevalue('rust_server')
    created=submit(rust,ready)
    assert created.status_code==200,created.text
    calls=[]
    def model(task,context,check):
        check()
        segments=json.loads(task['prompt'].split('<source_data>\n',1)[1].split('\n</source_data>')[0])
        calls.append(segments)
        return json.dumps({'segments':[dict(id=s['id'],parts=['Grüezi']*len(s['parts'])) for s in segments]})
    monkeypatch.setattr(task_execution,'respond',model)
    task_execution.execute(created.json()['id'])
    path='/api/translate/pdf/'+created.json()['id']
    details=rust.get(path,headers=auth(ready['client']))
    assert details.status_code==200,details.text
    assert details.json()['state']=='completed',details.json()['error']
    with connection() as db:
        assert db.execute('SELECT result FROM tasks WHERE id=%s', (created.json()['id'],)).fetchone()['result'] == (
            'PDF ready.' if english else 'PDF fertig.')
    assert calls and all(0<row['scale']<1 for row in details.json()['layout']['reduced'])
    output=rust.get(path+'/result',headers=auth(ready['client']))
    assert output.status_code==200,output.text
    assert 'Grüezi' in text(output.content)
    assert rust.get(path+'/original',headers=auth(ready['client'])).content==ready['raw']


def test_native_pdf_phase_renews_live_generation_and_rejects_cancelled_publication(ready,request):
    from fastapi import HTTPException
    from native_tool import _run
    rust=request.getfixturevalue('rust_server')
    response=submit(rust,ready)
    assert response.status_code==200,response.text
    identity=response.json()['id']
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 seconds' WHERE id=%s",(identity,))
    job=dict(task=identity,generation=1)
    inspected=_run('compose_pdf',{**job,'operation':{'kind':'inspect'}},mode='compose-pdf')
    assert inspected['manifest']['segments']
    with connection() as db:
        assert db.execute("SELECT lease_until>now()+interval '50 seconds' AS live FROM tasks WHERE id=%s",(identity,)).fetchone()['live']
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s",(identity,))
    operation=dict(kind='publish',manifest=inspected['manifest'],translations={s['id']:s['parts'] for s in inspected['manifest']['segments']})
    with pytest.raises(HTTPException) as denied:
        _run('compose_pdf',{**job,'operation':operation},mode='compose-pdf')
    assert denied.value.status_code==409
    with connection() as db:
        assert db.execute('SELECT output_id FROM compose_pdf_jobs WHERE task_id=%s',(identity,)).fetchone()['output_id'] is None


@pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")
def test_a_pdf_translation_says_that_its_model_does_not_answer(ready, request, server):
    """Its model runs are throw-away ones without tools: the task says why it waits all the same, and no longer once
    the model answers."""
    rust = request.getfixturevalue('rust_server')
    allow(ready['user'], server.origin)
    saved = ready['owner'].post('/api/provider/setup', headers=auth(ready['owner']), json={
        'provider': 'local', 'base_url': server.origin + '/v1', 'api_key': '', 'model': MODEL})
    assert saved.status_code == 200, saved.text

    def model(value):
        said = json.dumps([m['content'] for m in value['messages'] if m['role'] == 'user'], ensure_ascii=False)
        if '<source_data>' not in said:
            return 'Titel'
        content = next(m['content'] for m in value['messages'] if m['role'] == 'user')
        text = content if isinstance(content, str) else ''.join(part.get('text', '') for part in content)
        segments = json.loads(text.split('<source_data>\n', 1)[1].split('\n</source_data>')[0])
        return json.dumps({'segments': [dict(id=s['id'], parts=['Grüezi'] * len(s['parts'])) for s in segments]})

    server.script, server.refusing = model, {MODEL: 503}
    created = submit(rust, ready)
    assert created.status_code == 200, created.text
    path = '/api/translate/pdf/' + created.json()['id']

    def shown():
        answer = rust.get(path, headers=auth(ready['client']))
        assert answer.status_code == 200, answer.text
        return answer.json()

    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(native_worker.execute, created.json()['id'])
        note = None
        for _ in range(600):
            current = shown()
            note = (current.get('engine_trace') or {}).get('provider')
            if note or current['state'] not in ('queued', 'running'):
                break
            time.sleep(.2)
        server.refusing = {}
        running.result(180)
    assert note and note['state'] == 'waiting' and 'does not support chat' in note['quote'], (note, shown()['error'])
    assert 'lumen' not in note, note  # the provider's words are not Lumen's
    done = shown()
    assert done['state'] == 'completed', done['error']
    assert not (done['engine_trace'] or {}).get('provider'), done['engine_trace']
