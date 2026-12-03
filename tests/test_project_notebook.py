"""Real native project output, source boundary and result reuse contracts."""
from uuid import uuid4

from database import connection
from test_auth import account
from test_project_chat import setup, raw
from test_rust_api import auth, rust_server as rust_server


def test_output_persists_format_replays_and_selected_source_boundary(rust_server):
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']+'/questions'
    value={'request_id':str(uuid4()),'revision':project['revision'],'question':'Compare only the selected sources.',
           'project_chat':True,'purpose':'analysis','format':'comparison','length':'short',
           'selected_sources':True,'sources':[{'id':note['id'],'kind':'note','revision':note['revision']}]}
    empty=rust_server.post(path,headers=auth(owner),json={**value,'sources':[]})
    assert empty.status_code==422,empty.text
    first=rust_server.post(path,headers=auth(owner),json=value)
    assert first.status_code==200,first.text
    task=first.json()['task']
    assert task['project_context']['format']=='comparison'
    assert task['project_context']['length']=='short'
    replay=rust_server.post(path,headers=auth(owner),json=value)
    assert replay.status_code==200,replay.text
    assert replay.json()['task']['id']==task['id']
    with connection() as db:
        context=db.execute('SELECT metadata,sources,selected FROM project_chat_contexts WHERE task_id=%s',(task['id'],)).fetchone()
        assert context['selected'] is True and len(context['sources'])==1
        assert str(context['sources'][0]['id'])==note['id']
        assert context['metadata']['format']=='comparison'
        assert db.execute('SELECT count(*) AS n FROM outbox WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
    loaded=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner))
    assert loaded.status_code==200,loaded.text
    assert loaded.json()['project_context']['format']=='comparison'
    conflict=rust_server.post(path,headers=auth(owner),json={**value,'format':'report'})
    assert conflict.status_code==409,conflict.text
    assert raw(task['id'])['prompt']=='Compare only the selected sources.'
    scope_change=rust_server.post(path,headers=auth(owner),json={**value,'selected_sources':False,'sources':[]})
    assert scope_change.status_code==409,scope_change.text


def test_output_rejects_unknown_format_and_revoked_source_before_queueing(rust_server):
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']+'/questions'
    value={'request_id':str(uuid4()),'revision':project['revision'],'question':'Summarize.',
           'project_chat':True,'purpose':'analysis','format':'summary','selected_sources':True,
           'sources':[{'id':note['id'],'kind':'note','revision':note['revision']}]}
    for invalid in ({'format':'execute_shell'},{'length':'infinite'},{'purpose':'conversation'},{'format':'research'}):
        response=rust_server.post(path,headers=auth(owner),json={**value,**invalid})
        assert response.status_code==422,response.text
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
    denied=rust_server.post(path,headers=auth(owner),json=value)
    assert denied.status_code==403,denied.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0


def test_source_status_tracks_note_revision_and_hides_other_users(rust_server):
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']
    result=rust_server.post(path+'/questions',headers=auth(owner),json={'request_id':str(uuid4()),'revision':project['revision'],
        'question':'Summarize.','project_chat':True,'purpose':'analysis','format':'summary','sources':[{'id':note['id'],'kind':'note','revision':note['revision']}]})
    assert result.status_code==200,result.text
    task=result.json()['task']
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Source-grounded summary' WHERE id=%s",(task['id'],))
    status=path+'/conversations/'+task['id']+'/source-status'
    fresh=rust_server.get(status,headers=auth(owner))
    assert fresh.status_code==200,fresh.text
    assert {k:v for k,v in fresh.json().items() if k!='sources'}=={'changed':0,'unavailable':0,'added':0,'outdated':False}
    assert fresh.json()['sources']==[{'id':note['id'],'kind':'note','revision':note['revision']}]
    with connection() as db:
        db.execute("UPDATE documents SET body='A changed source.',revision=revision+1 WHERE id=%s",(note['id'],))
    changed=rust_server.get(status,headers=auth(owner))
    assert changed.status_code==200,changed.text
    assert changed.json()['changed']==1 and changed.json()['outdated']
    assert changed.json()['sources'][0]['revision']==note['revision']
    stale=rust_server.post(path+'/source-preview',headers=auth(owner),json=changed.json()['sources'][0])
    assert stale.status_code==409,stale.text
    other,_=account()
    denied=rust_server.get(status,headers=auth(other))
    assert denied.status_code in (403,404),denied.text
    assert 'A changed source.' not in denied.text


def test_result_task_create_has_notes_and_retry_is_idempotent(rust_server):
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']+'/tasks'
    value={'id':str(uuid4()),'title':'Clarify the missing evidence','notes':'Source: conversation and project link'}
    first=rust_server.post(path,headers=auth(owner),json=value)
    assert first.status_code==200,first.text
    assert first.json()['notes']==value['notes']
    second=rust_server.post(path,headers=auth(owner),json=value)
    assert second.status_code==200,second.text
    assert second.json()['id']==first.json()['id']
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_items WHERE id=%s',(value['id'],)).fetchone()['n']==1


def test_source_snapshot_is_available_to_the_bound_desktop_app(rust_server):
    from test_desktop_project_chat import environment
    owner,user,device,native,app,project,note=environment(('projects','tasks','notes','drive'))
    path='/api/project-collections/'+project['id']
    started=rust_server.post(path+'/questions',headers=auth(app),json={'request_id':str(uuid4()),'revision':project['revision'],
        'question':'Show the source boundary.','project_chat':True,'sources':[{'id':note['id'],'kind':'note','revision':note['revision']}]})
    assert started.status_code==200,started.text
    task=started.json()['task']
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Bound answer' WHERE id=%s",(task['id'],))
    status=rust_server.get(path+'/conversations/'+task['id']+'/source-status',headers=auth(app))
    assert status.status_code==200,status.text
    assert status.json()['sources']==[{'id':note['id'],'kind':'note','revision':note['revision']}]


def test_output_worker_uses_real_source_tools_and_keeps_internal_format_out_of_chat(rust_server,monkeypatch):
    import json
    from uuid import UUID
    from native_worker import execute
    owner,user,project,note=setup()
    question='Create a concise report from the selected note.'
    started=rust_server.post('/api/project-collections/'+project['id']+'/questions',headers=auth(owner),json={
        'request_id':str(uuid4()),'revision':project['revision'],'question':question,'project_chat':True,
        'purpose':'analysis','format':'report','length':'short','sources':[{'id':note['id'],'kind':'note','revision':note['revision']}]})
    assert started.status_code==200,started.text
    task=started.json()['task']
    answer={'format':'report','title':'Report','summary':'Measured value 37.','citations':[{'kind':'note','id':note['id'],'revision':note['revision'],'title':'Project decision'}],'content':{'facts':[{'label':'Recorded value','quote':'Measured value 37.','source':1}],'sections':[{'heading':'Evidence','text':'Measured value 37.','sources':[1]}]}}
    observed=[]
    def respond(task,context,*args):
        from test_taskexec_tools import call,value
        observed.append(context)
        value(call(task['_native'],'lumen_project_read',{'project_id':project['id']},2))
        value(call(task['_native'],'lumen_project_source_read',{'id':note['id'],'kind':'note','revision':note['revision']},3))
        from test_project_outputs import hand_in
        return hand_in(task,answer,4)
    monkeypatch.setattr('native_worker.respond',respond)
    execute(UUID(task['id']))
    completed=rust_server.get('/api/tasks/'+task['id'],headers=auth(owner))
    assert completed.status_code==200,completed.text
    assert completed.json()['state']=='completed',completed.text
    assert completed.json()['prompt']==question
    assert 'Measured value 37.' in completed.json()['result']
    assert len(observed)==1
    context=json.dumps(observed,ensure_ascii=False)
    assert 'lumen_output_submit' in context and 'exactly one JSON object' in context and 'permitted source snapshots' in context
    tools=owner.get('/api/tasks/'+task['id']+'/tools').json()
    assert [tool['name'] for tool in tools]==['lumen_project_read','lumen_project_source_read','lumen_output_submit']
