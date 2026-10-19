import json
from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def plan():
    return dict(trigger='interval',minutes=15,watch='',cron='0 9 * * *',timezone='Europe/Zurich',steps=[{'title':'Prüfen','prompt':'Fasse offene Punkte zusammen'}],condition='changed',outputs=['note','task_draft','notify'],source_ids=[],service_ids=[])


def make(client,value=None):
    response=client.post('/api/code-library',json=dict(kind='automation',title='Ablauf',definition={'flow':json.dumps(value or plan())}))
    assert response.status_code==200,response.text
    return response.json()


def test_paused_real_routine_and_binding_fences():
    a,_=account();b,_=account();entry=make(a);routine=a.get('/api/routines').json()[0]
    assert not routine['enabled'] and routine['code_plan']['steps'][0]['title']=='Prüfen'
    assert entry['definition']['routine_id']==routine['id']
    exported=a.get('/api/code-library/'+entry['id']+'/template').json()
    assert 'Fasse offene Punkte zusammen' in exported['definition']['prompt']
    assert set(exported['definition'])=={'prompt'}
    assert b.get('/api/code-library/'+entry['id']).status_code==404
    assert a.patch('/api/routines/'+routine['id'],json={'enabled':True,'revision':routine['revision']}).status_code==200
    payload={k:entry[k] for k in ('kind','title','description','definition','project_id','revision')}
    changed=plan();changed['steps'][0]['prompt']='Neuer Auftrag'
    payload['definition']={**entry['definition'],'flow':json.dumps(changed)}
    response=a.put('/api/code-library/'+entry['id'],json=payload);assert response.status_code==200,response.text
    fresh=a.get('/api/routines').json()[0]
    assert not fresh['enabled'] and fresh['revision']>routine['revision']
    assert a.patch('/api/routines/'+routine['id'],json={'enabled':True,'revision':routine['revision']}).status_code==409
    response=a.put('/api/routines/'+routine['id'],json={k:fresh[k] for k in ('name','kind','prompt','trigger','interval_minutes','cron','timezone','quiet_start','quiet_end','revision')});assert response.status_code==409,response.text
    entry=a.get('/api/code-library/'+entry['id']).json();payload={k:entry[k] for k in ('kind','title','description','definition','project_id','revision')};payload['definition']={'flow':entry['definition']['flow']}
    assert a.put('/api/code-library/'+entry['id'],json=payload).status_code==422
    bad=plan();bad['source_ids']=[str(uuid4())]
    assert a.post('/api/code-library',json=dict(kind='automation',title='Bad',definition={'flow':json.dumps(bad)})).status_code in (403,404)


def test_real_worker_outputs_once_and_rejects_changed_plan(monkeypatch,tmp_path):
    from server.worker import execute
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    a,user=account();entry=make(a);url='/api/code-library/'+entry['id']
    monkeypatch.setattr('server.worker.respond',lambda *args:'{"summary":"Offener Termin","findings":[]}')
    task=a.post(url+'/runs',json={'idempotency_key':uuid4().hex}).json();execute(task['id']);execute(task['id'])
    with connection(user['id']) as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(task['id'],)).fetchone()['state']=='completed'
        assert len(db.execute("SELECT * FROM documents WHERE source_task=%s",(task['id'],)).fetchall())==2
        assert len(db.execute('SELECT * FROM notifications WHERE task_id=%s',(task['id'],)).fetchall())==1
    task2=a.post(url+'/runs',json={'idempotency_key':uuid4().hex}).json();execute(task2['id'])
    with connection(user['id']) as db:assert not db.execute('SELECT * FROM documents WHERE source_task=%s',(task2['id'],)).fetchall()
    task3=a.post(url+'/runs',json={'idempotency_key':uuid4().hex}).json()
    body={k:entry[k] for k in ('kind','title','description','definition','project_id','revision')};body['archived']=True
    before=a.get(url).json();routine=a.get('/api/routines').json()
    assert a.put(url,json=body).status_code==409
    assert a.get(url).json()==before and a.get('/api/routines').json()==routine
    assert a.get('/api/tasks/'+task3['id']).json()['state']=='queued'
    assert a.post('/api/tasks/'+task3['id']+'/cancel').status_code==200
    assert a.put(url,json=body).status_code==200
    execute(task3['id'])
    with connection(user['id']) as db:assert not db.execute('SELECT * FROM documents WHERE source_task=%s',(task3['id'],)).fetchall()


def test_working_examples_have_restricted_document_policy():
    a,_=account()
    for key in ('compare','packing','budget'):
        response=a.get('/api/code-library/example-'+key+'/document')
        assert response.status_code==200,response.text
        assert 'sandbox allow-scripts allow-forms' in response.headers['Content-Security-Policy']
        assert 'allow-same-origin' not in response.text
