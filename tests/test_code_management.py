"""Private API archive intents must not mutate or stop active work."""
import json
from uuid import uuid4
import pytest
from test_auth import account
from test_code_library import make
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def payload(entry,**changes):
    return {**{k:entry[k] for k in ('kind','title','description','definition','project_id','revision')},**changes}


def legacy_code_task(client,entry):
    # Preserve archive/handoff contracts for historical pre-coding assistant tasks.
    response=client.post('/api/tasks',json={'prompt':'Historical Code conversation','idempotency_key':'code:'+entry['id']+':'+uuid4().hex})
    assert response.status_code==200,response.text
    task=response.json()
    with connection() as db:db.execute('UPDATE code_library SET last_task=%s WHERE id=%s',(task['id'],entry['id']))
    return task


@pytest.mark.parametrize('kind',['app','tool','code'])
def test_archive_checks_all_entry_tasks_before_any_write(kind):
    client,user=account();entry=make(client,kind);base='/api/code-library/'+entry['id']
    first=legacy_code_task(client,entry) if kind=='code' else client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    last=legacy_code_task(client,entry) if kind=='code' else client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(last['id'],))
    before=client.get(base).json()
    with connection() as db:outbox=db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']
    result=client.put(base,json=payload(before,archived=True,title='Do not save',project_id=str(uuid4())))
    assert result.status_code==409,result.text
    assert 'zuerst beenden' in result.text
    assert client.get(base).json()==before
    if kind=='app':
        result=client.put(base,json=payload(before,archived=True,definition={**before['definition'],'html':'<html>Do not remember</html>'}))
        assert result.status_code==409,result.text
        with connection() as db:assert db.execute('SELECT count(*) AS n FROM code_app_assets WHERE entry_id=%s',(entry['id'],)).fetchone()['n']==0
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==outbox
    assert client.get('/api/tasks/'+first['id']).json()['state']=='queued'
    other,_=account()
    assert other.put(base,json=payload(before,archived=True)).status_code==404


def test_archive_checks_bound_routine_tasks_without_disabling_it():
    client,user=account()
    routine=client.post('/api/routines',json={'name':'Private clock','kind':'assistant','prompt':'Read'}).json()
    entry=make(client,'automation',definition={'routine_id':routine['id']});base='/api/code-library/'+entry['id']
    client.patch('/api/routines/'+routine['id'],json={'revision':routine['revision'],'enabled':True})
    task=client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    before=client.get('/api/routines').json()
    result=client.put(base,json=payload(entry,archived=True))
    assert result.status_code==409,result.text
    assert client.get('/api/routines').json()==before
    assert client.get('/api/tasks/'+task['id']).json()['state']=='queued'
    assert not client.get(base).json()['archived']


def test_archive_checks_running_blocks_and_tasks_of_paused_blocks():
    client,user=account()
    nodes=[dict(id=uuid4().hex,kind=k,title=k,config=c) for k,c in [('manual',''),('ai','Read')]]
    entry=make(client,'automation',definition={'flow':json.dumps(dict(version=2,nodes=nodes))})
    base='/api/code-library/'+entry['id'];runs=base+'/block-runs'
    run=client.post(runs,json={'revision':entry['revision'],'input':'Synthetic','testing':True,'idempotency_key':uuid4().hex}).json()
    assert client.put(base,json=payload(entry,archived=True)).status_code==409
    for action in ('next','next','pause'):
        response=client.post(runs+'/'+run['id'],json={'revision':run['revision'],'action':action})
        assert response.status_code==200,response.text
        run=response.json()
    assert run['state']=='paused'
    task=run['value']['steps'][1]['task_id'];assert task
    assert client.put(base,json=payload(entry,archived=True)).status_code==409
    assert client.get(runs).json()[0]==run
    assert client.get('/api/tasks/'+task).json()['state']=='queued'
    with connection() as db:db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s",(task,))
    archived=client.put(base,json=payload(entry,archived=True));assert archived.status_code==200,archived.text
    restored=client.put(base,json=payload(archived.json(),archived=False))
    assert restored.status_code==200,restored.text
    assert client.get(runs).json()[0]['state']=='paused'


@pytest.mark.parametrize('prefix',['code','app-change','block-proposal','tool-test'])
@pytest.mark.parametrize('state',['device_running','pause_requested','waiting_device','waiting_approval'])
def test_archive_covers_auxiliary_tasks_and_device_states(prefix,state):
    client,user=account();entry=make(client);base='/api/code-library/'+entry['id']
    task=client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    with connection() as db:
        db.execute('UPDATE tasks SET idempotency_key=%s,state=%s WHERE id=%s',(prefix+':'+entry['id']+':fixture',state,task['id']))
        db.execute('UPDATE code_library SET last_task=NULL WHERE id=%s',(entry['id'],))
    assert client.put(base,json=payload(entry,archived=True)).status_code==409
    assert client.get('/api/tasks/'+task['id']).json()['state']==state


def test_rerun_lineage_is_guarded_and_archived_entry_cannot_start_again():
    client,user=account();entry=make(client);base='/api/code-library/'+entry['id']
    task=client.post(base+'/runs',json={'idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    run=client.post('/api/tasks/'+task['id']+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())})
    assert run.status_code==200,run.text
    assert client.put(base,json=payload(entry,archived=True)).status_code==409
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(run.json()['id'],))
    archived=client.put(base,json=payload(entry,archived=True));assert archived.status_code==200
    with connection() as db:before=db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']
    denied=client.post('/api/tasks/'+run.json()['id']+'/rerun',json={'revision':run.json()['revision'],'request_id':str(uuid4())})
    assert denied.status_code==409,denied.text
    assert 'Papierkorb' in denied.text
    with connection() as db:assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==before


def test_rebind_archive_checks_old_and_proposed_routine_and_prevents_enable():
    client,user=account()
    old=client.post('/api/routines',json={'name':'A','kind':'assistant','prompt':'A'}).json()
    new=client.post('/api/routines',json={'name':'B','kind':'assistant','prompt':'B'}).json()
    entry=make(client,'automation',definition={'routine_id':old['id']});base='/api/code-library/'+entry['id']
    second=make(client,'automation',definition={'routine_id':new['id']})
    task=client.post('/api/code-library/'+second['id']+'/runs',json={'idempotency_key':uuid4().hex}).json()
    result=client.put(base,json=payload(entry,definition={'routine_id':new['id']},archived=True))
    assert result.status_code==409,result.text
    assert client.get(base).json()['definition']==entry['definition']
    client.post('/api/tasks/'+task['id']+'/cancel').raise_for_status()
    archived=client.put(base,json=payload(entry,definition={'routine_id':new['id']},archived=True))
    assert archived.status_code==200,archived.text
    revision=next(r['revision'] for r in client.get('/api/routines').json() if r['id']==new['id'])
    assert client.patch('/api/routines/'+new['id'],json={'revision':revision,'enabled':True}).status_code==409


def test_generic_task_rerun_remains_available_and_archive_requires_csrf():
    client,user=account()
    task=client.post('/api/tasks',json={'prompt':'Synthetic generic task','idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    response=client.post('/api/tasks/'+task['id']+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())})
    assert response.status_code==200,response.text
    entry=make(client);csrf=client.headers.pop('X-Lumen-CSRF')
    assert client.put('/api/code-library/'+entry['id'],json=payload(entry,archived=True)).status_code==403
    client.headers['X-Lumen-CSRF']=csrf
    assert not client.get('/api/code-library/'+entry['id']).json()['archived']


def test_tool_source_is_provenance_and_does_not_own_original_reruns():
    client,user=account()
    task=client.post('/api/tasks',json={'prompt':'Original conversation','idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
    entry=client.post('/api/code-library/from-task/'+task['id'],json={}).json()
    rerun=client.post('/api/tasks/'+task['id']+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())})
    assert rerun.status_code==200,rerun.text
    archived=client.put('/api/code-library/'+entry['id'],json=payload(entry,archived=True))
    assert archived.status_code==200,archived.text
    assert client.get('/api/tasks/'+rerun.json()['id']).json()['state']=='queued'
    client.post('/api/tasks/'+rerun.json()['id']+'/cancel').raise_for_status()
    replay=client.post('/api/tasks/'+task['id']+'/rerun',json={'revision':task['revision'],'request_id':str(uuid4())})
    assert replay.status_code==200,replay.text


def test_handoff_cannot_restart_archived_code_but_generic_chat_still_works():
    client,user=account();entry=make(client,'code');base='/api/code-library/'+entry['id']
    task=legacy_code_task(client,entry)
    with connection() as db:db.execute("UPDATE tasks SET state='completed',target='test-desktop' WHERE id=%s",(task['id'],))
    archived=client.put(base,json=payload(entry,archived=True));assert archived.status_code==200
    task=client.get('/api/tasks/'+task['id']).json()
    with connection() as db:before=db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']
    result=client.post('/api/tasks/'+task['id']+'/handoff',json={'revision':task['revision'],'target':'server','checkpoint':'Synthetic continuation','idempotency_key':uuid4().hex})
    assert result.status_code==409,result.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM handoffs WHERE task_id=%s',(task['id'],)).fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM outbox').fetchone()['n']==before
    assert client.get('/api/tasks/'+task['id']).json()==task
    generic=client.post('/api/tasks',json={'prompt':'Generic synthetic conversation','idempotency_key':uuid4().hex}).json()
    with connection() as db:db.execute("UPDATE tasks SET state='completed',target='test-desktop' WHERE id=%s",(generic['id'],))
    response=client.post('/api/tasks/'+generic['id']+'/handoff',json={'revision':generic['revision'],'target':'server','checkpoint':'Continue','idempotency_key':uuid4().hex})
    assert response.status_code==200,response.text
