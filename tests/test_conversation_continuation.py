"""Terminal conversation continuation preserves provenance and never replays a parent."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from server import assistant_tools, native_tools, worker
from server.db import connection
from test_auth import account


@pytest.mark.parametrize('terminal',['completed','failed','cancelled','interrupted'])
@pytest.mark.parametrize('project',[False,True])
def test_terminal_parent_keeps_history_scope_idempotency_and_single_child(isolated_database,monkeypatch,terminal,project):
    if project:
        from test_project_chat import setup,start
        client,user,scope,_=setup();parent=start(client,scope).json()['task']
    else:
        client,user=account();scope=None
        parent=client.post('/api/tasks',json=dict(prompt='Original terminal question',idempotency_key=str(uuid4()))).json()
    foreign,_=account();partial='Actual retained partial answer 日本語'
    with connection() as db:
        db.execute('UPDATE tasks SET state=%s,result=%s,error=%s WHERE id=%s',
                   ('running' if terminal=='cancelled' else terminal,partial,'Synthetic failure' if terminal=='failed' else '',parent['id']))
    if terminal=='cancelled':
        assert client.post('/api/tasks/'+parent['id']+'/cancel',json={}).status_code==200
    assert foreign.post('/api/tasks',json=dict(prompt='Foreign followup',parent_id=parent['id'],idempotency_key=str(uuid4()))).status_code==404
    def send(_):
        return client.post('/api/tasks',json=dict(prompt='Continue after terminal state',parent_id=parent['id'],idempotency_key=str(uuid4())))
    with ThreadPoolExecutor(max_workers=2) as pool:responses=list(pool.map(send,range(2)))
    assert sorted(r.status_code for r in responses)==[200,409]
    child=next(r.json() for r in responses if r.status_code==200)
    assert child['conversation_id']==parent['conversation_id'] and child['parent_id']==parent['id']
    if project:
        assert child['project_context']['id']==scope['id']
        with connection() as db:raw=db.execute('SELECT * FROM tasks WHERE id=%s',(child['id'],)).fetchone()
        assert {r['name'] for r in assistant_tools.catalogue(raw)}=={'lumen_project_read','lumen_project_source_read'}
    history=client.get('/api/tasks/'+child['id']+'/history').json()
    assert history[0]['state']==terminal and history[0]['result']==partial
    replay=client.post('/api/tasks',json=dict(prompt=child['prompt'],parent_id=parent['id'],idempotency_key=child['idempotency_key']))
    assert replay.status_code==200 and replay.json()['id']==child['id']
    assert foreign.get('/api/tasks/'+child['id']+'/history').status_code==404
    contexts=[]
    def actual_context(task,context,check,progress):
        check();contexts.append(context);return 'A fresh answer'
    monkeypatch.setattr(native_tools,'run',actual_context)
    monkeypatch.setattr(worker,'respond',lambda task,context,check,progress:'{"action":"answer","text":"'+actual_context(task,context,check,progress)+'"}')
    worker.execute(child['id'])
    assert client.get('/api/tasks/'+child['id']).json()['state']=='completed'
    assert len(contexts)==1 and parent['prompt'] in contexts[0] and partial in contexts[0]
    saved=client.get('/api/tasks/'+parent['id']).json()
    assert saved['state']==terminal and saved['result']==partial,'Continuation must not rerun or overwrite the parent'


@pytest.mark.parametrize('active',['queued','running','waiting_approval','paused'])
def test_active_parent_still_rejects_continuation(isolated_database,active):
    client,_=account();parent=client.post('/api/tasks',json=dict(prompt='Still active',idempotency_key=str(uuid4()))).json()
    with connection() as db:db.execute('UPDATE tasks SET state=%s WHERE id=%s',(active,parent['id']))
    result=client.post('/api/tasks',json=dict(prompt='Premature child',parent_id=parent['id'],idempotency_key=str(uuid4())))
    assert result.status_code==409
    with connection() as db:assert not db.execute('SELECT 1 FROM tasks WHERE parent_id=%s',(parent['id'],)).fetchone()


def test_terminal_nonassistant_parent_is_not_a_conversation(isolated_database):
    client,_=account();parent=client.post('/api/tasks',json=dict(kind='summary',prompt='Summary',idempotency_key=str(uuid4()))).json()
    with connection() as db:db.execute("UPDATE tasks SET state='failed' WHERE id=%s",(parent['id'],))
    assert client.post('/api/tasks',json=dict(prompt='Not a conversation',parent_id=parent['id'],idempotency_key=str(uuid4()))).status_code==409
