"""Agent and MCP project metadata use the native dispatcher with persisted authority."""
from server import assistant_tools
from server.db import connection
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
    from server.rust_tools import _run
    result=_run('lumen_project_tasks',{'device':device['id'],'name':'lumen_project_tasks','arguments':{'project_id':project['id']}})
    assert result['items'][0]['id']==item['id']
    from server import mcp
    from server.devices import token_user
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


def test_paired_mcp_writes_keep_operation_identity_and_current_grants(drive_tools):
    from uuid import uuid4
    import pytest
    from fastapi import HTTPException
    from server import mcp
    from server.devices import token_user
    from server.rust_tools import _run
    owner,user=account()
    native,device=paired(owner,['projects'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    identity=str(uuid4())
    try:
        project=mcp.lumen_server_project_create('Native MCP',identity,'🙂'*12000)
        assert project['id']==identity and len(project['notes'])==12000
        assert mcp.lumen_server_project_create('Native MCP',identity,'🙂'*12000)==project
        project=mcp.lumen_server_project_update(identity,project['revision'],'Edited MCP','Kept',False)
        item_id=str(uuid4())
        item=mcp.lumen_server_project_task_create(identity,'Todo',item_id)
        assert item['id']==item_id
        assert mcp.lumen_server_project_task_create(identity,'Todo',item_id)==item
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
    from server import mcp
    from server.devices import token_user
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
        linked=mcp.lumen_server_project_link(project['id'],unlinked['revision'],'note',note['id'])
        mcp.lumen_server_project_unlink(project['id'],linked['revision'],'note',note['id'])
        assert owner.get('/api/project-collections/'+project['id']).json()['links']==[]
    finally:
        mcp.caller.reset(marker)


def test_native_project_inventory_keeps_saved_scope_and_historical_file_version(drive_tools,monkeypatch,tmp_path):
    from uuid import uuid4
    from server.project_chat import inventory
    from server.files import immutable_file
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user,project,note=setup()
    file=immutable_file(uuid4(),user['data_owner'],user,'Offer.txt',b'Older evidence','text/plain')
    base='/api/project-collections/'+project['id']
    project=owner.post(base+'/links',json={'revision':project['revision'],'kind':'file','resource_id':str(file['id'])}).json()
    context=raw(start(owner,project).json()['task']['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s",(context['id'],))
    context=raw(context['id'])
    args={'project_id':project['id']}
    initial=invoke(context,'lumen_project_read',args)
    with connection(user['id']) as db:
        assert initial==inventory(db,context,project['id'],0,user)
    later=immutable_file(uuid4(),user['data_owner'],user,'Later.txt',b'Not in saved snapshot','text/plain')
    current=owner.get(base).json()['project']
    owner.post(base+'/links',json={'revision':current['revision'],'kind':'file','resource_id':str(later['id'])}).raise_for_status()
    replaced=owner.post('/api/files',files={'file':('Offer.txt',b'Newer evidence','text/plain')},data={'replaces':str(file['id']),'expected_revision':file['revision']})
    assert replaced.status_code==200,replaced.text
    still=invoke(context,'lumen_project_read',args)
    assert still==initial
    assert all(r['id']!=str(later['id']) for r in still['sources'])
    current=owner.get(base).json()['project']
    owner.request('DELETE',base+'/links',json={'revision':current['revision'],'kind':'note','resource_id':note['id']}).raise_for_status()
    lost=invoke(context,'lumen_project_read',args)
    row=next(r for r in lost['sources'] if r['id']==note['id'])
    assert row['eligible'] is False and row['title'] is None
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_chat_contexts WHERE task_id=%s',(context['id'],)).fetchone()['n']==1


def test_task_mutation_tools_preserve_fields_reminders_and_archive(drive_tools):
    from datetime import datetime,timedelta,timezone
    from server import mcp
    from server.devices import token_user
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
    watch=invoke(context,'lumen_project_watch_read',{'project_id':project['id']})
    assert watch==owner.get('/api/projects/'+project['id']+'/watch').json()
    native,device=paired(owner,['projects'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    try:
        cancelled=mcp.lumen_server_project_task_remind(project['id'],item['id'],item['revision'],'',False,item['reminder_revision'])
        assert cancelled['reminder'] is None
        saved=mcp.lumen_server_project_task_update(project['id'],item['id'],item['revision'],{'done':True})
        assert saved['done'] and saved['notes']==item['notes']
        archived=mcp.lumen_server_project_task_archive(project['id'],item['id'],saved['revision'],True)
        assert archived['archived'] and archived['done']
        assert mcp.lumen_server_project_watch(project['id'])==watch
    finally:
        mcp.caller.reset(marker)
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


def test_paired_project_code_calls_keep_explicit_replay_and_grants(drive_tools):
    from uuid import uuid4
    from fastapi import HTTPException
    import pytest
    from test_projects import collection
    from test_project_checklist import edit
    from server import mcp
    from server.devices import token_user
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Paired tool','definition':{'prompt':'Read the explicitly selected input.'}}).json()
    item=edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision']).json()
    native,device=paired(owner,['projects','code','tasks'])
    marker=mcp.caller.set(token_user(native.headers['Authorization'].split(' ',1)[1]))
    operation=str(uuid4())
    try:
        result=mcp.lumen_server_project_task_start(project,item['id'],item['revision'],operation)
        assert result['kind']=='task'
        assert mcp.lumen_server_project_task_start(project,item['id'],item['revision'],operation)==result
        assert mcp.lumen_server_project_task_result(project,item['id'])['run']['id']==result['run']['id']
        with connection() as db:
            assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(result['run']['id'],)).fetchone()['n']==1
            db.execute("UPDATE devices SET capabilities=ARRAY['projects','tasks'] WHERE id=%s",(device['id'],))
        with pytest.raises(HTTPException) as revoked:
            mcp.lumen_server_project_task_result(project,item['id'])
        assert revoked.value.status_code==403
    finally:mcp.caller.reset(marker)
