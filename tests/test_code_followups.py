from uuid import uuid4
import pytest
import json
import service_keys as engine
from database import connection
from test_auth import account


@pytest.fixture(autouse=True)
def runtime(code_runtime):
    return code_runtime


def connect(user,**cfg):
    """The account's saved provider connection, as the native owner reads it."""
    with connection() as db:
        db.execute("INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s) ON CONFLICT(user_id) DO UPDATE SET config_cipher=EXCLUDED.config_cipher",
                   (user['id'],engine.cipher().encrypt(json.dumps(cfg).encode()).decode()))


def prepared(monkeypatch,**cfg):
    client,user=account()
    connect(user,**(cfg or {'model':'synthetic/test','provider':'synthetic','api_key':'synthetic-only-key'}))
    entry=client.post('/api/code-library',json={'kind':'code','title':'Queued code'}).json()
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
    from native_worker import pending_tasks
    query=pending_tasks()
    with connection(user['id']) as db:
        assert [str(row['task_id']) for row in db.execute(query).fetchall()]==tasks[:1]
        db.execute('UPDATE outbox SET queued=true WHERE task_id=%s',(tasks[0],))
        db.execute("UPDATE tasks SET state='running' WHERE id=%s",(tasks[0],))
        assert db.execute(query).fetchall()==[]
    rows=client.get(base+'/turns').json()['items']
    # The words of a turn that waits are shown from this list; those of the one at work stand in its conversation.
    assert [(row['state'],row['prompt']) for row in rows]==[('queued',bodies[2]['prompt']),('queued',bodies[1]['prompt']),('running','')]
    assert client.post(base+'/turns',json=bodies[0]|{'mode':'plan','idempotency_key':str(uuid4())}).status_code==409
    assert client.post(base+'/turns',json=bodies[0]|{'session_id':'ses_else','idempotency_key':str(uuid4())}).status_code==409
    held=uuid4()
    with connection() as db:  # A change one of them held for her.
        db.execute("""INSERT INTO acts(id,user_id,task_id,kind,area,title,why,step,asked,state) VALUES(%s,%s,%s,'tool','files','Änderung von Lumen','[]',
            '{"kind":"tool","tool":"lumen_drive_create_folder","arguments":{"name":"Ablage"}}',true,'proposed')""",(held,user['id'],tasks[0]))
    assert client.post(base+'/turns/stop',json={'session_id':'ses_test'}).json()['cancelled']==3
    assert {row['state'] for row in client.get(base+'/turns').json()['items']}=={'cancelled'}
    with connection() as db:
        assert db.execute('SELECT state FROM acts WHERE id=%s',(held,)).fetchone()['state']=='declined'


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
    assert client.post(base+'/turns',json=body).json()['id']==response.json()['id']
    assert client.post(base+'/turns',json=body|{'model':'other/model','idempotency_key':str(uuid4())}).status_code==400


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
    client,user,entry,base=prepared(monkeypatch,model='synthetic/test',api_key='synthetic-only-key')
    response=client.post(base+'/turns',json=dict(entry_revision=1,prompt='Continue',mode='build',session_id='ses_test',idempotency_key=str(uuid4())))
    assert response.status_code==200,response.text
    with connection(user['id']) as db:
        assert db.execute('SELECT model FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()['model']=='synthetic/test'
