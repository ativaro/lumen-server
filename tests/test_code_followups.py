import ast
from pathlib import Path
from uuid import uuid4
from server import code_native_turns, code_runtime_api, code_runtime_client, engine
from server.db import connection
from test_auth import account


def prepared(monkeypatch):
    client,user=account()
    monkeypatch.setattr(engine,'load_config',lambda *a:{'model':'synthetic/test','provider':'synthetic'})
    monkeypatch.setattr(engine,'models',lambda **kw:[{'id':'synthetic/test','name':'Test'},{'id':'synthetic/alternative','name':'Alternative'}])
    entry=client.post('/api/code-library',json={'kind':'code','title':'Queued code'}).json()
    monkeypatch.setattr(code_runtime_api,'runtime',lambda *a,**k:{'head':'a'*40})
    monkeypatch.setattr(code_native_turns,'runtime',lambda *a,**k:{'id':'ses_test'})
    monkeypatch.setattr(code_runtime_client,'request',lambda *a,**k:{'id':'ses_test'})
    base='/api/code-library/'+entry['id']+'/runtime'
    assert client.post(base+'/create',json={'entry_revision':1}).status_code==200
    return client,user,entry,base


def test_followups_are_durable_ordered_idempotent_and_cancel_together(isolated_database,monkeypatch):
    client,user,entry,base=prepared(monkeypatch)
    bodies=[dict(entry_revision=1,prompt=text,mode='build',session_id='ses_test',idempotency_key=str(uuid4())) for text in ('Build it','Also cover empty input','Use the existing style')]
    tasks=[]
    for body in bodies:
        reply=client.post(base+'/turns',json=body)
        assert reply.status_code==200,reply.text
        tasks.append(reply.json()['id'])
    assert client.post(base+'/turns',json=bodies[1]).json()['id']==tasks[1]
    tree=ast.parse((Path(__file__).parents[1]/'server/worker.py').read_text())
    query=ast.literal_eval(next(n.value for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='PENDING_TASKS' for t in n.targets)))
    with connection(user['id']) as db:
        assert [str(row['task_id']) for row in db.execute(query).fetchall()]==tasks[:1]
        db.execute('UPDATE outbox SET queued=true WHERE task_id=%s',(tasks[0],))
        db.execute("UPDATE tasks SET state='running' WHERE id=%s",(tasks[0],))
        assert db.execute(query).fetchall()==[]
    rows=client.get(base+'/turns').json()['items']
    assert {row['prompt'] for row in rows}=={body['prompt'] for body in bodies}
    assert client.post(base+'/turns',json=bodies[0]|{'mode':'plan','idempotency_key':str(uuid4())}).status_code==409
    assert client.post(base+'/turns',json=bodies[0]|{'session_id':'ses_else','idempotency_key':str(uuid4())}).status_code==409
    assert client.post(base+'/turns/stop',json={'session_id':'ses_test'}).json()['cancelled']==3
    assert {row['state'] for row in client.get(base+'/turns').json()['items']}=={'cancelled'}


def test_followup_limit_and_foreign_user(isolated_database,monkeypatch):
    client,user,entry,base=prepared(monkeypatch)
    other,_=account()
    body=dict(entry_revision=1,prompt='A bounded correction',mode='build',session_id='ses_test')
    assert other.post(base+'/turns',json=body|{'idempotency_key':str(uuid4())}).status_code in (403,404)
    for _ in range(8):assert client.post(base+'/turns',json=body|{'idempotency_key':str(uuid4())}).status_code==200
    assert client.post(base+'/turns',json=body|{'idempotency_key':str(uuid4())}).status_code==409


def test_model_is_bound_per_submission_and_foreign_provider_is_rejected(isolated_database,monkeypatch):
    client,user,entry,base=prepared(monkeypatch)
    body=dict(entry_revision=1,prompt='Use the selected model',mode='build',session_id='ses_test',model='synthetic/alternative',idempotency_key=str(uuid4()))
    response=client.post(base+'/turns',json=body)
    assert response.status_code==200,response.text
    with connection(user['id']) as db:
        assert db.execute('SELECT model FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()['model']=='synthetic/alternative'
    monkeypatch.setattr(engine,'load_config',lambda *a:{'model':'synthetic/test','provider':'synthetic'})
    assert client.post(base+'/turns',json=body).json()['id']==response.json()['id']
    assert client.post(base+'/turns',json=body|{'model':'other/model','idempotency_key':str(uuid4())}).status_code==400
    models=client.get(base+'/models').json()
    assert models['selected']=='synthetic/test'
    assert {v['id'] for v in models['items']}=={'synthetic/test','synthetic/alternative'}


def test_parallel_project_count_is_bounded(isolated_database,monkeypatch):
    client,user,entry,base=prepared(monkeypatch)
    for number in range(5):
        if number:
            entry=client.post('/api/code-library',json={'kind':'code','title':str(number)}).json()
            base='/api/code-library/'+entry['id']+'/runtime'
            client.post(base+'/create',json={'entry_revision':1})
        response=client.post(base+'/turns',json=dict(entry_revision=1,prompt='Independent work',mode='build',session_id='ses_test',idempotency_key=str(uuid4())))
        assert response.status_code==(200 if number<4 else 409),response.text


def test_configured_model_supplies_provider_when_optional_field_is_absent(isolated_database,monkeypatch):
    client,user,entry,base=prepared(monkeypatch)
    monkeypatch.setattr(engine,'load_config',lambda *a:{'model':'synthetic/test'})
    response=client.post(base+'/turns',json=dict(entry_revision=1,prompt='Continue',mode='build',session_id='ses_test',idempotency_key=str(uuid4())))
    assert response.status_code==200,response.text
    assert client.get(base+'/models').json()['provider']=='synthetic'
