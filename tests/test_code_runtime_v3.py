"""Server v3 uses real saved plans, checkpoints and result actions."""
import json
from uuid import uuid4
import pytest
from test_auth import account
from test_code_block_v3 import node,plan
from server.db import connection

pytestmark=pytest.mark.usefixtures('isolated_database')


def entry(client,value):
    response=client.post('/api/code-library',json={'kind':'automation','title':'Typed automation','definition':{'flow':json.dumps(value)}})
    assert response.status_code==200,response.text
    return response.json()


def start(client,item,testing=False):
    url='/api/code-library/'+item['id']+'/block-runs'
    body=dict(revision=item['revision'],testing=testing,idempotency_key=uuid4().hex)
    response=client.post(url,json=body);assert response.status_code==200,response.text
    return url,response.json(),body


def advance(client,url,run,action='next'):
    response=client.post(url+'/'+str(run['id']),json=dict(revision=run['revision'],action=action))
    assert response.status_code==200,response.text
    return response.json()


def test_v3_saved_roundtrip_and_empty_draft_is_never_persisted():
    client,user=account();value=plan({'kind':'message','text':'Body','sender':'sender@example.invalid','subject':'A','has_attachment':False},node('save_note','Typed note'))
    item=entry(client,value)
    assert json.loads(client.get('/api/code-library/'+item['id']).json()['definition']['flow'])==value
    assert item['definition'].keys()=={'flow'}
    empty={**value,'nodes':value['nodes'][:1]}
    response=client.post('/api/code-library',json={'kind':'automation','title':'Empty','definition':{'flow':json.dumps(empty)}})
    assert response.status_code==422,response.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM code_library').fetchone()['n']==1
        assert db.execute('SELECT count(*) AS n FROM routines').fetchone()['n']==0


def test_v3_note_test_live_replay_and_saved_typed_context():
    client,user=account();value=plan({'kind':'message','text':'Body from the message','sender':'sender@example.invalid','subject':'Review','has_attachment':True},node('save_note','Typed note'))
    item=entry(client,value)
    for testing in (True,False):
        url,run,body=start(client,item,testing)
        assert client.post(url,json=body).json()['id']==run['id']
        run=advance(client,url,run)
        assert run['value']['context']['sender']=='sender@example.invalid'
        assert run['value']['context']['has_attachment'] is True
        run=advance(client,url,run);assert run['state']=='completed'
        assert run['value']['executions']==2
        assert advance(client,url,run)['state']=='completed'
        with connection(user['id']) as db:
            docs=db.execute("SELECT title,body,ai_allowed FROM documents WHERE title='Typed note'").fetchall()
            assert len(docs)==(0 if testing else 1)
            if docs:assert docs[0]['body']=='Body from the message' and not docs[0]['ai_allowed']


def test_v3_unbound_source_fails_before_run_or_task_insert():
    client,user=account();item=entry(client,plan({'kind':'file','ref':None},node('ai','Summarize'),node('notify')))
    response=client.post('/api/code-library/'+item['id']+'/block-runs',json={'revision':1,'idempotency_key':uuid4().hex})
    assert response.status_code==422,response.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) AS n FROM code_block_runs').fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==0


def test_nested_paths_loops_effect_identity_history_and_archive_fence(monkeypatch):
    from server.code_block_v3 import flatten
    from server.worker import execute
    from test_code_management import payload
    client,user=account();repeat=node('for_each');ai=node('ai','Return the current line')
    repeat.update(steps=[ai,node('save_note','Per line')],end=node('end_each',repeat['id']))
    choice=node('choose');choice.update(cases=[dict(when={'all':[{'field':'sender','op':'contains','value':'example'},{'not':{'field':'has_attachment','op':'equals','value':True}}]},steps=[repeat])],otherwise=[node('save_note','Wrong path')])
    value=flatten([node('manual',{'kind':'message','sender':'sender@example.invalid','has_attachment':False,'text':'Line A\nLine B'}),choice,node('notify')])
    item=entry(client,value);url,run,_=start(client,item)
    monkeypatch.setattr('server.worker.respond',lambda task,*args,**kwargs:json.dumps({'text':json.loads(task['prompt'].split('\n',1)[1])['input']['text']}))
    tasks=[]
    for _ in range(30):
        run=advance(client,url,run)
        step=run['value']['steps'][run['cursor']] if run['state']!='completed' else None
        if step and step.get('task_id') and step['task_id'] not in tasks:tasks.append(step['task_id']);execute(step['task_id'])
        if run['state']=='completed':break
        assert run['state']=='running',run
    assert run['state']=='completed' and len(tasks)==2
    assert run['value']['text']=='Line A\nLine B'
    history=run['value']['loops'][repeat['id']]['history'];assert [h['steps'][0]['task_id'] for h in history]==tasks
    with connection(user['id']) as db:
        notes=db.execute("SELECT id,body FROM documents WHERE title='Per line' ORDER BY body").fetchall()
        assert len(notes)==2 and notes[0]['id']!=notes[1]['id']
        assert [n['body'] for n in notes]==['Line A','Line B']
        assert not db.execute("SELECT 1 FROM documents WHERE title='Wrong path'").fetchone()
    # The first loop child's reference was reset, but its entire namespace remains owned.
    first=client.get('/api/tasks/'+tasks[0]).json()
    response=client.post('/api/tasks/'+tasks[0]+'/rerun',json={'revision':first['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    assert client.put('/api/code-library/'+item['id'],json=payload(item,archived=True)).status_code==409
    assert client.post('/api/tasks/'+response.json()['id']+'/cancel',json={}).status_code==200
    assert client.put('/api/code-library/'+item['id'],json=payload(item,archived=True)).status_code==200
    assert client.post('/api/tasks/'+tasks[0]+'/rerun',json={'revision':first['revision'],'request_id':str(uuid4())}).status_code==409


def test_ai_check_typed_result_and_invalid_retry_preserves_execution_budget(monkeypatch):
    from server.worker import execute
    client,user=account();item=entry(client,plan({'kind':'text','text':'Text'},node('ai_check','Is it suitable?'),node('condition',{'field':'matched','op':'equals','value':True}),node('save_note','Matched')))
    url,run,_=start(client,item);run=advance(client,url,run);run=advance(client,url,run)
    task=run['value']['steps'][1]['task_id'];count=run['value']['executions']
    assert advance(client,url,run)['value']['executions']==count
    monkeypatch.setattr('server.worker.respond',lambda *args,**kwargs:'{"text":"No","matched":"false"}')
    execute(task);run=advance(client,url,client.get(url).json()[0]);assert run['state']=='failed'
    assert 'Ergebnisformat' in run['value']['steps'][1]['error']
    run=advance(client,url,run,'resume');run=advance(client,url,run)
    assert run['value']['executions']==count+1
    second=run['value']['steps'][1]['task_id'];assert task!=second
    monkeypatch.setattr('server.worker.respond',lambda *args,**kwargs:'{"text":"Suitable","matched":true}')
    execute(second);run=advance(client,url,run);run=advance(client,url,run);run=advance(client,url,run)
    assert run['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT body FROM documents WHERE title='Matched'").fetchone()['body']=='Suitable'


def test_delay_checkpoints_pause_resume_and_budget_survive_reopen():
    from datetime import datetime,timedelta,timezone
    from server.code_block_runtime import advance as transition
    from server.code_library import record
    client,user=account();item=entry(client,plan({'kind':'text','text':'Waited'},node('delay','30'),node('save_note','After waiting')))
    url,run,_=start(client,item);run=advance(client,url,run);run=advance(client,url,run)
    deadline=run['value']['steps'][1]['until'];assert run['cursor']==1 and run['value']['executions']==2
    run=advance(client,url,run,'pause');run=advance(client,url,run,'resume');run=advance(client,url,run)
    assert run['value']['steps'][1]['until']==deadline and run['value']['executions']==2
    with connection(user['id']) as db:
        saved=db.execute('SELECT * FROM code_block_runs WHERE id=%s FOR UPDATE',(run['id'],)).fetchone()
        run=transition(db,record(db,item['id'],True),saved,'next',user,datetime.fromtimestamp(deadline,timezone.utc)+timedelta(seconds=1))
    assert run['cursor']==2
    with connection(user['id']) as db:
        from psycopg.types.json import Jsonb
        value=run['value'];value['executions']=1000;db.execute('UPDATE code_block_runs SET value=%s WHERE id=%s',(Jsonb(value),run['id']))
    run=advance(client,url,run);assert run['state']=='failed' and run['value']['executions']==1000
    run=advance(client,url,run,'resume');run=advance(client,url,run);assert run['state']=='failed' and run['value']['executions']==1000
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='After waiting'").fetchone()


def test_source_revocation_blocks_ai_before_model_and_late_result(monkeypatch):
    from server.worker import execute
    client,user=account();document=client.post('/api/documents',json={'operation_id':str(uuid4()),'title':'Explicit','body':'Secret','ai_allowed':True}).json()
    ref={'kind':'note','id':document['id'],'revision':document['revision'],'mode':'reference'}
    item=entry(client,plan({'kind':'file','ref':ref},node('ai','Summarize'),node('save_note','Must not appear')))
    url,run,_=start(client,item);run=advance(client,url,run);run=advance(client,url,run);task=run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:db.execute('UPDATE documents SET ai_allowed=false,revision=revision+1 WHERE id=%s',(document['id'],))
    monkeypatch.setattr('server.worker.respond',lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('Revoked source reached model')))
    execute(task);assert client.get('/api/tasks/'+task).json()['state']=='failed'
    run=advance(client,url,run);assert run['state']=='failed'
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Must not appear'").fetchone()


def test_v3_project_revision_and_visible_notes_are_not_root_revision_zero():
    from test_projects import collection,create
    client,user=account();project=collection(client);create(client,project['id'],project['id'],'Existing root')
    ref={'project_id':project['id'],'revision':project['revision']}
    item=entry(client,plan({'kind':'project',**ref},node('project_note',ref),node('notify')))
    url,run,_=start(client,item);run=advance(client,url,run);run=advance(client,url,run);run=advance(client,url,run)
    assert run['state']=='completed',run
    current=client.get('/api/project-collections/'+project['id']).json()['project']
    assert current['revision']==project['revision']+1 and '[Lumen Automation ' in current['notes']
    assert client.get('/api/projects/'+project['id']).json()['project']['notes']==current['notes']
    assert client.post(url,json={'revision':item['revision'],'idempotency_key':uuid4().hex}).status_code==409


def test_v3_shared_project_output_cannot_publish_a_private_source():
    from test_projects import collection,create
    client,user=account();other,reader=account();project=collection(client);parent=create(client,project['id'],project['id'],'Target')
    document=client.post('/api/documents',json={'operation_id':str(uuid4()),'title':'Private','body':'Original','ai_allowed':True}).json()
    target={'project_id':project['id'],'parent_id':parent['id']}
    ref={'kind':'note','id':document['id'],'revision':document['revision'],'mode':'reference'}
    item=entry(client,plan({'kind':'file','ref':ref},node('create_task',target)))
    url,run,_=start(client,item);run=advance(client,url,run)
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],reader['id']))
    run=advance(client,url,run);assert run['state']=='failed'
    assert 'Projektmitglieder' in run['value']['steps'][1]['error']
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM project_items WHERE kind='manual'").fetchone()


def test_v3_rls_csrf_stale_cas_and_revision_fence():
    from test_code_management import payload
    client,user=account();other,_=account();item=entry(client,plan({'kind':'text','text':'Version one'},node('approval'),node('save_note','Bound')))
    url,run,_=start(client,item)
    assert other.get(url).status_code==404
    assert other.post(url+'/'+run['id'],json={'revision':1,'action':'next'}).status_code==404
    csrf=client.headers.pop('X-Lumen-CSRF');assert client.post(url+'/'+run['id'],json={'revision':1,'action':'next'}).status_code==403;client.headers['X-Lumen-CSRF']=csrf
    old=run;run=advance(client,url,run)
    assert client.post(url+'/'+run['id'],json={'revision':old['revision'],'action':'next'}).status_code==409
    assert client.put('/api/code-library/'+item['id'],json=payload(item,title='Edited')).status_code==200
    assert client.post(url+'/'+run['id'],json={'revision':run['revision'],'action':'next'}).status_code==409
    run=client.get(url).json()[0];assert run['state']=='paused'
    assert advance(client,url,run,'cancel')['state']=='cancelled'
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Bound'").fetchone()


def test_confirmation_is_explicit_and_wrong_control_never_changes_the_run():
    client,user=account();item=entry(client,plan({'kind':'text','text':'Approved body'},node('approval'),node('save_note','Approval')))
    url,run,_=start(client,item)
    response=client.post(url+'/'+run['id'],json={'revision':run['revision'],'action':'approve'})
    assert response.status_code==409
    assert client.get(url).json()[0]['revision']==run['revision']
    run=advance(client,url,run);run=advance(client,url,run);assert run['state']=='waiting_approval'
    from server.code_block_triggers import tick
    tick();assert client.get(url).json()[0]['state']=='waiting_approval'
    run=advance(client,url,run,'pause');run=advance(client,url,run,'resume');run=advance(client,url,run);assert run['state']=='waiting_approval'
    run=advance(client,url,run,'approve');run=advance(client,url,run);assert run['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT body FROM documents WHERE title='Approval'").fetchone()['body']=='Approved body'


def test_actual_execution_budget_allows_more_than_twenty_ai_steps(monkeypatch):
    from server.code_block_v3 import flatten
    from server.worker import execute
    client,user=account();repeat=node('for_each');repeat.update(steps=[node('ai','Echo')],end=node('end_each',repeat['id']))
    value=flatten([node('manual',{'kind':'text','text':'\n'.join(str(i) for i in range(20))}),repeat,*[node('ai','Echo') for _ in range(4)]])
    item=entry(client,value);url,run,_=start(client,item)
    monkeypatch.setattr('server.worker.respond',lambda task,*args,**kwargs:json.dumps({'text':json.loads(task['prompt'].split('\n',1)[1])['input']['text']}))
    children=set()
    for _ in range(150):
        run=advance(client,url,run)
        if run['state']=='completed':break
        assert run['state']=='running',run
        step=run['value']['steps'][run['cursor']]
        if step.get('task_id') and step['task_id'] not in children:children.add(step['task_id']);execute(step['task_id'])
    assert run['state']=='completed' and len(children)==24
    assert run['value']['executions']==46


@pytest.mark.parametrize('revoked',[True,False])
def test_rerun_child_lineage_rechecks_source_and_cancel_fence_before_model(monkeypatch,revoked):
    from server.worker import execute
    client,user=account();document=client.post('/api/documents',json={'title':'Explicit original','body':'Private original input','ai_allowed':True}).json()
    ref=dict(kind='note',id=document['id'],revision=document['revision'],mode='reference')
    item=entry(client,plan({'kind':'file','ref':ref},node('ai','Summarize'),node('notify')))
    url,run,_=start(client,item);run=advance(client,url,advance(client,url,run));child=run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result='{\"text\":\"Stored\"}' WHERE id=%s",(child,))
    if revoked:
        with connection(user['id']) as db:db.execute('UPDATE documents SET ai_allowed=false,revision=revision+1 WHERE id=%s',(document['id'],))
    else:advance(client,url,run,'cancel')
    old=client.get('/api/tasks/'+child).json();response=client.post('/api/tasks/'+child+'/rerun',json={'revision':old['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    rerun=response.json();calls=[]
    def respond(task,*args,**kwargs):calls.append(task['prompt']);return '{"text":"Should never run"}'
    monkeypatch.setattr('server.worker.respond',respond);execute(rerun['id'])
    assert not calls,'A generic rerun sent old block input to the model'
    assert client.get('/api/tasks/'+rerun['id']).json()['state']=='failed'
