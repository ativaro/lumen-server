"""Agent and MCP project metadata use the native dispatcher with persisted authority."""
import tool_dispatch as assistant_tools
from database import connection
from test_projects import collection
from test_rust_api import rust_server as rust_server, auth
from test_auth import account
from test_project_chat import setup,start,raw
from test_project_checklist import task
from test_project_sync import paired
from rust_tool_fixture import drive_tools as drive_tools, running, receipt, invoke
from test_rust_tools import direct


def test_native_project_tools_create_edit_and_list_without_starting_jobs(drive_tools):
    owner,user=account()
    context=running(owner,user)
    create_args={'title':'Native tool project','notes':'Original notes'}
    call=receipt(context,'lumen_project_create',create_args)
    result=direct(drive_tools,context,call)
    assert 'result' in result,result
    project=result['result']
    assert project['id']==str(call)
    assert direct(drive_tools,context,call)==result
    changed=invoke(context,'lumen_project_update',{'project_id':project['id'],'revision':project['revision'],'title':project['title'],'notes':'Updated notes'})
    assert changed['notes']=='Updated notes'
    assert any(p['id']==project['id'] for p in invoke(context,'lumen_projects_list',{})['items'])
    created=invoke(context,'lumen_project_task_create',{'project_id':project['id'],'title':'A checkbox'})
    assert not created['done'] and created['last_action'] is None
    assert invoke(context,'lumen_project_task_read',{'project_id':project['id'],'item_id':created['id']})==created
    listing=invoke(context,'lumen_project_tasks',{'project_id':project['id']})
    assert listing['items'][0]['id']==created['id'] and 'notes' not in listing['items'][0]
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==1
    assert all(assistant_tools.TOOLS[name]['native'] for name in ('lumen_projects_list','lumen_project_create','lumen_project_update','lumen_project_tasks','lumen_project_task_read','lumen_project_task_create'))


def test_native_project_read_tools_recheck_current_pairing_and_scope(drive_tools):
    owner,user,project,note=setup()
    item=task(owner,project['id'])
    context=raw(start(owner,owner.get('/api/project-collections/'+project['id']).json()['project']).json()['task']['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s",(context['id'],))
    context=raw(context['id'])
    own=receipt(context,'lumen_project_task_read',{'project_id':project['id'],'item_id':item['id']})
    assert direct(drive_tools,context,own)['result']['id']==item['id']
    forbidden=receipt(context,'lumen_project_create',{'title':'Not allowed in source conversation'})
    assert direct(drive_tools,context,forbidden)['status']==403
    native,device=paired(owner,['projects'])
    from native_tool import _run
    result=_run('lumen_project_tasks',{'device':device['id'],'name':'lumen_project_tasks','arguments':{'project_id':project['id']}})
    assert result['items'][0]['id']==item['id']
    import paired_mcp as mcp
    from paired_mcp import token_user
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    try:
        assert mcp.lumen_server_projects()['items'][0]['id']==project['id']
        assert mcp.lumen_server_project_tasks(project['id'])==result
        assert mcp.lumen_server_project_task(project['id'],item['id'])['id']==item['id']
    finally:
        mcp.caller.reset(marker)
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device['id'],))
    from fastapi import HTTPException
    import pytest
    with pytest.raises(HTTPException):
        _run('lumen_project_tasks',{'device':device['id'],'name':'lumen_project_tasks','arguments':{'project_id':project['id']}})


def test_paired_mcp_writes_are_refused_with_the_way_out_whatever_the_grants(drive_tools):
    from uuid import uuid4
    import pytest
    from fastapi import HTTPException
    import paired_mcp as mcp
    from paired_mcp import token_user, unwatched
    from native_tool import _run
    owner,user=account()
    native,device=paired(owner,['projects'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    identity=str(uuid4())
    try:
        # Nobody watches this access: a project is made and changed in her own route or a conversation she watches.
        unwatched(mcp.lumen_server_project_create,'Native MCP',identity,'🙂'*12000)
        assert owner.get('/api/project-collections/'+identity).status_code==404
        project=owner.post('/api/project-collections',json={'id':identity,'title':'Edited MCP','notes':'Kept'}).json()
        unwatched(mcp.lumen_server_project_update,identity,project['revision'],'Replaced','Gone',False)
        unwatched(mcp.lumen_server_project_task_create,identity,'Todo',str(uuid4()))
        assert owner.get('/api/project-collections/'+identity+'/tasks').json()['items']==[]
        with pytest.raises(HTTPException) as missing:
            _run('lumen_project_create',{'device':device['id'],'name':'lumen_project_create','arguments':{'title':'Missing operation'}})
        assert missing.value.status_code==403
        with connection() as db:
            assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0
            db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s",(device['id'],))
        with pytest.raises(HTTPException) as revoked:
            mcp.lumen_server_project_update(identity,project['revision'],'Denied','No change',False)
        assert revoked.value.status_code==403
        assert owner.get('/api/project-collections/'+identity).json()['project']['title']=='Edited MCP'
    finally:
        mcp.caller.reset(marker)


def test_project_material_tools_and_mcp_keep_original_sources(drive_tools):
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner,user=account()
    context=running(owner,user)
    project=invoke(context,'lumen_project_create',{'title':'Materials'})
    note=owner.post('/api/documents',json={'title':'Linked material','body':'Original body stays','ai_allowed':True}).json()
    found=invoke(context,'lumen_project_resources',{'kind':'note','query':'Linked material'})
    assert [r['id'] for r in found['items']]==[note['id']]
    assert 'Original body stays' not in str(found)
    args={'project_id':project['id'],'revision':project['revision'],'kind':'note','resource_id':note['id']}
    linked=invoke(context,'lumen_project_link',args)
    assert linked['revision']==project['revision']+1
    assert owner.get('/api/project-collections/'+project['id']).json()['links'][0]['resource_id']==note['id']
    unlinked=invoke(context,'lumen_project_unlink',{**args,'revision':linked['revision']})
    assert owner.get('/api/documents/'+note['id']).json()['body']=='Original body stays'
    native,device=paired(owner,['projects','notes'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    try:
        assert mcp.lumen_server_project_resources('note','Linked material')['items'][0]['id']==note['id']
        # Nobody watches this access: linking and unlinking are refused, and the links stay as they are.
        mcp.unwatched(mcp.lumen_server_project_link,project['id'],unlinked['revision'],'note',note['id'])
        assert owner.get('/api/project-collections/'+project['id']).json()['links']==[]
        relinked=invoke(context,'lumen_project_link',{**args,'revision':unlinked['revision']})
        mcp.unwatched(mcp.lumen_server_project_unlink,project['id'],relinked['revision'],'note',note['id'])
        assert owner.get('/api/project-collections/'+project['id']).json()['links'][0]['resource_id']==note['id']
    finally:
        mcp.caller.reset(marker)




def test_task_mutation_tools_preserve_fields_reminders_and_archive(drive_tools):
    from datetime import datetime,timedelta,timezone
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner,user=account()
    context=running(owner,user)
    project=invoke(context,'lumen_project_create',{'title':'Task actions'})
    item=invoke(context,'lumen_project_task_create',{'project_id':project['id'],'title':'Keep this title'})
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Linked action','definition':{'prompt':'Review inputs'}}).json()
    base={'project_id':project['id'],'item_id':item['id']}
    item=invoke(context,'lumen_project_task_update',{**base,'revision':item['revision'],'changes':{'code_entry_id':tool['id'],'code_revision':tool['revision']}})
    item=invoke(context,'lumen_project_task_update',{**base,'revision':item['revision'],'changes':{'notes':'line one\n\n\nline two'}})
    assert item['title']=='Keep this title' and item['code_entry_id']==tool['id']
    assert item['notes']=='line one\n\n\nline two'
    due=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat()
    item=invoke(context,'lumen_project_task_remind',{**base,'revision':item['revision'],'due':due})
    assert item['reminder'] is not None and item['reminder']['phone'] is False
    actions=invoke(context,'lumen_project_task_actions',{'project_id':project['id']})
    assert actions['items'][0]['id']==tool['id']
    native,device=paired(owner,['projects'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    try:
        # Nobody watches this access: the three changes are refused and the task stays as it is; a conversation she watches does them.
        mcp.unwatched(mcp.lumen_server_project_task_remind,project['id'],item['id'],item['revision'],'',False,item['reminder_revision'])
        mcp.unwatched(mcp.lumen_server_project_task_update,project['id'],item['id'],item['revision'],{'done':True})
        mcp.unwatched(mcp.lumen_server_project_task_archive,project['id'],item['id'],item['revision'],True)
        assert mcp.lumen_server_project_task(project['id'],item['id'])['reminder'] is not None
        assert not mcp.lumen_server_project_task(project['id'],item['id'])['done']
    finally:
        mcp.caller.reset(marker)
    cancelled=invoke(context,'lumen_project_task_remind',{**base,'revision':item['revision'],'due':'','phone':False,'reminder_revision':item['reminder_revision']})
    assert cancelled['reminder'] is None
    saved=invoke(context,'lumen_project_task_update',{**base,'revision':cancelled['revision'],'changes':{'done':True}})
    assert saved['done'] and saved['notes']==item['notes']
    archived=invoke(context,'lumen_project_task_archive',{**base,'revision':saved['revision'],'archived':True})
    assert archived['archived'] and archived['done']
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==1


def test_project_action_and_result_tools_use_native_receipts(drive_tools):
    from test_projects import collection
    from test_project_checklist import edit
    owner,user=account();context=running(owner,user)
    project=collection(owner)['id'];item=task(owner,project)
    entry=owner.post('/api/code-library',json={'kind':'tool','title':'Linked tool','definition':{'prompt':'Use the linked task input.'}}).json()
    item=edit(owner,project,item,notes='Actual checkbox context',code_entry_id=entry['id'],code_revision=entry['revision']).json()
    arguments={'project_id':project,'item_id':item['id'],'revision':item['revision']}
    call=receipt(context,'lumen_project_task_action',arguments)
    result=direct(drive_tools,context,call);assert 'result' in result,result
    run=result['result']['run'];assert run['state']=='queued' and 'Actual checkbox context' in run['prompt']
    assert direct(drive_tools,context,call)==result
    assert all(assistant_tools.TOOLS[name]['native'] for name in ('lumen_project_task_action','lumen_project_task_result'))
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(run['id'],)).fetchone()['n']==1
        db.execute("UPDATE tasks SET state='completed',result='Actual result' WHERE id=%s",(run['id'],))
    read=invoke(context,'lumen_project_task_result',{'project_id':project,'item_id':item['id']})
    assert read['run']['result']=='Actual result'
    assert owner.get(f'/api/project-collections/{project}/tasks/{item["id"]}').json()['done'] is False


def test_paired_project_code_calls_start_nothing_and_keep_the_grants(drive_tools):
    from uuid import uuid4
    from fastapi import HTTPException
    import pytest
    from test_projects import collection
    from test_project_checklist import edit
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Paired tool','definition':{'prompt':'Read the explicitly selected input.'}}).json()
    item=edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision']).json()
    native,device=paired(owner,['projects','code','tasks'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    try:
        # Nobody watches this access: starting a linked tool runs it, so it is refused with the way out, and nothing is queued.
        mcp.unwatched(mcp.lumen_server_project_task_start,project,item['id'],item['revision'],str(uuid4()))
        with pytest.raises(HTTPException) as nothing:
            mcp.lumen_server_project_task_result(project,item['id'])
        assert nothing.value.status_code==404
        with connection() as db:
            assert db.execute('SELECT count(*) n FROM tasks WHERE data_owner=%s',(user['data_owner'],)).fetchone()['n']==0
            db.execute("UPDATE devices SET capabilities=ARRAY['projects','tasks'] WHERE id=%s",(device['id'],))
        with pytest.raises(HTTPException) as revoked:
            mcp.lumen_server_project_task_result(project,item['id'])
        assert revoked.value.status_code==403
    finally:mcp.caller.reset(marker)


def test_native_action_catalog_has_only_current_visible_actions(rust_server):
    owner,_=account()
    other,_=account()
    project=collection(owner)['id']
    for client,title in ((owner,'Visible'),(other,'Private')):
        result=client.post('/api/code-library',json={'kind':'tool','title':title,'definition':{'prompt':'Review the supplied text.'}})
        assert result.status_code==200,result.text
    path='/api/project-collections/'+project+'/tasks/actions'
    actual=rust_server.get(path,headers=auth(owner))
    assert actual.status_code==200,actual.text
    expected=owner.get(path).json()
    assert actual.json()==expected,{k:(actual.json()['routine'].get(k),expected['routine'].get(k)) for k in expected['routine'] if actual.json()['routine'].get(k)!=expected['routine'].get(k)}
    assert [v['title'] for v in actual.json()['items']]==['Visible']
    assert 'definition' not in actual.text
    assert rust_server.get(path+'?offset=-1',headers=auth(owner)).status_code==422
