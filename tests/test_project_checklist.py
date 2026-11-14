from rust_tool_fixture import drive_tools as drive_tools
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from test_auth import account
from test_projects import collection
from database import connection


def task(client, project, title='Angebote vergleichen'):
    result=client.post(f'/api/project-collections/{project}/tasks',json={'id':str(uuid4()),'title':title})
    assert result.status_code==200,result.text
    return result.json()


def edit(client, project, item, **changes):
    body={key:item[key] for key in ('revision','title','notes','done','due')}
    body.update(code_entry_id=item.get('code_entry_id'),code_revision=item.get('code_revision'))
    return client.put(f'/api/project-collections/{project}/tasks/{item["id"]}',json={**body,**changes})


def test_tasks_are_flat_manual_items_with_cas_and_recoverable_trash():
    owner,_=account();project=collection(owner)['id'];item=task(owner,project)
    assert item['done'] is False and item['action'] is None
    assert owner.get(f'/api/project-collections/{project}/tasks').json()['items'][0]['id']==item['id']
    saved=edit(owner,project,item,notes='test\n\n\n\ntest1',done=True)
    assert saved.status_code==200,saved.text
    assert saved.json()['notes']=='test\n\n\n\ntest1' and saved.json()['done']
    assert edit(owner,project,item,title='Alter Tab').status_code==409
    item=saved.json();url=f'/api/project-collections/{project}/tasks/{item["id"]}/archive'
    trashed=owner.patch(url,json={'revision':item['revision'],'archived':True})
    assert trashed.status_code==200,trashed.text
    assert owner.get(f'/api/project-collections/{project}/tasks').json()['items']==[]
    restored=owner.patch(url,json={'revision':trashed.json()['revision'],'archived':False})
    assert restored.status_code==200 and restored.json()['done']
    with connection() as db:
        assert not db.execute('SELECT 1 FROM project_runs WHERE item_id=%s',(item['id'],)).fetchone()


def test_project_acl_and_personal_reminders_do_not_grant_edit_access():
    owner,user=account();reader,person=account();other,_=account();project=collection(owner)['id']
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    item=task(owner,project);base=f'/api/project-collections/{project}/tasks'
    assert other.get(base).status_code==404
    assert task_read(reader,base,item['id'])['title']==item['title']
    assert edit(reader,project,item,done=True).status_code in (403,404)
    due=(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat()
    result=reader.put(base+'/'+item['id']+'/reminder',json={'revision':item['revision'],'due':due,'phone':False})
    assert result.status_code==200,result.text
    assert task_read(owner,base,item['id'])['reminder'] is None
    assert task_read(reader,base,item['id'])['reminder']['phone'] is False
    with connection() as db:
        notice=db.execute('SELECT n.* FROM notifications n JOIN project_task_reminders r ON n.id=r.notification_id WHERE r.item_id=%s',(item['id'],)).fetchone()
        assert notice['origin']=={'kind':'project','id':project,'item_id':item['id']}
        assert notice['push_pending'] is False
    assert edit(owner,project,item,done=True).status_code==200
    with connection() as db:
        assert db.execute('SELECT resolved,push_pending FROM notifications WHERE id=%s',(notice['id'],)).fetchone()=={'resolved':True,'push_pending':False}


def task_read(client,base,identity):
    result=client.get(base+'/'+identity)
    assert result.status_code==200,result.text
    return result.json()


def test_linking_does_not_execute_and_missing_or_stale_code_is_rejected():
    owner,_=account();other,_=account();project=collection(owner)['id'];item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Angebote vergleichen','definition':{'prompt':'Vergleiche die Angebote.'}}).json()
    foreign=other.post('/api/code-library',json={'kind':'tool','title':'Privat','definition':{'prompt':'Privat'}}).json()
    assert edit(owner,project,item,code_entry_id=foreign['id'],code_revision=foreign['revision']).status_code==404
    assert edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision']+1).status_code==409
    result=edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision'])
    assert result.status_code==200,result.text
    assert result.json()['action']['title']=='Angebote vergleichen'
    assert result.json()['last_action'] is None and not result.json()['done']


def test_tool_execution_uses_the_code_engine_and_never_completes_the_todo():
    owner,user=account();project=collection(owner)['id'];item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Vergleich','definition':{'prompt':'Vergleiche diese Angaben.'}}).json()
    item=edit(owner,project,item,notes='Meine Angebote',code_entry_id=tool['id'],code_revision=tool['revision']).json()
    base=f'/api/project-collections/{project}/tasks/{item["id"]}'
    preview=owner.get(base+'/action/preview')
    assert preview.status_code==200 and preview.json()['labels']==['Vergleiche diese Angaben.']
    payload={'revision':item['revision'],'request_id':str(uuid4())}
    first=owner.post(base+'/action',json=payload)
    assert first.status_code==200,first.text
    assert first.json()['kind']=='task'
    run=first.json()['run']
    assert 'Meine Angebote' in run['prompt']
    assert owner.post(base+'/action',json=payload).json()['run']['id']==run['id']
    with connection() as db:db.execute("UPDATE tasks SET state='completed',result='Verglichen.' WHERE id=%s",(run['id'],))
    assert owner.get(base+'/action').json()['run']['result']=='Verglichen.'
    assert owner.get(base).json()['done'] is False
    # Legacy/native planning reads must not disclose another actor's private Code run binding.
    assert 'last_action' not in owner.get('/api/projects/'+project).json()['items'][0]


def test_automation_keeps_approval_checkpoints_and_separate_completion():
    from test_code_blocks import make
    owner,_=account();project=collection(owner)['id'];item=task(owner,project)
    flow=make(owner,[('manual',''),('approval',''),('notify','')])
    item=edit(owner,project,item,code_entry_id=flow['id'],code_revision=flow['revision']).json()
    base=f'/api/project-collections/{project}/tasks/{item["id"]}'
    first=owner.post(base+'/action',json={'revision':item['revision'],'request_id':str(uuid4())})
    assert first.status_code==200,first.text
    run=first.json()['run']
    def step(action='next'):
        nonlocal run
        response=owner.post(base+'/action/advance',json={'revision':run['revision'],'action':action})
        assert response.status_code==200,response.text
        run=response.json()['run']
        return run
    step();assert step()['state']=='waiting_approval'
    assert step()['state']=='waiting_approval'
    step('approve');assert step()['state']=='completed'
    assert owner.get(base).json()['done'] is False


def test_reminder_conflicts_and_revoked_sources_cannot_push_or_open():
    owner,_=account();reader,person=account();project=collection(owner)['id'];item=task(owner,project)
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    base=f'/api/project-collections/{project}/tasks/{item["id"]}'
    due=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat()
    body={'revision':item['revision'],'due':due,'phone':True}
    result=reader.put(base+'/reminder',json=body)
    assert result.status_code==200,result.text
    assert reader.put(base+'/reminder',json={**body,'phone':False}).status_code==409
    with connection() as db:
        notification=db.execute('SELECT notification_id FROM project_task_reminders WHERE item_id=%s',(item['id'],)).fetchone()['notification_id']
        db.execute("UPDATE notifications SET visible_after=clock_timestamp()-interval '1 minute' WHERE id=%s",(notification,))
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,person['id']))
    with connection(person['id']) as db:
        assert db.execute('SELECT lumen_project_task_reminder_current(%s) valid',(notification,)).fetchone()['valid'] is False
    assert reader.get('/api/notifications/'+str(notification)+'/context').status_code==404
    assert reader.get(base).status_code==404
    assert edit(owner,project,item,title='Vertraulicher neuer Titel').status_code==200
    feed=reader.get('/api/notifications/feed?view=done').json()
    assert 'Vertraulicher neuer Titel' not in str(feed)
    assert any(n['id']==notification and n['title']==item['title'] for n in feed['items'])


def test_projects_desktop_window_uses_both_grants_for_code_and_preserves_plain_tasks():
    from test_desktop_code_delegation import environment
    from test_desktop_app_scopes import app_client
    owner,user,device,native,code,actor=environment(('projects','code','tasks','notifications'))
    project=collection(owner)['id'];window=app_client(native,user,device,'projects')
    item=task(window,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Eigenes Werkzeug','definition':{'prompt':'Antworte kurz.'}}).json()
    item=edit(window,project,item,code_entry_id=tool['id'],code_revision=tool['revision']).json()
    base=f'/api/project-collections/{project}/tasks/{item["id"]}'
    response=window.post(base+'/action',json={'revision':item['revision'],'request_id':str(uuid4())})
    assert response.status_code==200,response.text
    with connection() as db:
        proof=db.execute('SELECT device_id FROM code_tool_tasks WHERE task_id=%s',(response.json()['run']['id'],)).fetchone()
        assert str(proof['device_id'])==device['id']
    path='/api/devices/'+device['id']+'/data-access';grant=owner.get(path).json()
    assert owner.put(path,json={'areas':['projects','tasks','notifications'],'revision':grant['revision']}).status_code==200
    fresh=app_client(native,user,device,'projects')
    plain=fresh.get(base)
    assert plain.status_code==200 and plain.json()['action']['available'] is False
    assert fresh.get(base+'/action').status_code==403
    done=edit(fresh,project,plain.json(),done=True,notes='Ohne Code weiterhin bearbeitbar')
    assert done.status_code==200 and done.json()['done'],done.text
    assert fresh.post(base+'/action',json={'revision':item['revision'],'request_id':str(uuid4())}).status_code in (403,409)


def test_llm_task_patch_preserves_link_and_newline_text(drive_tools):
    import tool_dispatch as assistant_tools
    from rust_tool_fixture import running, invoke
    owner,user=account()
    project=collection(owner)['id']
    context=running(owner,user)
    created=invoke(context,'lumen_project_task_create',{'project_id':project,'title':'Entscheidung vorbereiten'})
    saved=invoke(context,'lumen_project_task_update',{'project_id':project,'item_id':str(created['id']),'revision':created['revision'],'changes':{'notes':'test\n\n\n\ntest1'}})
    done=invoke(context,'lumen_project_task_update',{'project_id':project,'item_id':str(created['id']),'revision':saved['revision'],'changes':{'done':True}})
    assert done['notes']=='test\n\n\n\ntest1' and done['done']
    assert assistant_tools.TOOLS['lumen_project_task_action']['writes'] is True
    assert assistant_tools.TOOLS['lumen_project_tasks']['capability']=='projects'


def test_moving_reminders_updates_visibility_and_real_revision_cas():
    owner,_=account();project=collection(owner)['id'];item=task(owner,project)
    base=f'/api/project-collections/{project}/tasks/{item["id"]}/reminder'
    now=datetime.now(timezone.utc);due=now+timedelta(hours=4)
    first=owner.put(base,json={'revision':item['revision'],'due':due.isoformat(),'phone':True}).json()
    old=first['reminder']['revision']
    earlier=owner.put(base,json={'revision':item['revision'],'reminder_revision':old,'due':(now+timedelta(hours=2)).isoformat(),'phone':True})
    assert earlier.status_code==200,earlier.text
    assert earlier.json()['reminder']['revision']>old
    assert owner.put(base,json={'revision':item['revision'],'reminder_revision':old,'due':(now+timedelta(hours=8)).isoformat(),'phone':True}).status_code==409
    latest=earlier.json()['reminder']['revision']
    later=now+timedelta(hours=6)
    assert owner.put(base,json={'revision':item['revision'],'reminder_revision':latest,'due':later.isoformat(),'phone':False}).status_code==200
    with connection() as db:
        row=db.execute('SELECT n.visible_after,n.push_pending FROM notifications n JOIN project_task_reminders r ON r.notification_id=n.id WHERE r.item_id=%s',(item['id'],)).fetchone()
        assert row['visible_after']==later and row['push_pending'] is False


def test_concurrent_delivery_and_reminder_edits_finish_without_deadlock():
    from concurrent.futures import ThreadPoolExecutor
    owner,_=account();project=collection(owner)['id'];item=task(owner,project)
    base=f'/api/project-collections/{project}/tasks/{item["id"]}/reminder'
    first=owner.put(base,json={'revision':item['revision'],'due':(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat(),'phone':True})
    assert first.status_code==200,first.text
    for hour in (3,4,5):
        reminder=owner.get(base.rsplit('/reminder',1)[0]).json()['reminder']
        prefs=owner.get('/api/notifications/delivery').json()
        payload={'revision':item['revision'],'reminder_revision':reminder['revision'],'due':(datetime.now(timezone.utc)+timedelta(hours=hour)).isoformat(),'phone':True}
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(owner.put,base,json=payload)
            b=pool.submit(owner.put,'/api/notifications/delivery',json={**prefs,'quiet_from':20+hour%3})
            assert a.result(timeout=8).status_code==200
            assert b.result(timeout=8).status_code==200


def test_reopening_task_allows_new_reminder_without_reactivating_old_one():
    owner,_=account();project=collection(owner)['id'];item=task(owner,project)
    url=f'/api/project-collections/{project}/tasks/{item["id"]}'
    due=(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat()
    first=owner.put(url+'/reminder',json={'revision':item['revision'],'due':due,'phone':False}).json()
    done=edit(owner,project,first,done=True).json()
    reopened=edit(owner,project,done,done=False).json()
    assert reopened['reminder'] is None
    current=owner.get(url).json()
    assert current['reminder_revision']>0 and current['reminder'] is None
    saved=owner.put(url+'/reminder',json={'revision':current['revision'],'reminder_revision':current['reminder_revision'],'due':due,'phone':False})
    assert saved.status_code==200,saved.text
    assert saved.json()['reminder']['due']
    with connection() as db:db.execute('UPDATE notifications SET archived=true WHERE id=(SELECT notification_id FROM project_task_reminders WHERE item_id=%s)',(item['id'],))
    current=owner.get(url).json()
    assert current['reminder'] is None and current['reminder_revision']>0
    assert owner.put(url+'/reminder',json={'revision':current['revision'],'reminder_revision':current['reminder_revision'],'due':due,'phone':False}).status_code==200
