"""Terminal conversation continuation preserves provenance and never replays a parent."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from server import assistant_tools, native_tools
import native_worker as task_execution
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
        assert {r['name'] for r in assistant_tools.catalogue(raw)}=={
            'lumen_project_read','lumen_project_source_read','lumen_project_source_describe',
            'lumen_project_tasks','lumen_project_task_read','lumen_wait','lumen_conversation_read',
            'lumen_project_watch_read','lumen_project_watch_propose','lumen_project_watch_control',
        }
    history=client.get('/api/tasks/'+child['id']+'/history').json()
    assert history[0]['state']==terminal and history[0]['result']==partial
    replay=client.post('/api/tasks',json=dict(prompt=child['prompt'],parent_id=parent['id'],idempotency_key=child['idempotency_key']))
    assert replay.status_code==200 and replay.json()['id']==child['id']
    assert foreign.get('/api/tasks/'+child['id']+'/history').status_code==404
    contexts=[]
    def actual_context(task,context,check,progress):
        check();contexts.append(context);return 'A fresh answer'
    monkeypatch.setattr(native_tools,'run',actual_context)
    monkeypatch.setattr(task_execution,'respond',lambda task,context,check,progress:'{"action":"answer","text":"'+actual_context(task,context,check,progress)+'"}')
    task_execution.execute(child['id'])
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


@pytest.mark.parametrize('mode',['reference','copy','context_id'])
def test_three_turns_retain_explicit_sources_without_changing_saved_requests(isolated_database,monkeypatch,mode):
    client,user=account()
    note=client.post('/api/documents',json=dict(title='Original source',body='Measured amount 137',ai_allowed=True)).json()
    ref=dict(id=note['id'],kind='note',revision=1,mode=mode if mode!='context_id' else 'reference')
    contexts=[]
    monkeypatch.setattr(native_tools,'enabled',lambda task:True)
    def answer(task,context,check,progress):
        check()
        contexts.append(context)
        return 'Acknowledged'
    monkeypatch.setattr(native_tools,'run',answer)
    parent=None
    for index in range(3):
        body=dict(prompt='Read the selected source' if index==0 else 'Compare with the original source',idempotency_key=str(uuid4()))
        if parent:
            body['parent_id']=parent['id']
        if index==0:
            body.update({'context_ids':[note['id']]} if mode=='context_id' else {'attachments':[ref]})
        response=client.post('/api/tasks',json=body)
        assert response.status_code==200,response.text
        parent=response.json()
        task_execution.execute(parent['id'])
        assert client.get('/api/tasks/'+parent['id']).json()['state']=='completed'
        assert (note['id'] if mode=='reference' else 'Measured amount 137') in contexts[-1]
        if index:
            with connection(user['id']) as db:
                saved=db.execute('SELECT attachments,context_ids FROM tasks WHERE id=%s',(parent['id'],)).fetchone()
            assert saved['attachments']==[] and saved['context_ids']==[]


def test_prior_unread_reference_is_rechecked_before_followup_model(isolated_database,monkeypatch):
    client,_=account()
    note=client.post('/api/documents',json=dict(title='Restricted source',body='Private source',ai_allowed=True)).json()
    called=[]
    monkeypatch.setattr(native_tools,'enabled',lambda task:True)
    monkeypatch.setattr(native_tools,'run',lambda *args:called.append(True) or 'Acknowledged without reading')
    parent=client.post('/api/tasks',json=dict(prompt='Keep this source',attachments=[dict(id=note['id'],kind='note',revision=1,mode='reference')],idempotency_key=str(uuid4()))).json()
    task_execution.execute(parent['id'])
    assert len(called)==1
    client.patch('/api/documents/'+note['id'],json=dict(revision=1,title=note['title'],body=note['body'],ai_allowed=False)).raise_for_status()
    child=client.post('/api/tasks',json=dict(prompt='Read it now',parent_id=parent['id'],idempotency_key=str(uuid4()))).json()
    task_execution.execute(child['id'])
    assert client.get('/api/tasks/'+child['id']).json()['state']=='failed'
    assert len(called)==1


def test_web_mobile_desktop_followups_share_sources_and_mobile_grants_remain_live(isolated_database,monkeypatch):
    from fastapi.testclient import TestClient
    from server.app import app
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    owner,user,mobile,phone=paired_mobile()
    grants(owner,phone,['tasks','notes'])
    device=owner.post('/api/devices',json=dict(name='Source continuation',capabilities=['tasks','notes','memory'])).json()
    desktop=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    note=owner.post('/api/documents',json=dict(title='Shared source',body='Synthetic source',ai_allowed=True)).json()
    seen=[]
    monkeypatch.setattr(native_tools,'enabled',lambda task:True)
    def answer(task,context,check,progress):
        check()
        assert assistant_tools.execute(task,'lumen_notes_read',{'id':note['id']},uuid4(),check)['body']=='Synthetic source'
        seen.append(context)
        return 'Acknowledged'
    monkeypatch.setattr(native_tools,'run',answer)
    parent=None
    for index,(client,path) in enumerate([(owner,'/api/tasks'),(mobile,'/api/tasks'),(desktop,'/bridge/tasks')]):
        body=dict(prompt='Use the source',idempotency_key=str(uuid4()))
        if parent:
            body['parent_id']=parent['id']
        if not index:
            body['attachments']=[dict(id=note['id'],kind='note',revision=1,mode='reference')]
        response=client.post(path,json=body)
        assert response.status_code==200,response.text
        parent=response.json()
        task_execution.execute(parent['id'])
        assert owner.get('/api/tasks/'+parent['id']).json()['state']=='completed'
        assert note['id'] in seen[-1]
    grants(owner,phone,['tasks'])
    response=mobile.post('/api/tasks',json=dict(prompt='Use the source again',parent_id=parent['id'],idempotency_key=str(uuid4())))
    assert response.status_code==200,response.text
    task_execution.execute(response.json()['id'])
    assert owner.get('/api/tasks/'+response.json()['id']).json()['state']=='failed'
    assert len(seen)==3


def test_explicit_source_refresh_keeps_conversation_without_rewriting_history(isolated_database,monkeypatch):
    owner,_=account()
    note=owner.post('/api/documents',json=dict(title='Versioned source',body='Before',ai_allowed=True)).json()
    seen=[]
    monkeypatch.setattr(native_tools,'enabled',lambda task:True)
    def answer(task,context,check,progress):
        check()
        seen.append(task['attachments'])
        return 'Acknowledged'
    monkeypatch.setattr(native_tools,'run',answer)
    ref=dict(id=note['id'],kind='note',revision=1,mode='reference')
    parent=owner.post('/api/tasks',json=dict(prompt='Keep the reference',attachments=[ref],idempotency_key=str(uuid4()))).json()
    task_execution.execute(parent['id'])
    owner.patch('/api/documents/'+note['id'],json=dict(revision=1,title=note['title'],body='After',ai_allowed=True)).raise_for_status()
    child=owner.post('/api/tasks',json=dict(prompt='Use this updated reference',parent_id=parent['id'],attachments=[{**ref,'revision':2}],idempotency_key=str(uuid4()))).json()
    task_execution.execute(child['id'])
    saved=owner.get('/api/tasks/'+child['id']).json()
    assert saved['state']=='completed' and saved['conversation_id']==parent['conversation_id']
    assert len(seen)==2 and seen[1][0]['revision']==2
    assert owner.get('/api/tasks/'+parent['id']).json()['attachments'][0]['revision']==1
    followup=owner.post('/api/tasks',json=dict(prompt='Continue with that source',parent_id=child['id'],idempotency_key=str(uuid4()))).json()
    task_execution.execute(followup['id'])
    assert owner.get('/api/tasks/'+followup['id']).json()['state']=='completed'
    assert len(seen)==3 and seen[2][0]['revision']==2
