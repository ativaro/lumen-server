"""A paired Desktop contributes only a new, authorized statement to the shared learner."""
from uuid import uuid4
import json
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
import native_worker
from test_auth import account
from test_memory_learner import submit


@pytest.fixture
def paired(isolated_database):
    owner,user=account()
    device=owner.post('/api/devices',json=dict(name='Synthetic learning Desktop',capabilities=['tasks','memory'])).json()
    client=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    return owner,user,device,client


def enable(owner,**values):
    current=owner.get('/api/memory/preferences').json()
    response=owner.put('/api/memory/preferences',json=dict(current,enabled=True,learn=True,**values))
    response.raise_for_status()
    return response.json()


def event(settings,**values):
    return dict(event_id=str(uuid4()),text='Please keep answers concise.',preferences_revision=settings['revision'],**values)


def test_intake_consent_idempotency_bounds_and_account_isolation(paired):
    owner,user,device,client=paired
    denied=client.post('/bridge/memory-learning',json=event(dict(revision=0)))
    assert denied.status_code==409
    settings=enable(owner)
    body=event(settings)
    response=client.post('/bridge/memory-learning',json=body)
    assert response.status_code==200,response.text
    receipt=response.json()
    assert receipt['state']=='queued' and receipt['saved']==receipt['pending']==0
    with connection() as db: assert db.execute('SELECT asked FROM tasks WHERE id=%s',(receipt['task_id'],)).fetchone()['asked'] is False  # the learning pass is Lumen's own
    assert client.post('/bridge/memory-learning',json=body).json()==receipt
    assert client.post('/bridge/memory-learning',json=dict(body,text='Changed')).status_code==409
    assert client.post('/bridge/memory-learning',json=dict(body,event_id=str(uuid4()),text=' ')).status_code==422
    assert client.post('/bridge/memory-learning',json=dict(body,event_id=str(uuid4()),candidates=[])).status_code==422
    assert client.post('/bridge/memory-learning',json=dict(body,event_id=str(uuid4()),text='x'*6001)).status_code==422
    assert owner.get('/api/memory/learning-status').json()['state']=='queued'
    assert owner.post('/api/tasks',json=dict(prompt='No ordinary execution',kind='memory_learning',idempotency_key=str(uuid4()))).status_code==422
    assert owner.get('/api/tasks').json()==[]
    other,_=account()
    stranger=other.post('/api/devices',json=dict(name='Other',capabilities=['tasks','memory'])).json()
    assert TestClient(app,headers={'Authorization':'Bearer '+stranger['token']}).get('/bridge/memory-learning/'+receipt['task_id']).status_code==404
    owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=['memory'],protocol=1)).raise_for_status()
    assert client.post('/bridge/memory-learning',json=event(settings)).status_code==403
    assert client.get('/bridge/memory-learning/'+receipt['task_id']).status_code==403


def test_durable_queue_calls_only_private_learner_then_shared_recall(paired,monkeypatch):
    import native_worker as worker
    owner,user,device,client=paired
    settings=enable(owner,automatic=True)
    with connection() as db:
        db.execute('UPDATE memory_preferences SET automatic=true WHERE user_id=%s',(user['id'],))
    body=event(settings,previous_answer=dict(id='synthetic-answer',answer='An earlier authorized answer.'))
    response=client.post('/bridge/memory-learning',json=body);response.raise_for_status()
    task_id=response.json()['task_id']
    with connection() as db:
        native_worker.apply_schema(db)
    for _ in range(2):native_worker.dispatch()
    with connection() as db:
        jobs=db.execute('SELECT task_name,args,lock FROM procrastinate_jobs').fetchall()
        assert len(jobs)==1 and jobs[0]['task_name']=='lumen.memory.learn'
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(task_id,)).fetchone()
        assert not task['tools_enabled'] and task['service_refs']==task['attachments']==[]
    monkeypatch.setattr(worker,'respond',lambda *a:pytest.fail('Statement must never execute as a user instruction'))
    worker.execute(task_id)
    calls=[]
    def respond(task,context,check):
        check();calls.append(task)
        assert task['_memory_learning']
        from test_native_tools import rpc
        context=rpc(task['_native'],'tools/call',dict(name='lumen_memory_learning_context',arguments={}),10).json()['result']
        assert json.loads(context['content'][0]['text'])['previous_answer']['answer']=='An earlier authorized answer.'
        return submit(task,[dict(title='Answer length',text='Keep answers concise.',evidence='keep answers concise',kind='preference',scope='global')])
    monkeypatch.setattr(native_worker,'respond',respond)
    worker.memory_learn(task_id);worker.memory_learn(task_id)
    assert len(calls)==1
    status=client.get('/bridge/memory-learning/'+task_id).json()
    assert status['state']=='completed' and status['saved']==0 and status['pending']==1
    context=client.get('/bridge/memories/context',params={'q':'Answer length'}).json()
    assert context['preferences']==dict(settings,automatic=False) and context['items']==[]
    proposal,=owner.get('/api/memory/review').json()['proposals']
    assert proposal['task_id']==task_id
    owner.post('/api/proposals/'+proposal['id']+'/approve',json={}).raise_for_status()
    assert client.get('/bridge/memory-learning/'+task_id).json()['saved']==1
    memory=owner.get('/api/documents',params={'kind':'memory'}).json()[0]
    assert client.get('/bridge/memories/context',params={'q':'Answer length'}).json()['items'][0]['id']==memory['id']
    assert memory['memory_meta']['automatic']


@pytest.mark.parametrize('change',['consent','capabilities','revoked'])
def test_waiting_or_running_event_cannot_outlive_authority(paired,monkeypatch,change):
    import native_worker as worker
    owner,user,device,client=paired
    settings=enable(owner,automatic=True)
    receipts=[client.post('/bridge/memory-learning',json=event(settings)).json() for _ in range(2)]
    def revoke():
        if change=='consent':
            changed=owner.put('/api/memory/preferences',json=dict(settings,learn=False)).json()
            owner.put('/api/memory/preferences',json=dict(changed,learn=True)).raise_for_status()
        elif change=='capabilities':
            for caps in (['tasks'],['tasks','memory']):owner.put('/api/devices/'+device['id']+'/permissions',json=dict(capabilities=caps,protocol=1)).raise_for_status()
        else:owner.delete('/api/devices/'+device['id']).raise_for_status()
    def respond(task,context,check):
        revoke();check()
        return submit(task,[])
    monkeypatch.setattr(native_worker,'respond',respond)
    worker.memory_learn(receipts[0]['task_id'])
    monkeypatch.setattr(native_worker,'respond',lambda *a:pytest.fail('Old queued statement replayed after authority changed'))
    worker.memory_learn(receipts[1]['task_id'])
    with connection() as db:
        assert [r['memory_learning'] for r in db.execute('SELECT memory_learning FROM tasks ORDER BY created').fetchall()]==['failed','skipped']
    assert owner.get('/api/documents',params={'kind':'memory'}).json()==[]


def test_mobile_learning_still_checks_current_session_and_memory_scope(isolated_database,monkeypatch):
    from test_mobile_scopes import paired_mobile
    from test_memory_learner import completed
    from native_worker import learn
    owner,user,mobile,device_id=paired_mobile()
    enable(owner,automatic=True)
    task=completed(mobile,user,'Prefer concise answers.')
    calls=[]
    monkeypatch.setattr(native_worker,'respond',lambda task,*a:(calls.append(task),submit(task,[]))[-1])
    learn(task)
    assert len(calls)==1
    pending=completed(mobile,user,'Prefer concise answers.')
    with connection() as db:db.execute('DELETE FROM sessions WHERE device_id=%s',(device_id,))
    learn(pending)
    assert len(calls)==1
