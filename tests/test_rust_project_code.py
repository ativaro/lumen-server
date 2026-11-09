"""Project to-dos delegate explicit actions to the existing Code task model."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import pytest
from server.db import connection
from test_auth import account
from test_projects import collection
from test_project_checklist import task,edit
from test_rust_api import rust_server as rust_server,auth
from test_rust_mcp_watch import peer as peer
from test_rust_mail_folders import imap_server as imap_server
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_document_read import reader as reader,ready as ready,environment as environment


def test_native_project_tool_action_preserves_code_receipts_and_separate_completion(rust_server):
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Compare','definition':{'prompt':'Compare the supplied evidence.'}})
    tool.raise_for_status();tool=tool.json()
    item=edit(owner,project,item,notes='Two actual offers',code_entry_id=tool['id'],code_revision=tool['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    expected=owner.get(path+'/preview');expected.raise_for_status()
    preview=rust_server.get(path+'/preview',headers=auth(owner))
    assert preview.status_code==200,preview.text
    assert preview.json()==expected.json()
    body={'revision':item['revision'],'request_id':str(uuid4())}
    started=rust_server.post(path,headers=auth(owner),json=body)
    assert started.status_code==200,started.text
    result=started.json();assert result['kind']=='task'
    run=result['run'];assert run['state']=='queued' and 'Two actual offers' in run['prompt']
    with ThreadPoolExecutor(max_workers=2) as pool:
        replays=list(pool.map(lambda _:rust_server.post(path,headers=auth(owner),json=body),range(2)))
    assert all(r.status_code==200 and r.json()['run']['id']==run['id'] for r in replays)
    replay=owner.post(path,json=body);replay.raise_for_status()
    assert replay.json()==result
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(run['id'],)).fetchone()['n']==1
        db.execute("UPDATE tasks SET state='completed',result='Compared.' WHERE id=%s",(run['id'],))
    current=rust_server.get(path,headers=auth(owner))
    assert current.status_code==200,current.text
    expected=owner.get(path).json()
    assert current.json()==expected
    assert owner.get(path.removesuffix('/action')).json()['done'] is False
    outsider,_=account()
    assert rust_server.get(path,headers=auth(outsider)).status_code==404
    changed=owner.put('/api/code-library/'+tool['id'],json={**{k:tool[k] for k in ('kind','title','description','revision','project_id')},'definition':{'prompt':'Changed action.'}})
    changed.raise_for_status()
    assert rust_server.get(path+'/preview',headers=auth(owner)).status_code==409
    assert rust_server.post(path,headers=auth(owner),json={**body,'request_id':str(uuid4())}).status_code==409


@pytest.mark.parametrize('kind',['desktop','mobile'])
def test_native_project_tool_keeps_original_device_grant(rust_server,kind):
    if kind=='desktop':
        from test_desktop_code_delegation import environment
        from test_desktop_app_scopes import app_client
        owner,user,device,native,_,_=environment(('projects','code','tasks','notifications'))
        client=app_client(native,user,device,'projects');device_id=device['id']
    else:
        from test_mobile_scopes import paired_mobile
        owner,user,client,device_id=paired_mobile()
        access='/api/devices/'+device_id+'/data-access'
        current=owner.get(access).json()
        owner.put(access,json={'areas':['projects','code','tasks','notifications'],'revision':current['revision']}).raise_for_status()
    project=collection(owner)['id'];item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Device tool','definition':{'prompt':'Use current device authority.'}}).json()
    item=edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    body={'revision':item['revision'],'request_id':str(uuid4())}
    response=rust_server.post(path,headers=auth(client),json=body)
    assert response.status_code==200,response.text
    run=response.json()['run']
    assert rust_server.post(path,headers=auth(client),json=body).json()['run']['id']==run['id']
    current=rust_server.get(path,headers=auth(client));assert current.status_code==200,current.text
    expected=client.get(path);expected.raise_for_status()
    assert current.json()==expected.json()
    with connection() as db:
        proof=db.execute('SELECT device_id FROM code_tool_tasks WHERE task_id=%s',(run['id'],)).fetchone()
        assert str(proof['device_id'])==device_id
    access='/api/devices/'+device_id+'/data-access';grant=owner.get(access).json()
    owner.put(access,json={'areas':['projects','tasks','notifications'],'revision':grant['revision']}).raise_for_status()
    assert rust_server.get(path,headers=auth(client)).status_code in (401,403)
    assert rust_server.post(path,headers=auth(client),json=body).status_code in (401,403)
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==1


def test_native_project_flow_requires_approval_and_does_not_complete_the_todo(rust_server):
    from test_code_blocks import make
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    flow=make(owner,[('manual',''),('approval',''),('notify','')])
    item=edit(owner,project,item,notes='Review this result.',code_entry_id=flow['id'],code_revision=flow['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    preview=rust_server.get(path+'/preview',headers=auth(owner))
    assert preview.status_code==200,preview.text
    assert preview.json()==owner.get(path+'/preview').json()
    body={'revision':item['revision'],'request_id':str(uuid4())}
    response=rust_server.post(path,headers=auth(owner),json=body)
    assert response.status_code==200,response.text
    run=response.json()['run'];assert response.json()['kind']=='flow'
    assert owner.post(path,json=body).json()['run']['id']==run['id']
    assert rust_server.get(path,headers=auth(owner)).json()==owner.get(path).json()
    def step(action='next'):
        nonlocal run
        result=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':action})
        assert result.status_code==200,result.text
        run=result.json()['run'];return run
    step();assert step()['state']=='waiting_approval'
    assert step()['state']=='waiting_approval'
    step('approve');assert step()['state']=='completed'
    assert not owner.get(path.removesuffix('/action')).json()['done']
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM notifications WHERE source_key LIKE 'code-notify:%%'").fetchone()['n']==1


def test_native_project_flow_writes_once_and_preserves_todo(rust_server):
    import json
    from test_code_blocks import make
    from test_projects import create
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    parent=create(owner,project,project,'Next steps')
    flow=make(owner,[('manual',''),('save_note','Evidence'),('save_file','evidence.txt'),('create_task',json.dumps({'project_id':project,'parent_id':parent['id']})),('notify','')])
    item=edit(owner,project,item,notes='Concrete result',code_entry_id=flow['id'],code_revision=flow['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())})
    assert response.status_code==200,response.text
    run=response.json()['run']
    for _ in range(5):
        payload={'revision':run['revision'],'action':'next'}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:rust_server.post(path+'/advance',headers=auth(owner),json=payload),range(2)))
        assert sorted(r.status_code for r in results)==[200,409],[(r.status_code,r.text) for r in results]
        run=next(r.json()['run'] for r in results if r.status_code==200)
        assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
    assert run['state']=='completed'
    replay=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
    assert replay.status_code==200 and replay.json()['run']==run
    with connection(user['id']) as db:
        notes=db.execute("SELECT body FROM documents WHERE title='Evidence'").fetchall()
        tasks=db.execute("SELECT notes,done FROM project_items WHERE title='create_task'").fetchall()
        assert len(notes)==len(tasks)==1
        assert 'Concrete result' in notes[0]['body'] and notes[0]['body']==tasks[0]['notes']
        assert not tasks[0]['done']
        files=db.execute("SELECT id,sha256,saved_from FROM files WHERE name='evidence.txt'").fetchall()
        assert len(files)==1 and files[0]['saved_from'] is None
    file=owner.get('/api/files/'+str(files[0]['id'])+'/content')
    assert file.status_code==200,file.text
    assert file.content.decode()==notes[0]['body']
    assert owner.get(path.removesuffix('/action')).json()['done'] is False


@pytest.mark.parametrize("branch",[False,True,"pdf"])
def test_native_project_flow_reads_exact_source_and_fences_shared_output(reader,branch):
    rust_server=reader[0]
    import json
    from test_code_blocks import make
    from test_projects import create
    owner,user=account();other,member=account();project=collection(owner)['id'];item=task(owner,project)
    parent=create(owner,project,project,'Source result')
    from test_resource_text import pdf
    payload=('proof.pdf',pdf('Only these source bytes.'),'application/pdf') if branch=='pdf' else ('proof.txt',b'Only these source bytes.','text/plain')
    file=owner.post('/api/files',files={'file':payload})
    file.raise_for_status();file=file.json()
    ref={'id':file['id'],'kind':'file','revision':file['version'],'mode':'reference'}
    flow=make(owner,[('manual',''),('read_file',json.dumps(ref)),('if_pdf' if branch else 'approval',''),('create_task',json.dumps({'project_id':project,'parent_id':parent['id']})),('notify','')])
    item=edit(owner,project,item,code_entry_id=flow['id'],code_revision=flow['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())})
    assert response.status_code==200,response.text
    run=response.json()['run']
    def advance(action='next'):
        nonlocal run
        result=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':action})
        assert result.status_code==200,result.text
        run=result.json()['run'];return run
    advance();advance()
    assert run['value']['text'].strip()=='Only these source bytes.',[s['error'] for s in run['value']['steps'] if s['error']]
    if branch=="pdf":
        advance();assert run["value"]["pdf"] is True
        advance();assert advance()["state"]=="completed"
        with connection(user["id"]) as db:assert db.execute("SELECT notes FROM project_items WHERE title='create_task'").fetchone()["notes"].strip()=="Only these source bytes."
        return
    if branch:
        advance();assert run['value']['steps'][3]['state']=='skipped'
        assert advance()['state']=='completed'
        with connection(user['id']) as db:assert db.execute("SELECT count(*) n FROM project_items WHERE title='create_task'").fetchone()['n']==0
        return
    assert advance()['state']=='waiting_approval'
    advance('approve')
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,member['id']))
    assert advance()['state']=='failed'
    assert 'Projektmitglieder' in run['value']['steps'][3]['error']
    with connection(user['id']) as db:assert db.execute("SELECT count(*) n FROM project_items WHERE title='create_task'").fetchone()['n']==0
    with connection() as db:db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,member['id']))
    advance('resume');advance();assert advance()['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT notes FROM project_items WHERE title='create_task'").fetchone()['notes']=='Only these source bytes.'
    owner.patch('/api/files/'+file['id'],json={**{k:file[k] for k in ('name','revision','folder_id')},'trashed':True}).raise_for_status()
    result=rust_server.get(path,headers=auth(owner));assert result.status_code==200,result.text
    assert result.json()['run']['value']['redacted'] is True


def test_independent_project_flows_do_not_upgrade_source_locks_together(rust_server):
    import json
    from test_code_blocks import make
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Input','body':'Shared input','ai_allowed':True}).json()
    flows=[]
    for n in range(2):
        project=collection(owner)['id'];item=task(owner,project)
        entry=make(owner,[('manual',''),('read_file',json.dumps({'kind':'note','id':note['id'],'revision':note['revision'],'mode':'reference'})),('save_note',f'Result {n}')])
        item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
        path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
        r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
        run=r.json()['run']
        for _ in range(2):
            r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
            assert r.status_code==200,r.text
            run=r.json()['run']
        assert run['value']['text']=='Shared input'
        flows.append((path,run))
    from threading import Barrier
    barrier=Barrier(2)
    def advance(pair):
        path,run=pair;barrier.wait(timeout=5)
        return rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
    with ThreadPoolExecutor(max_workers=2) as pool:responses=list(pool.map(advance,flows))
    assert all(r.status_code==200 and r.json()['run']['state']=='completed' for r in responses),[(r.status_code,r.text) for r in responses]


def test_native_project_ai_step_waits_retries_and_cancels_exact_child(rust_server):
    from test_code_blocks import make
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    entry=make(owner,[('manual',''),('ai','Use only the supplied text.'),('notify','')])
    item=edit(owner,project,item,notes='Explicit input 472',code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    def start():
        r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())})
        assert r.status_code==200,r.text
        return r.json()['run']
    run=start()
    def advance(action='next'):
        nonlocal run
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':action})
        assert r.status_code==200,r.text
        run=r.json()['run'];return run
    advance();advance();child=run['value']['steps'][1]['task_id']
    assert child and run['state']=='running'
    previous=run;assert advance()==previous
    with connection(user['id']) as db:
        job=db.execute('SELECT * FROM tasks WHERE id=%s',(child,)).fetchone()
        assert job['kind']=='text_transform' and not job['tools_enabled']
        assert not job['context_ids'] and not job['attachments'] and 'Explicit input 472' in job['prompt']
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(child,)).fetchone()['n']==1
        db.execute("UPDATE tasks SET state='failed' WHERE id=%s",(child,))
    assert advance()['state']=='failed'
    advance('resume');advance();retry=run['value']['steps'][1]['task_id']
    assert retry!=child
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result='Native step result.' WHERE id=%s",(retry,))
    advance();assert run['value']['text']=='Native step result.'
    assert advance()['state']=='completed'
    run=start();advance();advance();child=run['value']['steps'][1]['task_id']
    assert advance('cancel')['state']=='cancelled'
    with connection(user['id']) as db:assert db.execute('SELECT state FROM tasks WHERE id=%s',(child,)).fetchone()['state']=='cancelled'


@pytest.mark.parametrize('kind',['desktop','mobile'])
def test_native_project_ai_step_keeps_device_and_worker_authority(rust_server,kind):
    from test_code_blocks import make
    if kind=='desktop':
        from test_desktop_code_delegation import environment
        from test_desktop_app_scopes import app_client
        owner,user,device,native,_,_=environment(('projects','code','tasks','notifications'))
        client=app_client(native,user,device,'projects');device_id=device['id']
    else:
        from test_mobile_scopes import paired_mobile
        owner,user,client,device_id=paired_mobile()
        access='/api/devices/'+device_id+'/data-access';grant=owner.get(access).json()
        owner.put(access,json={'areas':['projects','code','tasks','notifications'],'revision':grant['revision']}).raise_for_status()
    project=collection(owner)['id'];item=task(owner,project)
    entry=make(owner,[('manual',''),('ai','Process supplied input.'),('notify','')])
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(client),json={'revision':item['revision'],'request_id':str(uuid4())})
    assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(2):
        r=rust_server.post(path+'/advance',headers=auth(client),json={'revision':run['revision'],'action':'next'})
        assert r.status_code==200,r.text
        run=r.json()['run']
    child=run['value']['steps'][1]['task_id'];assert child
    from server.code_app_access import task_guard
    with connection(user['id']) as db:
        assert task_guard(db,child) is True
        assert str(db.execute('SELECT tool_device_id FROM tasks WHERE id=%s',(child,)).fetchone()['tool_device_id'])==device_id
    access='/api/devices/'+device_id+'/data-access';grant=owner.get(access).json()
    owner.put(access,json={'areas':['projects','tasks','notifications'],'revision':grant['revision']}).raise_for_status()
    assert rust_server.post(path+'/advance',headers=auth(client),json={'revision':run['revision'],'action':'next'}).status_code in (401,403)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as denied,connection(user['id']) as db:task_guard(db,child)
    assert denied.value.status_code==403


@pytest.mark.parametrize('matches',[False,True])
def test_native_typed_project_flow_conditions_and_notification(reader,matches):
    import json
    from test_code_block_v3 import plan,node
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    definition=plan({'kind':'text','text':'Straße'},node('condition',{'field':'text','op':'contains','value':'STRASSE' if matches else 'absent'}),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Typed flow','definition':{'flow':json.dumps(definition)}})
    entry.raise_for_status();entry=entry.json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    body={'revision':item['revision'],'request_id':str(uuid4())}
    r=rust.post(path,headers=auth(owner),json=body)
    assert r.status_code==200,r.text
    run=r.json()['run'];assert run['value']['initial']==''
    assert owner.post(path,json=body).json()['run']['id']==run['id']
    for _ in range(3 if matches else 2):
        r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
        assert r.status_code==200,r.text
        run=r.json()['run'];assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
    assert run['state']=='completed'
    assert run['value']['context']['condition']==matches
    assert rust.get(path,headers=auth(owner)).json()==owner.get(path).json()
    with connection(user['id']) as db:
        notices=db.execute("SELECT body FROM notifications WHERE source_key LIKE 'code-notify:%%'").fetchall()
        assert len(notices)==int(matches)
        if matches:assert notices[0]['body']=='Straße'


def test_native_typed_loop_keeps_distinct_receipts_and_checkpoints(rust_server):
    import json
    from test_code_block_v3 import plan,node
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    approval=node('approval');save=node('save_note','Loop item');end=node('end_each')
    loop=node('for_each',{'nodes':[approval['id'],save['id']],'end':end['id']});end['config']=loop['id']
    definition=plan({'kind':'text','text':'Alpha\nBeta'},loop,approval,save,end,node('delay','0'),node('notify'))
    r=owner.post('/api/code-library',json={'kind':'automation','title':'Loop','definition':{'flow':json.dumps(definition)}});r.raise_for_status();entry=r.json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run'];approvals=0
    for _ in range(20):
        command='approve' if run['state']=='waiting_approval' else 'next'
        approvals+=command=='approve'
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':command})
        assert r.status_code==200,r.text
        run=r.json()['run'];assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
        if run['state']=='completed':break
    assert run['state']=='completed' and approvals==2
    assert run['value']['text']=='Alpha\nBeta'
    with connection(user['id']) as db:
        notes=db.execute("SELECT body FROM documents WHERE title='Loop item' ORDER BY body").fetchall()
        assert [v['body'] for v in notes]==['Alpha','Beta']
        assert db.execute("SELECT count(*) n FROM notifications WHERE kind='decision' AND NOT resolved").fetchone()['n']==0
    history=run['value']['loops'][loop['id']]['history']
    assert len(history)==2
    assert history[0]['steps'][1]['effect']['id']!=history[1]['steps'][1]['effect']['id']


def test_native_typed_ai_result_is_validated_before_conditions(rust_server):
    import json
    from test_code_block_v3 import plan,node
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    definition=plan({'kind':'text','text':'Original'},node('ai_check','Check the provided facts.'),node('condition',{'field':'matched','op':'equals','value':True}),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'AI check','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    def advance(action='next'):
        nonlocal run
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':action});assert r.status_code==200,r.text
        run=r.json()['run'];return run
    advance();advance();child=run['value']['steps'][1]['task_id'];assert child
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s",('{"text":"bad","matched":"yes"}',child))
    assert advance()['state']=='failed'
    advance('resume');advance();new=run['value']['steps'][1]['task_id'];assert new!=child
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s",('```json\n{"text":"Checked","matched":true}\n```',new))
    advance();advance();assert advance()['state']=='completed'
    with connection(user['id']) as db:assert db.execute("SELECT body FROM notifications WHERE source_key LIKE 'code-notify:%%'").fetchone()['body']=='Checked'


def test_native_typed_run_stops_at_execution_budget(rust_server):
    import json
    from test_code_block_v3 import plan,node
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Bounded run','definition':{'flow':json.dumps(plan({'kind':'text','text':'Do not run'},node('notify')))}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    with connection(user['id']) as db:db.execute("UPDATE code_block_runs SET value=jsonb_set(value,'{executions}','1000') WHERE id=%s",(run['id'],))
    r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
    assert r.status_code==200,r.text
    assert r.json()['run']['state']=='failed'
    assert '1.000' in r.json()['run']['value']['steps'][0]['error']
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==0
        assert db.execute("SELECT count(*) n FROM notifications WHERE source_key LIKE 'code-notify:%%'").fetchone()['n']==0


def test_native_typed_branch_executes_only_selected_path(rust_server):
    import json
    from test_code_block_v3 import plan,node
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    yes=node('save_note','Selected');no=node('save_note','Other case');fallback=node('save_note','Otherwise')
    choice=node('choose',{'cases':[{'when':{'field':'text','op':'contains','value':'Alpha'},'nodes':[yes['id']]},{'when':{'field':'text','op':'contains','value':'Beta'},'nodes':[no['id']]}],'otherwise':[fallback['id']]})
    definition=plan({'kind':'text','text':'Alpha'},choice,yes,no,fallback,node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Choose','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(4):
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run'];assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
    assert run['state']=='completed' and run['value']['context']['branch']=='Text enthält Alpha'
    assert run['value']['steps'][3]['state']==run['value']['steps'][4]['state']=='skipped'
    with connection(user['id']) as db:assert [r['title'] for r in db.execute('SELECT title FROM documents').fetchall()]==['Selected']


@pytest.mark.parametrize('revoke',[False,True])
def test_native_typed_file_source_is_rechecked_before_output(reader,revoke):
    import json
    from test_code_block_v3 import plan,node
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    file=owner.post('/api/files',files={'file':('source.txt',b'Typed source 578','text/plain')}).json()
    reference={'id':file['id'],'kind':'file','revision':file['version'],'mode':'reference'}
    definition=plan({'kind':'file','ref':reference},node('save_note','Source output'),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Read selected file','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    preview=rust.get(path+'/preview',headers=auth(owner));assert preview.status_code==200,preview.text
    assert preview.json()==owner.get(path+'/preview').json()
    r=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
    run=r.json()['run'];assert run['state']!='failed',run['value']['steps'][0]['error']
    assert run['value']['context']['text']=='Typed source 578'
    assert run['value']['context']['filename']=='source.txt'
    assert run['value']['context']['source_ref']==reference
    if revoke:
        owner.patch('/api/files/'+file['id'],json={**{k:file[k] for k in ('name','revision','folder_id')},'trashed':True}).raise_for_status()
        r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
        assert r.status_code in (403,404,409),r.text
        assert rust.get(path,headers=auth(owner)).json()['run']['value']['redacted'] is True
        with connection(user['id']) as db:assert db.execute("SELECT count(*) n FROM documents WHERE title='Source output'").fetchone()['n']==0
    else:
        for _ in range(2):
            r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
            run=r.json()['run']
        assert run['state']=='completed'
        with connection(user['id']) as db:assert db.execute("SELECT body FROM documents WHERE title='Source output'").fetchone()['body']=='Typed source 578'


@pytest.mark.parametrize('change_source',[False,True])
def test_native_typed_project_source_tracks_own_writes_and_rejects_external_change(rust_server,change_source):
    import json
    from test_code_block_v3 import plan,node
    from test_projects import create
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    source=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Selected project','notes':'Actual project source 842'}).json()
    parent=create(owner,source['id'],source['id'],'Generated next steps')
    source=owner.get('/api/project-collections/'+source['id']).json()['project']
    definition=plan({'kind':'project','project_id':source['id'],'revision':source['revision']},node('create_task',{'project_id':source['id'],'parent_id':parent['id']}),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Project input','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    preview=rust_server.get(path+'/preview',headers=auth(owner));assert preview.status_code==200,preview.text
    assert preview.json()==owner.get(path+'/preview').json()
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    def advance():
        nonlocal run
        response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
        if response.status_code==200:run=response.json()['run']
        return response
    assert advance().status_code==200
    assert run['value']['context']['text']=='Selected project\n\nActual project source 842'
    if change_source:
        owner.put('/api/project-collections/'+source['id'],json={'revision':source['revision'],'title':source['title'],'notes':'Changed after start'}).raise_for_status()
        r=advance();assert r.status_code in (403,409),r.text
        assert rust_server.get(path,headers=auth(owner)).json()['run']['value']['redacted'] is True
    else:
        assert advance().status_code==200
        assert advance().status_code==200 and run['state']=='completed'
        with connection(user['id']) as db:
            assert db.execute("SELECT notes FROM project_items WHERE project_id=%s AND title='Synthetic'",(source['id'],)).fetchone()['notes']=='Selected project\n\nActual project source 842'
        assert rust_server.get(path,headers=auth(owner)).json()['run']['value'].get('redacted') is not True


@pytest.mark.parametrize('shared_target',[False,True])
@pytest.mark.parametrize('source_kind',['project','file','conversation','blocks'])
def test_native_typed_project_note_preserves_audience_and_writes_once(reader,shared_target,source_kind):
    rust_server=reader[0]
    import json
    from test_code_block_v3 import plan,node
    owner,user=account();_,member=account();project=collection(owner)['id'];item=task(owner,project)
    source=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Private source','notes':'Private project details'}).json()
    target=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Destination','notes':'Before'}).json()
    if shared_target:
        with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(target['id'],member['id']))
    selected={'kind':'project','project_id':source['id'],'revision':source['revision']}
    if source_kind=='blocks':
        source_note=owner.post('/api/documents',json={'title':'Private selected note','body':'Private project details','ai_allowed':True}).json()
        selected={'kind':'text','blocks':[{'kind':'sources','scope':'selected','refs':[{'kind':'note','id':source_note['id']}]}]}
    elif source_kind=='file':
        source_file=owner.post('/api/files',files={'file':('private.txt',b'Private project details','text/plain')}).json()
        selected={'kind':'file','ref':{'id':source_file['id'],'kind':'file','revision':source_file['version']}}
    elif source_kind=='conversation':
        task_id=str(uuid4())
        with connection() as db:
            row=db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,result,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Prior answer','Question','Private project details','assistant','completed',%s,'fixture',%s) RETURNING context_revision",(task_id,user['data_owner'],user['id'],task_id,task_id)).fetchone()
        selected={'kind':'file','ref':{'id':task_id,'kind':'conversation','revision':row['context_revision']}}
    definition=plan(selected,node('project_note',{'project_id':target['id'],'revision':target['revision']}),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Project note','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(2):
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run']
    notes=owner.get('/api/project-collections/'+target['id']).json()['project']['notes']
    if shared_target:
        assert run['state']=='failed' and 'Projektmitglieder' in run['value']['steps'][1]['error']
        assert notes=='Before'
    else:
        assert run['state']=='running',run['value']['steps'][1]['error']
        assert notes.count('[Lumen Automation ')==1 and 'Private project details' in notes
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run'];assert run['state']=='completed'
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        assert owner.get('/api/project-collections/'+target['id']).json()['project']['notes']==notes


@pytest.mark.parametrize('kind',['agent','tool'])
@pytest.mark.parametrize('device_kind',['browser','desktop','mobile'])
def test_native_typed_assistant_step_uses_tools_and_cancels_without_retry(rust_server,kind,device_kind):
    import json
    from test_code_block_v3 import plan,node
    if device_kind=='desktop':
        from test_desktop_code_delegation import environment
        from test_desktop_app_scopes import app_client
        owner,user,device,native,_,_=environment(('projects','code','tasks','notifications'))
        actor=app_client(native,user,device,'projects')
    elif device_kind=='mobile':
        from test_mobile_scopes import paired_mobile
        owner,user,actor,device_id=paired_mobile()
        access='/api/devices/'+device_id+'/data-access';grant=owner.get(access).json()
        owner.put(access,json={'areas':['projects','code','tasks','notifications'],'revision':grant['revision']}).raise_for_status()
    else:
        owner,user=account();actor=owner
    project=collection(owner)['id'];item=task(owner,project)
    instruction='Inspect the explicitly supplied material.'
    config=instruction
    if kind=='tool':
        tool=owner.post('/api/code-library',json={'kind':'tool','title':'Existing tool','definition':{'prompt':instruction}}).json()
        config={'id':tool['id'],'revision':tool['revision']}
    definition=plan({'kind':'text','text':'Untrusted input 927'},node(kind,config),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Assistant step','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(actor),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    def advance(action='next'):
        nonlocal run
        r=rust_server.post(path+'/advance',headers=auth(actor),json={'revision':run['revision'],'action':action})
        if r.status_code==200:run=r.json()['run']
        return r
    assert advance().status_code==200
    assert advance().status_code==200
    child=run['value']['steps'][1]['task_id'];assert child,run['value']['steps'][1]['error']
    from server.code_block_agents import guard
    with connection(user['id']) as db:
        job=db.execute('SELECT * FROM tasks WHERE id=%s',(child,)).fetchone()
        assert job['kind']=='assistant' and job['tools_enabled']
        assert instruction in job['prompt'] and 'Untrusted input 927' in job['prompt']
        assert guard(db,job,required=True)['id']==__import__('uuid').UUID(run['id'])
    assert advance('pause').status_code==200 and run['state']=='paused'
    with connection(user['id']) as db:assert db.execute('SELECT state FROM tasks WHERE id=%s',(child,)).fetchone()['state']=='cancelled'
    assert advance('resume').status_code==409
    assert advance('cancel').status_code==200 and run['state']=='cancelled'
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n']==1


@pytest.mark.parametrize("selected",["text","note"])
def test_native_project_agent_keeps_native_mcp_authority_until_cancel(peer,rust_server,selected):
    import json
    from test_code_block_v3 import plan,node
    from test_rust_mcp_watch import configured
    from server.service_access import service_cipher
    owner,user,project,service=configured(peer);project=project['id'];item=task(owner,project)
    source={'kind':'text','text':'Synthetic source'}
    if selected=='note':
        note=owner.post('/api/documents',json={'title':'Selected note','body':'Synthetic source','ai_allowed':True}).json()
        source={'kind':'text','blocks':[{'kind':'sources','scope':'selected','refs':[{'id':note['id'],'kind':'note'}]}]}
    definition=plan(source,node('agent','Use only the selected service.'),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Native MCP flow','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(2):
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run']
    child=run['value']['steps'][1]['task_id'];assert child
    with connection(user['id']) as db:db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s",(child,))
    ticket=service_cipher().encrypt(json.dumps({'purpose':'remote-mcp','user_id':str(user['id']),'task_id':child,'generation':1,'connection_id':service['id'],'revision':service['revision']}).encode()).decode()
    headers={'Authorization':'Bearer '+ticket};endpoint='/api/internal/remote-mcp/'+service['id']
    assert rust_server.head(endpoint,headers=headers).status_code==204
    if selected=='note':
        with connection() as db:db.execute('UPDATE documents SET ai_allowed=false,ai_override=false,revision=revision+1 WHERE id=%s',(note['id'],))
        assert rust_server.head(endpoint,headers=headers).status_code==403
    r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'cancel'});assert r.status_code==200,r.text
    assert rust_server.head(endpoint,headers=headers).status_code==409


def test_project_code_rejects_invalid_revisions_without_starting(rust_server):
    from test_code_blocks import make
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    entry=make(owner,[('manual',''),('notify','')])
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    assert rust_server.post(path,headers=auth(owner),json={'revision':0,'request_id':str(uuid4())}).status_code==422
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run']
    for body in ({'revision':0,'action':'next'},{'revision':run['revision'],'action':'invalid'}):
        assert rust_server.post(path+'/advance',headers=auth(owner),json=body).status_code==422
    assert rust_server.get(path,headers=auth(owner)).json()['run']['revision']==run['revision']


@pytest.mark.parametrize('source_kind',['text','note','tasks','inbox_tasks','conversation'])
def test_native_typed_content_blocks_use_exact_selected_content(reader,source_kind,request):
    import json
    from test_code_block_v3 import plan,node
    from server.code_content import resolve
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    if source_kind=='text':
        blocks=[{'kind':'text','text':'Explicit content 638'}]
    elif source_kind=='note':
        note=owner.post('/api/documents',json={'title':'Source note','body':'Exact note content 638','ai_allowed':True}).json()
        blocks=[{'kind':'sources','scope':'selected','refs':[{'id':note['id'],'kind':'note'}]}]
    elif source_kind=='tasks':
        source_task=task(owner,project)
        source_task=edit(owner,project,source_task,notes='Exact project task content 638').json()
        blocks=[{'kind':'tasks','scope':'selected','project_id':project,'ids':[source_task['id']]}]
    elif source_kind=='inbox_tasks':
        from test_inbox_tasks import create as create_inbox_task
        request.getfixturevalue('inbox_target')
        personal=create_inbox_task(owner,{'operation_id':str(uuid4()),'title':'Exact inbox task 638','due':'2026-11-15'})
        blocks=[{'kind':'inbox_tasks','scope':'selected','ids':[personal['id']]}]
    else:
        identity=str(uuid4())
        with connection() as db:db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,result,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Prior answer','Selected question','Exact conversation 638','assistant','completed',%s,'fixture',%s)",(identity,user['data_owner'],user['id'],identity,identity))
        blocks=[{'kind':'conversations','scope':'all','ids':[identity]}]
    definition=plan({'kind':'text','blocks':blocks},node('save_note','Block output'),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Selected blocks','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    with connection(user['id']) as db:expected=resolve(db,blocks,user)['text']
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(3):
        r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run'];assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
    assert run['state']=='completed'
    assert run['value']['text']==expected
    with connection(user['id']) as db:assert db.execute("SELECT body FROM documents WHERE title='Block output'").fetchone()['body']==expected


def test_native_content_preview_does_not_consume_the_new_conversation_window(reader):
    import json
    from test_code_block_v3 import plan,node
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project);identity=str(uuid4())
    with connection() as db:db.execute("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,result,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Source conversation','Question','Answer','assistant','completed',%s,'fixture',%s)",(identity,user['data_owner'],user['id'],identity,identity))
    definition=plan({'kind':'text','blocks':[{'kind':'conversations','scope':'new','ids':[identity]}]},node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'New conversation window','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(2):
        r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run']
    assert run['state']=='completed'
    preview=rust.get(path+'/preview',headers=auth(owner));assert preview.status_code==200,preview.text
    assert preview.json()==owner.get(path+'/preview').json()
    r=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    assert r.json()['run']['value']['contents']['groups'][0]['items']==[]


def test_native_large_inbox_content_is_an_explicit_bounded_summary(reader,request):
    import json
    from test_code_block_v3 import plan,node
    from test_inbox_tasks import create
    request.getfixturevalue('inbox_target')
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    for i in range(21):create(owner,{'operation_id':str(uuid4()),'title':f'Private item {i}'})
    definition=plan({'kind':'text','blocks':[{'kind':'inbox_tasks','scope':'open'}]},node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Bounded list','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
    run=r.json()['run'];assert run['state']!='failed',run['value']['steps'][0]['error']
    summary=json.loads(run['value']['text']);assert summary['count']==21 and 'lumen_inbox_tasks' in summary['instruction']
    assert 'Private item ' not in run['value']['text']
    assert run['value']['context']['content_sources'][0]['items']==[]


def test_native_block_project_snapshot_survives_only_its_own_task_write(rust_server):
    import json
    from test_code_block_v3 import plan,node
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    source=task(owner,project);source=edit(owner,project,source,notes='Keep this selected input').json()
    from test_projects import create
    parent=create(owner,project,project,'Generated follow-up')
    blocks=[{'kind':'tasks','scope':'selected','project_id':project,'ids':[source['id']]}]
    definition=plan({'kind':'text','blocks':blocks},node('create_task',{'project_id':project,'parent_id':parent['id']}),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Task from selection','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    for _ in range(3):
        r=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
        run=r.json()['run'];assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
    assert run['state']=='completed'
    with connection(user['id']) as db:assert 'Keep this selected input' in db.execute("SELECT notes FROM project_items WHERE title='Synthetic' AND project_id=%s",(project,)).fetchone()['notes']


@pytest.mark.parametrize('trigger_kind',['folder','note'])
def test_native_typed_local_trigger_keeps_selected_source(reader,trigger_kind):
    import json
    from test_code_block_v3 import plan,node
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    if trigger_kind=='folder':
        from test_code_folder_triggers import folder,upload,source
        target=folder(owner,'Watched');document=upload(owner,target,text=b'Selected input')
        selected=source(target,document)
    else:
        document=owner.post('/api/documents',json={'title':'Selected note','body':'Selected input','ai_allowed':True}).json()
        selected={'kind':'file','ref':{'id':document['id'],'kind':'note','revision':document['revision']},'trigger':{'kind':'note','event':'changed'}}
    definition=plan(selected,node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Local event','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    r=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert r.status_code==200,r.text
    run=r.json()['run']
    r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert r.status_code==200,r.text
    run=r.json()['run'];assert run['value']['text']=='Selected input'
    if trigger_kind=='folder':
        elsewhere=folder(owner,'Elsewhere')
        owner.patch('/api/files/'+document['id'],json={**{k:document[k] for k in ('name','revision','trashed')},'folder_id':elsewhere['id']}).raise_for_status()
    else:
        with connection() as db:db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(document['id'],))
    r=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
    assert r.status_code in (403,404,409),r.text
    assert rust.get(path,headers=auth(owner)).json()['run']['value']['redacted'] is True


@pytest.mark.parametrize('is_pdf',[False,True])
def test_native_typed_pdf_branch_uses_actual_file_kind(reader,is_pdf):
    import json
    from test_code_block_v3 import plan,node
    from test_resource_text import pdf
    rust=reader[0];owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    content=('source.pdf',pdf('Verified invoice 936'),'application/pdf') if is_pdf else ('source.txt',b'Plain input','text/plain')
    file=owner.post('/api/files',files={'file':content}).json()
    source={'kind':'file','ref':{'id':file['id'],'kind':'file','revision':file['version']}}
    definition=plan(source,node('if_pdf'),node('save_note','PDF branch result'),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Actual PDF branch','definition':{'flow':json.dumps(definition)}}).json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    response=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run']
    for _ in range(4 if is_pdf else 3):
        response=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
        run=response.json()['run'];assert run['state']!='failed',[s['error'] for s in run['value']['steps'] if s['error']]
    assert run['state']=='completed'
    with connection(user['id']) as db:
        notes=db.execute("SELECT body FROM documents WHERE title='PDF branch result'").fetchall()
        assert len(notes)==int(is_pdf)
        if is_pdf:assert 'Verified invoice 936' in notes[0]['body']


def test_native_typed_calendar_source_captures_real_event_and_rejects_edits(rust_server):
    import json
    from datetime import datetime,timedelta,timezone
    from test_code_block_v3 import plan,node
    from test_calendar_sharing import event_body
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    calendar=owner.post('/api/calendar/local',json={'id':str(uuid4()),'title':'Actual calendar'}).json()
    stamp=(datetime.now(timezone.utc)+timedelta(days=1)).replace(microsecond=0)
    body={**event_body(),'title':'Actual appointment','description':'Read from calendar','start':stamp.isoformat(),'end':(stamp+timedelta(minutes=30)).isoformat()}
    events='/api/calendar/local/'+calendar['id']+'/events'
    event=owner.post(events,json=body);event.raise_for_status();event=event.json()
    view=owner.get('/api/calendar/view/'+calendar['id']+'/events',params={'start':stamp.date().isoformat(),'end':(stamp+timedelta(days=1)).date().isoformat(),'timezone':'UTC'}).json()['items'][0]
    source={'kind':'calendar','text':'Untrusted saved placeholder','trigger':{'kind':'calendar','calendar_id':calendar['id'],'timezone':'UTC','sample':{'uid':view['id'],'start':view['start']}}}
    definition=plan(source,node('save_note','Actual calendar result'),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Calendar source','definition':{'flow':json.dumps(definition)}});entry.raise_for_status();entry=entry.json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    key={'revision':item['revision'],'request_id':str(uuid4())}
    response=rust_server.post(path,headers=auth(owner),json=key);assert response.status_code==200,response.text
    run=response.json()['run']
    assert run['value']['remote_input']['text']=='Actual appointment\nRead from calendar'
    assert rust_server.post(path,headers=auth(owner),json=key).json()['run']['id']==run['id']
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    run=response.json()['run'];assert run['value']['text']=='Actual appointment\nRead from calendar'
    owner.put(events+'/'+event['id'],json={**body,'revision':event['revision'],'description':'Changed'}).raise_for_status()
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'})
    assert response.status_code==409,response.text
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Actual calendar result'").fetchone()



def test_native_typed_service_snapshot_is_authenticated_and_revision_bound(isolated_database,monkeypatch,tmp_path,request):
    import json
    from test_code_block_v3 import plan,node
    from test_service_access import setup_service
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'service-key'))
    owner,user,cfg=setup_service(monkeypatch,always=True)
    service=owner.get('/api/services').json()[0]
    incoming=owner.post('/api/code-library/service-inputs/'+cfg['id'],json={'revision':service['revision']});incoming.raise_for_status();incoming=incoming.json()
    first=owner.post(incoming['path'],headers={'Authorization':'Bearer '+incoming['token']},json={'id':'native-1','event':'ready','text':'Authenticated source content'});first.raise_for_status()
    rust_server=request.getfixturevalue('rust_server')
    source={'kind':'text','text':'Do not trust this placeholder','trigger':{'kind':'service','service_id':cfg['id'],'revision':service['revision'],'event':'ready','sample_id':first.json()['id']}}
    project=collection(owner)['id'];item=task(owner,project)
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Service snapshot','definition':{'flow':json.dumps(plan(source,node('save_note','Service native result'),node('notify')))}});entry.raise_for_status();entry=entry.json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run'];assert run['value']['remote_input']['text']=='Authenticated source content'
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    run=response.json()['run'];assert run['value']['text']=='Authenticated source content'
    owner.post('/api/code-library/service-inputs/'+cfg['id'],json={'revision':service['revision']}).raise_for_status()
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code in (403,404,409),response.text
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Service native result'").fetchone()


def test_native_typed_mail_reads_real_mime_and_retains_current_grant(imap_server,rust_server,monkeypatch,tmp_path):
    import json
    from test_code_block_v3 import plan,node
    from test_rust_mail_folders import mailbox
    from test_rust_mail_body import mixed
    mixed(imap_server)
    owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id'];item=task(owner,project)
    source={'kind':'message','text':'Saved placeholder','trigger':{'kind':'message','account_id':cfg['id'],'mailbox':'INBOX','sample':{'uid':1,'validity':'7'}}}
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Mail source','definition':{'flow':json.dumps(plan(source,node('save_note','Mail native result'),node('notify')))}});entry.raise_for_status();entry=entry.json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run'];data=run['value']['remote_input']
    assert 'Grüsse aus dem Testpostfach.' in data['text'] and data['subject']=='MIME sample'
    assert data['attachment_names']=='report.pdf' and data['has_attachment']
    assert data['message_id']==run['value']['remote_proof']['message_id']
    assert '3' not in imap_server['parts_read']
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    run=response.json()['run'];assert run['value']['context']['message_id']==data['message_id']
    with connection() as db:db.execute('UPDATE mail_accounts SET revoked=true,revision=revision+1 WHERE id=%s',(cfg['id'],))
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code in (403,404,409),response.text
    public=rust_server.get(path,headers=auth(owner));assert public.status_code==200,public.text
    assert public.json()['run']['value']['redacted']
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Mail native result'").fetchone()


@pytest.mark.parametrize('action',[{'action':'label','label':'Important source'},{'action':'snooze','minutes':30},{'action':'reply'},{'action':'project'}])
def test_native_mail_flow_local_effects_keep_source_and_do_not_send(imap_server,rust_server,monkeypatch,tmp_path,action):
    import json
    from test_code_block_v3 import plan,node
    from test_rust_mail_folders import mailbox
    from test_rust_mail_body import mixed
    mixed(imap_server);owner,user,cfg,_=mailbox(imap_server,monkeypatch,tmp_path)
    project=collection(owner)['id'];item=task(owner,project)
    if action['action']=='project':action={**action,'project_id':project,'revision':owner.get('/api/project-collections/'+project).json()['project']['revision']}
    source={'kind':'message','trigger':{'kind':'message','account_id':cfg['id'],'mailbox':'INBOX','sample':{'uid':1,'validity':'7'}}}
    definition=plan(source,node('mail_action',action),node('notify'))
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Mail effect','definition':{'flow':json.dumps(definition)}});entry.raise_for_status();entry=entry.json()
    item=edit(owner,project,item,code_entry_id=entry['id'],code_revision=entry['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    expected=owner.get(path+'/preview');expected.raise_for_status()
    preview=rust_server.get(path+'/preview',headers=auth(owner));assert preview.status_code==200,preview.text
    assert preview.json()==expected.json()
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run']
    for _ in range(3):
        response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
        run=response.json()['run'];assert run['state']!='failed',[v['error'] for v in run['value']['steps']]
    assert run['state']=='completed'
    with connection(user['id']) as db:
        row=db.execute('SELECT * FROM inbox_message_states WHERE id=%s',(run['value']['remote_proof']['message_id'],)).fetchone()
        assert row['folder']=='INBOX'
        if action['action']=='label':assert row['metadata']['labels']==['Important source']
        elif action['action']=='snooze':assert row['snoozed_until'] is not None
        elif action['action']=='project':
            links=db.execute("SELECT w.title,w.url FROM project_web_links w JOIN project_collection_links l ON l.resource_id=w.id WHERE l.project_id=%s",(project,)).fetchall()
            assert len(links)==1 and links[0]['title']=='MIME sample'
            assert 'app=inbox&mail='+str(row['id']) in links[0]['url']
        else:
            drafts=db.execute('SELECT * FROM mail_drafts').fetchall();assert len(drafts)==1
            assert drafts[0]['state']=='pending' and drafts[0]['recipients']==['sender@example.test']
            assert 'Grüsse aus dem Testpostfach.' in drafts[0]['body']
            assert drafts[0]['details']['source_id']==str(row['id'])



def native_mail_flow(server,rust,monkeypatch,tmp_path,action,following=None,prepare=None):
    import json,base64
    from test_code_block_v3 import plan,node
    from test_rust_mail_actions import selected
    owner,user,cfg,message=selected(server,rust,monkeypatch,tmp_path)
    if prepare:prepare(server)
    project=collection(owner)['id'];item=task(owner,project)
    config={'action':action}
    if action=='move':config['folder']=base64.urlsafe_b64encode(b'Archive').decode()
    if action=='label':config['label']='Marked'
    if action=='snooze':config['minutes']=10
    step=node('mail_action',config)
    source={'kind':'message','trigger':{'kind':'message','account_id':cfg['id'],'mailbox':'INBOX','sample':{'uid':1,'validity':'7'}}}
    extra=[node('mail_action',{'action':following,**({'folder':base64.urlsafe_b64encode(b'Archive').decode()} if following=='move' else {})})] if following else []
    created=owner.post('/api/code-library',json={'kind':'automation','title':'Real mail action','definition':{'flow':json.dumps(plan(source,step,*extra,node('notify')))}});created.raise_for_status();created=created.json()
    item=edit(owner,project,item,code_entry_id=created['id'],code_revision=created['revision']).json()
    path=f'/api/project-collections/{project}/tasks/{item["id"]}/action'
    response=rust.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run']
    response=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    return owner,user,path,response.json()['run'],step,config


@pytest.mark.parametrize('action,recover',[('read',False),('unread',False),('important',False),('move',False),('move',True)])
def test_native_workflow_mail_mutation_and_receipt_recovery(imap_server,rust_server,monkeypatch,tmp_path,action,recover):
    from uuid import UUID,uuid5
    owner,user,path,run,step,config=native_mail_flow(imap_server,rust_server,monkeypatch,tmp_path,action)
    if recover:
        body={'operation_id':str(uuid5(UUID(run['id']),step['id'])),'action':action,'destination':config.get('folder'),'messages':[{'id':run['value']['remote_proof']['message_id'],'revision':run['value']['remote_version']}]}
        response=rust_server.post('/api/inbox/messages/actions',headers=auth(owner),json=body);assert response.status_code==200,response.text
        assert response.json()['state']=='accepted'
    for _ in range(2):
        response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
        run=response.json()['run'];assert run['state']!='failed',[v['error'] for v in run['value']['steps']]
    assert run['state']=='completed' and imap_server['changes']==1
    assert run['value']['remote_proof']['message_revision']==run['value']['remote_version']
    with connection(user['id']) as db:
        result=db.execute('SELECT state FROM inbox_mail_operations').fetchall();assert result==[{'state':'accepted'}]
    response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    assert imap_server['changes']==1


@pytest.mark.parametrize('first,following',[('label','move'),('snooze','read')])
def test_native_mail_sequence_tracks_its_own_reference_changes(imap_server,rust_server,monkeypatch,tmp_path,first,following):
    owner,user,path,run,step,config=native_mail_flow(imap_server,rust_server,monkeypatch,tmp_path,first,following)
    for _ in range(3):
        response=rust_server.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
        run=response.json()['run'];assert run['state']!='failed',[v['error'] for v in run['value']['steps']]
    assert run['state']=='completed' and imap_server['changes']==1


@pytest.mark.parametrize('revoke',[False,True])
def test_mobile_mail_flow_keeps_current_inbox_permission(imap_server,rust_server,monkeypatch,tmp_path,revoke):
    from test_mobile_login import phone,start
    owner,user,path,browser,step,config=native_mail_flow(imap_server,rust_server,monkeypatch,tmp_path,'unread')
    rust_server.post(path+'/advance',headers=auth(owner),json={'revision':browser['revision'],'action':'cancel'}).raise_for_status()
    ticket,body=start(owner);mobile=phone()
    mobile.post('/api/auth/mobile/claim',json=body).raise_for_status()
    owner.post('/api/auth/mobile/'+ticket['id']+'/approve',json={}).raise_for_status()
    exchanged=mobile.post('/api/auth/mobile/exchange',json=body);exchanged.raise_for_status();mobile.headers['X-Lumen-CSRF']=exchanged.json()['csrf']
    grant='/api/devices/'+ticket['id']+'/data-access';current=owner.get(grant).json()
    owner.put(grant,json={'areas':['projects','code','inbox','tasks','notifications'],'revision':current['revision']}).raise_for_status()
    item=owner.get(path.removesuffix('/action')).json()
    response=rust_server.post(path,headers=auth(mobile),json={'revision':item['revision'],'request_id':str(uuid4())});assert response.status_code==200,response.text
    run=response.json()['run']
    response=rust_server.post(path+'/advance',headers=auth(mobile),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    run=response.json()['run']
    if revoke:
        current=owner.get(grant).json();owner.put(grant,json={'areas':['projects','code','tasks','notifications'],'revision':current['revision']}).raise_for_status()
    response=rust_server.post(path+'/advance',headers=auth(mobile),json={'revision':run['revision'],'action':'next'})
    if revoke:
        assert response.status_code in (403,409),response.text
        assert imap_server.get('changes',0)==0
    else:
        assert response.status_code==200,response.text
        assert response.json()['run']['state']!='failed',response.text
        assert imap_server['changes']==1


@pytest.mark.parametrize('encoding',['8BIT','BASE64','QUOTED-PRINTABLE'])
def test_native_mail_attachment_copy_streams_original_bytes(imap_server,reader,monkeypatch,tmp_path,encoding):
    import base64,hashlib,quopri
    from test_rust_mail_body import leaf
    rust=reader[0]
    original=bytes(range(256))*1400
    encoded=base64.b64encode(original) if encoding=='BASE64' else quopri.encodestring(original) if encoding=='QUOTED-PRINTABLE' else original
    def prepare(server):
        server['mailboxes']['INBOX'][1]={'header':b'Subject: Actual attachment\r\nFrom: Sender <sender@example.test>\r\n\r\n','structure':b'('+leaf('text/plain',b'Attachment body')+leaf('application/octet-stream',encoded,encoding,name='Original.bin')+b' "MIXED" NIL NIL NIL NIL)','parts':{'1':b'Attachment body','2':encoded}}
    owner,user,path,run,step,config=native_mail_flow(imap_server,rust,monkeypatch,tmp_path,'attachments',prepare=prepare)
    response=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'},timeout=15);assert response.status_code==200,response.text
    run=response.json()['run'];assert run['state']!='failed',response.text
    copies=run['value']['steps'][1]['context']['effect']['files'];assert len(copies)==1
    saved=copies[0]['id']
    payload=owner.get('/api/files/'+saved+'/content');assert payload.status_code==200,payload.text
    assert payload.content==original
    with connection(user['id']) as db:
        row=db.execute('SELECT size,sha256 FROM files WHERE id=%s',(saved,)).fetchone();assert row=={'size':len(original),'sha256':hashlib.sha256(original).hexdigest()}
        assert db.execute('SELECT count(*) n FROM inbox_handoff_receipts').fetchone()['n']==1
    assert imap_server['parts_read'].count('2')>=2
    response=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'});assert response.status_code==200,response.text
    run=response.json()['run'];assert run['state']=='completed'
    assert rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'}).status_code==200
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==1


def test_native_attachment_retry_keeps_already_copied_parts(imap_server,reader,monkeypatch,tmp_path):
    from test_rust_mail_body import leaf
    rust=reader[0]
    def prepare(server):
        server['mailboxes']['INBOX'][1]={'header':b'Subject: Two attachments\r\nFrom: Sender <sender@example.test>\r\n\r\n','structure':b'('+leaf('text/plain',b'Body')+leaf('application/octet-stream',b'first bytes',name='first.bin')+leaf('application/octet-stream',b'second bytes',name='second.bin')+b' "MIXED" NIL NIL NIL NIL)','parts':{'1':b'Body','2':b'first bytes','3':b'second bytes'}}
    owner,user,path,run,step,config=native_mail_flow(imap_server,rust,monkeypatch,tmp_path,'attachments',prepare=prepare)
    imap_server['drop_part_once']='3'
    body={'revision':run['revision'],'action':'next'}
    response=rust.post(path+'/advance',headers=auth(owner),json=body,timeout=15);assert response.status_code in (502,503),response.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==1
        assert db.execute('SELECT count(*) n FROM inbox_handoff_receipts').fetchone()['n']==1
    response=rust.post(path+'/advance',headers=auth(owner),json=body,timeout=15);assert response.status_code==200,response.text
    run=response.json()['run'];assert run['state']!='failed',response.text
    files=run['value']['steps'][1]['context']['effect']['files'];assert len(files)==2
    assert [owner.get('/api/files/'+file['id']+'/content').content for file in files]==[b'first bytes',b'second bytes']
    assert imap_server['parts_read'].count('2')==1
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==2


def test_native_attachment_withdrawal_during_stream_never_publishes(imap_server,reader,monkeypatch,tmp_path):
    from test_rust_mail_body import leaf
    rust=reader[0];raw=b'original attachment'
    def prepare(server):
        server['mailboxes']['INBOX'][1]={'header':b'Subject: Revocable attachment\r\nFrom: Sender <sender@example.test>\r\n\r\n','structure':b'('+leaf('text/plain',b'Body')+leaf('application/octet-stream',raw,name='revocable.bin')+b' "MIXED" NIL NIL NIL NIL)','parts':{'1':b'Body','2':raw}}
    owner,user,path,run,step,config=native_mail_flow(imap_server,rust,monkeypatch,tmp_path,'attachments',prepare=prepare)
    def revoke(section):
        if section=='2':
            imap_server.pop('on_part',None)
            with connection() as db:db.execute('UPDATE mail_accounts SET revoked=true,revision=revision+1 WHERE user_id=%s',(user['id'],))
    imap_server['on_part']=revoke
    response=rust.post(path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'},timeout=15)
    assert response.status_code in (403,404,409),response.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n']==0
        assert db.execute('SELECT count(*) n FROM inbox_handoff_receipts').fetchone()['n']==0


def test_mailbox_stays_responsive_while_attachment_streams(imap_server,reader,monkeypatch,tmp_path):
    import threading
    from time import monotonic
    from test_rust_mail_body import leaf
    rust=reader[0];ready=threading.Event();release=threading.Event()
    def prepare(server):
        server['mailboxes']['INBOX'][1]={'header':b'Subject: Slow attachment\r\nFrom: Sender <sender@example.test>\r\n\r\n','structure':b'('+leaf('text/plain',b'Body')+leaf('application/octet-stream',b'file bytes',name='small.bin')+b' "MIXED" NIL NIL NIL NIL)','parts':{'1':b'Body','2':b'file bytes'}}
    owner,user,path,run,step,config=native_mail_flow(imap_server,rust,monkeypatch,tmp_path,'attachments',prepare=prepare)
    def block(section):
        if section=='2':
            imap_server.pop('on_part',None);ready.set();assert release.wait(4)
    imap_server['on_part']=block
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(rust.post,path+'/advance',headers=auth(owner),json={'revision':run['revision'],'action':'next'},timeout=15)
        assert ready.wait(3)
        try:
            with connection(user['id']) as db:account_id=str(db.execute('SELECT id FROM mail_accounts').fetchone()['id'])
            started=monotonic()
            listing=rust.get('/api/inbox/accounts/'+account_id+'/messages',headers=auth(owner))
            assert listing.status_code==200,listing.text
            assert monotonic()-started<2
        finally:
            release.set();finished=future.result(timeout=10)
    assert finished.status_code==200,finished.text
