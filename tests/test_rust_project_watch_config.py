"""Native watch activation validates the current project without starting inference."""
from uuid import uuid4
import pytest
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools

from database import connection
from test_auth import account
from test_projects import collection, save, create
from test_rust_api import rust_server as rust_server, auth
from test_inbox_tasks import inbox_target as inbox_target
from rust_tool_fixture import running


def setup():
    owner,user=account()
    project=collection(owner)['id']
    root=owner.get('/api/projects/'+project).json()['project']
    root=save(owner,project,root,goal='Notice changes in the selected evidence.').json()
    note=owner.post('/api/documents',json={'title':'Material','body':'Version one','ai_allowed':True}).json()
    task=create(owner,project,project,'An open checkbox','manual')
    return owner,user,project,root,note,task


def test_native_project_watch_activation_and_pause_preserve_existing_contract(rust_server):
    owner,user,project,root,note,task=setup()
    path='/api/projects/'+project+'/watch'
    body={'revision':0,'project_revision':root['revision'],'enabled':True,
          'source_ids':[note['id'],task['id']],'prompt':'Report useful changes.',
          'quiet_start':0,'quiet_end':0,'interval_minutes':30}
    result=rust_server.put(path,headers=auth(owner),json=body)
    assert result.status_code==200,result.text
    value=result.json()
    assert value==owner.get(path).json()['routine']
    assert value['enabled'] and value['source_ids']==body['source_ids']
    assert rust_server.put(path,headers=auth(owner),json=body).status_code==409
    stopped=rust_server.put(path,headers=auth(owner),json={**body,'revision':value['revision'],'enabled':False})
    assert stopped.status_code==200,stopped.text
    assert not stopped.json()['enabled']
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0


def test_native_watch_rejects_stale_goal_missing_sources_and_foreign_project(rust_server):
    owner,user,project,root,note,task=setup()
    path='/api/projects/'+project+'/watch'
    body={'revision':0,'project_revision':root['revision'],'enabled':True,'source_ids':[note['id']]}
    other,_=account()
    assert rust_server.put(path,headers=auth(other),json=body).status_code==404
    for values,status in (({'project_revision':root['revision']+1},409),({'source_ids':[]},422),({'source_ids':[str(uuid4())]},409)):
        response=rust_server.put(path,headers=auth(owner),json={**body,**values})
        assert response.status_code==status,response.text
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s',(note['id'],))
    assert rust_server.put(path,headers=auth(owner),json=body).status_code==409
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE project_id=%s',(project,)).fetchone()['n']==0


def test_native_watch_configuration_uses_existing_single_dispatch(rust_server):
    from test_project_watch import due
    owner,user,project,root,note,task=setup()
    body={'revision':0,'project_revision':root['revision'],'enabled':True,
          'source_ids':[note['id'],task['id']],'quiet_start':0,'quiet_end':0}
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(owner),json=body)
    assert response.status_code==200,response.text
    runs=due(response.json())
    assert len(runs)==1
    run=runs[0]
    assert run['actor_id']==user['id'] and str(run['routine_id'])==response.json()['id']
    assert run['watch_snapshot']['notes']==[{'id':note['id'],'revision':1}]
    assert len(due(response.json()))==1


def test_native_watch_selects_a_real_inbox_task_and_rejects_withdrawal(inbox_target, rust_server):
    from test_inbox_tasks import create as inbox_task
    owner,user,project,root,note,task=setup()
    item=inbox_task(owner,{'operation_id':str(uuid4()),'title':'Follow-up','body':'A real task body'})
    selected={'kind':'inbox_task','task_id':item['id']}
    body={'revision':0,'project_revision':root['revision'],'enabled':True,'source_ids':[selected]}
    path='/api/projects/'+project+'/watch'
    result=rust_server.put(path,headers=auth(owner),json=body)
    assert result.status_code==200,result.text
    assert result.json()==owner.get(path).json()['routine']
    with connection() as db:
        db.execute('UPDATE inbox_tasks SET trashed=true WHERE id=%s',(item['id'],))
    result=rust_server.put(path,headers=auth(owner),json={**body,'revision':result.json()['revision']})
    assert result.status_code==409,result.text


@pytest.mark.parametrize('external',[False,True])
def test_native_watch_proposal_stays_inactive_and_reopens_in_existing_ui(inbox_target,rust_server,external):
    import tool_dispatch as assistant_tools
    owner,user,project,root,note,task=setup()
    active=running(owner,user)
    sources=[note['id'],task['id']]
    if external:
        from test_inbox_tasks import create as inbox_task
        item=inbox_task(owner,{'operation_id':str(uuid4()),'title':'Follow-up','body':'A real task body'})
        sources=[{'kind':'inbox_task','task_id':item['id']}]
    args={'project_id':project,'configuration':{'revision':0,'project_revision':root['revision'],
          'enabled':True,'source_ids':sources,'prompt':'Review changes.'}}
    call=uuid4()
    value=assistant_tools.execute(active,'lumen_project_watch_propose',args,call,lambda:None)
    assert value['active'] is False and value['configuration']['source_ids']==args['configuration']['source_ids']
    assert value['review_url'].endswith('watch_proposal='+str(call))
    reopened=owner.get(f'/api/projects/{project}/watch/proposals/{call}')
    assert reopened.status_code==200,reopened.text
    assert reopened.json()['snapshot']==value['snapshot']
    assert reopened.json()['sources']==value['sources']
    native=rust_server.get(f'/api/projects/{project}/watch/proposals/{call}',headers=auth(owner))
    assert native.status_code==200,native.text
    assert native.json()==reopened.json()
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE project_id=%s',(project,)).fetchone()['n']==0
        if external:
            db.execute('UPDATE inbox_tasks SET revision=revision+1 WHERE id=%s',(item['id'],))
        else:
            db.execute('UPDATE documents SET revision=revision+1 WHERE id=%s',(note['id'],))
    stale=rust_server.get(f'/api/projects/{project}/watch/proposals/{call}',headers=auth(owner))
    assert stale.status_code==409,stale.text


def test_native_project_app_proposal_reader_rechecks_its_source_grants(rust_server):
    from test_desktop_project_chat import environment
    from test_project_chat import start, raw
    import tool_dispatch as assistant_tools
    owner,user,device,native,app,project,note=environment(('projects','tasks','notes'))
    root=owner.get('/api/projects/'+project['id']).json()['project']
    root=save(owner,project['id'],root,goal='Review the selected note.').json()
    project=owner.get('/api/project-collections/'+project['id']).json()['project']
    task=start(app,project).json()['task']
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s",(task['id'],))
    call=uuid4()
    args={'project_id':project['id'],'configuration':{'revision':0,'project_revision':root['revision'],
          'enabled':True,'source_ids':[note['id']],'prompt':'Review changes.'}}
    result=assistant_tools.execute(raw(task['id']),'lumen_project_watch_propose',args,call,lambda:None)
    assert 'active' in result,result
    assert result['active'] is False
    path=f"/api/projects/{project['id']}/watch/proposals/{call}"
    response=rust_server.get(path,headers=auth(app))
    assert response.status_code==200,response.text
    assert response.json()==owner.get(path).json()
    access='/api/devices/'+device['id']+'/data-access'
    revision=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['projects','tasks'],'revision':revision}).raise_for_status()
    assert rust_server.get(path,headers=auth(app)).status_code in (401,403)
    # Re-enabling Notes cannot revive a conversation bound to the withdrawn grant.
    changed=owner.get(access).json()['revision']
    owner.put(access,json={'areas':['projects','tasks','notes'],'revision':changed}).raise_for_status()
    from test_desktop_app_scopes import app_client
    fresh=app_client(native,user,device,'projects')
    assert rust_server.get(path,headers=auth(fresh)).status_code==403


@pytest.mark.parametrize('sources', [
    [{'kind':'inbox','account_id':str(uuid4()),'folder':'INBOX'}],
    [{'kind':'calendar','calendar_id':str(uuid4()),'start':'2026-11-01','end':'2026-11-02'}],
    [{'kind':'inbox_task','task_id':str(uuid4())}],
    [{'kind':'mcp','connection_id':str(uuid4()),'tool':'inspect'}],
])
def test_paused_watch_preserves_typed_external_selections_without_accessing_them(rust_server,sources):
    owner,user,project,root,note,task=setup()
    path='/api/projects/'+project+'/watch'
    body={'revision':0,'project_revision':root['revision'],'enabled':False,'source_ids':sources}
    saved=rust_server.put(path,headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    assert saved.json()==owner.get(path).json()['routine']
    assert saved.json()['source_ids'][0]['kind']==sources[0]['kind']
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0


@pytest.mark.parametrize('changes',[
    {'source_ids':[42]}, {'source_ids':[{'kind':'unknown'}]}, {'preparation':None},
    {'source_ids':[{'kind':'calendar','calendar_id':str(uuid4()),'start':'2026-01-01','end':'2026-12-01'}]},
    {'source_ids':[{'kind':'mcp','connection_id':str(uuid4()),'tool':'read','arguments':{'text':'🙂'*1000}}]},
])
def test_native_watch_rejects_invalid_selection_even_when_paused(rust_server,changes):
    owner,user,project,root,note,task=setup()
    body={'revision':0,'project_revision':root['revision'],'enabled':False,'source_ids':[],**changes}
    result=rust_server.put('/api/projects/'+project+'/watch',headers=auth(owner),json=body)
    assert result.status_code==422,result.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE project_id=%s',(project,)).fetchone()['n']==0


def test_paused_watch_accepts_the_declared_multi_source_payload_budget(rust_server):
    owner,user,project,root,note,task=setup()
    sources=[{'kind':'mcp','connection_id':str(uuid4()),'tool':'inspect','arguments':{'query':'x'*7000}} for _ in range(10)]
    body={'revision':0,'project_revision':root['revision'],'enabled':False,'source_ids':sources}
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(owner),json=body)
    assert response.status_code==200,response.text
    assert response.json()['source_ids']==sources
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0


def test_oversized_note_cannot_fit_by_truncation_or_create_an_observation(rust_server):
    owner,user,project,root,note,task=setup()
    with connection() as db:
        db.execute("UPDATE documents SET body=repeat('x',1000000),revision=revision+1 WHERE id=%s",(note['id'],))
    body={'revision':0,'project_revision':root['revision'],'enabled':True,'source_ids':[note['id']]}
    response=rust_server.put('/api/projects/'+project+'/watch',headers=auth(owner),json=body)
    assert response.status_code==409,response.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM routines WHERE project_id=%s',(project,)).fetchone()['n']==0
