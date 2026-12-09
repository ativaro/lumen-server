"""Native reruns retain old receipts and serialize retries into one new execution."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body
from test_rust_provider_models import runtime as runtime, configured
from accounts import no_quiet


def restart(native, owner, task, request=None):
    return native.post('/api/tasks/'+task['id']+'/rerun',headers=auth(owner),json={'revision':task['revision'],'request_id':request or str(uuid4())})


def test_native_rerun_is_one_new_job_with_unchanged_original(rust_server):
    owner,user=account()
    task=owner.post('/api/tasks',json=body(kind='assistant')).json()
    assert restart(rust_server,owner,task).status_code==409
    task=owner.post('/api/tasks/'+task['id']+'/cancel').json()
    request=str(uuid4())
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:restart(rust_server,owner,task,request),range(4)))
    assert all(r.status_code==200 for r in results),[(r.status_code,r.text) for r in results]
    fresh=results[0].json()
    assert len({r.json()['id'] for r in results})==1
    assert fresh['id']!=task['id'] and fresh['rerun_of']==task['id']
    assert fresh['prompt']==task['prompt'] and fresh['state']=='queued'
    assert owner.get('/api/tasks/'+task['id']).json()==task
    assert restart(rust_server,owner,task).status_code==409
    other,_=account()
    assert restart(rust_server,other,task).status_code==404
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(fresh['id'],)).fetchone()['n']==1


def test_native_rerun_keeps_copied_source_and_previous_conversation(rust_server):
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Selected','body':'Original copy','ai_allowed':True}).json()
    first=owner.post('/api/tasks',json=body()).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Previous answer' WHERE id=%s",(first['id'],))
    child=owner.post('/api/tasks',json=body(parent_id=first['id'],persona_choice='professional',attachments=[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':'copy'}])).json()
    child=owner.post('/api/tasks/'+child['id']+'/cancel').json()
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    response=restart(rust_server,owner,child)
    assert response.status_code==200,response.text
    fresh=response.json()
    assert fresh['attachments']==child['attachments']
    assert fresh['persona_choice']=='professional'
    history=owner.get('/api/tasks/'+fresh['id']+'/history').json()
    assert [item['id'] for item in history]==[first['id'],fresh['id']]


def test_native_rerun_revalidates_reference_and_revision(rust_server):
    owner,user=account()
    note=owner.post('/api/documents',json={'title':'Reference','body':'Only current input','ai_allowed':True}).json()
    task=owner.post('/api/tasks',json=body(attachments=[{'kind':'note','id':note['id'],'revision':note['revision']}])).json()
    task=owner.post('/api/tasks/'+task['id']+'/cancel').json()
    assert restart(rust_server,owner,{**task,'revision':task['revision']-1}).status_code==409
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    assert restart(rust_server,owner,task).status_code==403


def test_native_manual_routine_rerun_uses_current_routine_without_enabling_it(rust_server):
    owner,user=account()
    no_quiet(owner)
    routine=owner.post('/api/routines',json={'name':'Manual','kind':'assistant','prompt':'Original task'}).json()
    task=owner.post('/api/tasks',json=body(kind='assistant')).json()
    with connection() as db:
        db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s WHERE id=%s',(routine['id'],routine['revision'],task['id']))
    task=owner.post('/api/tasks/'+task['id']+'/cancel').json()
    response=restart(rust_server,owner,task)
    assert response.status_code==200,response.text
    fresh=response.json()
    assert fresh['manual_run'] and fresh['routine_id']==routine['id'] and fresh['routine_enabled'] is False
    assert fresh['prompt']==routine['prompt'] and fresh['routine_revision']==routine['revision']
    assert restart(rust_server,owner,task).status_code==409


def test_native_rerun_rechecks_selected_model_without_mutating_old_result(runtime):
    import service_keys as engine
    native,_=runtime
    owner,user=configured()
    response=native.post('/api/tasks',headers=auth(owner),json=body(model='fixture/one'))
    response.raise_for_status()
    task=native.post('/api/tasks/'+response.json()['id']+'/cancel',headers=auth(owner)).json()
    engine.store_provider(user['id'],{})
    denied=restart(native,owner,task)
    assert denied.status_code==400,denied.text
    assert owner.get('/api/tasks/'+task['id']).json()==task


def test_native_rerun_rechecks_revoked_service_grant(rust_server,monkeypatch):
    from test_service_access import setup_service
    owner,user,service=setup_service(monkeypatch,always=True)
    response=rust_server.post('/api/tasks',headers=auth(owner),json=body(service_ids=[service['id']]))
    response.raise_for_status()
    task=owner.post('/api/tasks/'+response.json()['id']+'/cancel').json()
    with connection() as db:
        db.execute('UPDATE service_access SET revoked=true WHERE id=%s',(service['id'],))
    denied=restart(rust_server,owner,task)
    assert denied.status_code==404,denied.text
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks WHERE rerun_of=%s',(task['id'],)).fetchone()['n']==0


def test_native_project_rerun_uses_current_plan_and_preserves_old_source_snapshot(rust_server):
    from test_rust_project_runs import example
    from test_projects import save
    owner,user,project,_,item=example()
    item=save(owner,project,item,goal='Original goal').json()
    path='/api/projects/'+project+'/items/'+item['id']+'/runs'
    first=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())})
    first.raise_for_status()
    task=owner.post('/api/tasks/'+first.json()['id']+'/cancel').json()
    item=save(owner,project,item,goal='Current goal').json()
    request=str(uuid4())
    response=restart(rust_server,owner,task,request)
    assert response.status_code==200,response.text
    fresh=response.json()
    assert fresh['id']!=task['id'] and fresh['rerun_of']==task['id']
    assert 'Current goal' in fresh['prompt'] and 'Original goal' not in fresh['prompt']
    assert restart(rust_server,owner,task,request).json()['id']==fresh['id']
    assert 'Original goal' in owner.get('/api/tasks/'+task['id']).json()['prompt']
    with connection() as db:
        run=db.execute('SELECT item_id,snapshot FROM project_runs WHERE task_id=%s',(fresh['id'],)).fetchone()
    assert str(run['item_id'])==item['id'] and run['snapshot'][-1]['revision']==item['revision']


def test_native_project_rerun_keeps_dependencies_and_disabled_automation(rust_server):
    from test_projects import collection,create,save
    from test_project_automation import schedule
    owner,user=account()
    project=collection(owner)['id']
    section=create(owner,project,project,'Section')
    dependency=create(owner,project,section['id'],'First','manual')
    item=create(owner,project,section['id'],'Review','automation')
    item=save(owner,project,item,goal='Original').json()
    schedule(owner,project,item)
    path='/api/projects/'+project+'/items/'+item['id']+'/runs'
    response=owner.post(path,json={'revision':item['revision'],'request_id':str(uuid4())})
    response.raise_for_status()
    old=owner.post('/api/tasks/'+response.json()['id']+'/cancel').json()
    item=save(owner,project,item,goal='Current',depends=[dependency['id']]).json()
    assert restart(rust_server,owner,old).status_code==409
    save(owner,project,dependency,done=True).raise_for_status()
    key=str(uuid4())
    response=restart(rust_server,owner,old,key)
    assert response.status_code==200,response.text
    result=response.json()
    assert result['manual_run'] and result['routine_id'] and result['routine_enabled'] is False
    assert result['project_item_id']==item['id']
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Done' WHERE id=%s",(result['id'],))
    item=save(owner,project,item,goal='Changed again').json()
    replay=restart(rust_server,owner,old,key)
    assert replay.status_code==200,replay.text
    assert replay.json()['id']==result['id'] and 'Changed again' not in replay.json()['prompt']


def test_no_client_is_told_to_repeat_a_kind_the_server_no_longer_runs(rust_server):
    owner,_=account()
    old=owner.post('/api/tasks',json=body(kind='assistant')).json()
    with connection() as db:
        db.execute("UPDATE tasks SET kind='meeting_summary',tools_enabled=false WHERE id=%s",(old['id'],))
    # While it is open the person can still stop it; ended or paused there is nothing to control (the phone offers
    # "Erneut ausführen" by this flag alone).
    assert owner.get('/api/tasks/'+old['id']).json()['can_control'] is True
    for state in ('paused','completed','failed','cancelled','interrupted'):
        with connection() as db:
            db.execute('UPDATE tasks SET state=%s WHERE id=%s',(state,old['id']))
        assert owner.get('/api/tasks/'+old['id']).json()['can_control'] is False,state
        assert [row['can_control'] for row in owner.get('/api/tasks').json() if row['id']==old['id']]==[False],state
