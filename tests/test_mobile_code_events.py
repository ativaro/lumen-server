"""The existing server runner, real saved tests and later owner decisions."""
from uuid import uuid4

import pytest

from server.code_block_v3 import validate
from server.db import connection
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry,start,advance
from test_code_triggers_v3 import enable,tick


def test_additive_trigger_shapes_and_explicit_recursive_selection():
    identity=str(uuid4())
    for source in (
        dict(kind='message',trigger=dict(kind='message',account_id=identity,mailbox='INBOX',sender='',sample=dict(uid=1,validity='1'))),
        dict(kind='calendar',trigger=dict(kind='calendar',account_id=identity,calendar='/private/',event='upcoming',minutes=30,sample=dict(uid='meeting',start='2026-10-24T09:00:00+00:00'))),
        dict(kind='file',ref=dict(kind='note',id=identity,revision=1),trigger=dict(kind='note',event='created',project_id=identity)),
        dict(kind='text',text='',trigger=dict(kind='service',service_id=identity,revision=1,event='ready',sample_id=identity)),
        dict(kind='file',ref=dict(kind='file',id=identity,revision=1),trigger=dict(kind='folder',folder_id=identity,revision=1,event='created',recursive=True)),
        dict(kind='project',project_id=identity,revision=1,trigger=dict(kind='project',event='task_status')),
    ):
        value=plan(source,node('notify'));assert validate(value)==value
    bad=plan(dict(kind='message',trigger=dict(kind='message',account_id=identity,sender=42)),node('notify'))
    with pytest.raises(ValueError):validate(bad)


@pytest.mark.usefixtures('isolated_database')
def test_explanation_never_qualifies_and_real_run_waits_for_one_later_decision():
    client,user=account()
    value=plan(dict(kind='text',text='One actual selected input'),node('condition',{'all':[{'field':'text','op':'contains','value':'actual'},{'any':[{'field':'text','op':'contains','value':'selected'},{'field':'text','op':'equals','value':'other'}]}]}),node('approval'),node('save_note','Reviewed only once'))
    item=entry(client,value);base='/api/code-library/'+item['id']
    inspected=client.post(base+'/event-test',json=dict(revision=item['revision'],mode='explain',event=dict(duplicate=True)))
    assert inspected.status_code==200,inspected.text
    assert not inspected.json()['qualified'] and not inspected.json()['matched']
    assert enable(client,item).status_code==422  # no automatic trigger, and no successful test
    with connection(user['id']) as db:assert db.execute('SELECT count(*) n FROM code_block_runs').fetchone()['n']==0
    tested=client.post(base+'/event-test',json=dict(revision=item['revision'],mode='run',idempotency_key=str(uuid4())))
    assert tested.status_code==200,tested.text
    run=tested.json()['run']
    # Testing still explicitly traverses approval, but creates no decision or output.
    for _ in range(6):
        tick();run=client.get(base+'/block-runs').json()[0]
        if run['state']=='waiting_approval':run=advance(client,base+'/block-runs',run,'approve')
        if run['state']=='completed':break
    assert run['state']=='completed',run
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Reviewed only once'").fetchone()
        assert not db.execute("SELECT 1 FROM notifications WHERE origin->>'kind'='code_run'").fetchone()
    url,run,_=start(client,item,False)
    for _ in range(4):
        tick();run=client.get(url).json()[0]
        if run['state']=='waiting_approval':break
    assert run['state']=='waiting_approval',run
    with connection(user['id']) as db:
        notices=db.execute("SELECT * FROM notifications WHERE origin->>'id'=%s",(run['id'],)).fetchall()
        assert len(notices)==1 and notices[0]['kind']=='decision' and not notices[0]['resolved']
        assert 'actual selected input' not in notices[0]['body']
    tick()
    stale=client.post(url+'/'+run['id'],json=dict(revision=run['revision']-1,action='approve'))
    assert stale.status_code==409
    run=advance(client,url,run,'approve')
    tick();run=client.get(url).json()[0];assert run['state']=='completed',run
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Reviewed only once'").fetchone()['n']==1
        assert db.execute('SELECT resolved FROM notifications WHERE id=%s',(notices[0]['id'],)).fetchone()['resolved']
    tick()
    assert client.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='approve')).status_code==200


@pytest.mark.usefixtures('isolated_database')
def test_event_catalog_and_explain_reject_foreign_and_stale_sources():
    client,_=account();other,_=account()
    catalogue=client.get('/api/code-library/event-catalog')
    assert catalogue.status_code==200,catalogue.text
    assert {v['id'] for v in catalogue.json()['categories']}=={'file','message','calendar','project','note','service','clock','manual'}
    item=entry(client,plan(dict(kind='text',text='Actual text'),node('notify')))
    path='/api/code-library/'+item['id']+'/event-test'
    assert other.post(path,json=dict(revision=1)).status_code==404
    assert client.post(path,json=dict(revision=2)).status_code==409
    assert client.post(path,json=dict(revision=1,mode='run',event=dict(text='fake'),idempotency_key=str(uuid4()))).status_code==422


@pytest.mark.usefixtures('isolated_database')
def test_created_folder_coalesces_new_family_to_latest_head_and_includes_only_selected_subtree(monkeypatch,tmp_path):
    import json
    from test_code_folder_triggers import prepared,source,upload,folder,poll,live_runs
    from test_code_triggers_v3 import test_saved
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,watched,sample,_=prepared()
    chosen=source(watched,sample);chosen['trigger'].update(event='created',recursive=True)
    item=entry(client,plan(chosen,node('save_note','New family once')))
    test_saved(client,item);assert enable(client,item).status_code==200
    first=upload(client,watched,'new.txt',b'Initial head')
    latest=upload(client,watched,'new.txt',b'Latest before poll',replaces=first['id'])
    poll(item,count=4)
    runs=live_runs(user,item);assert len(runs)==1 and runs[0]['state']=='completed',runs
    assert runs[0]['value']['event']['observed']['id']==latest['id']
    with connection(user['id']) as db:assert db.execute("SELECT body FROM documents WHERE title='New family once'").fetchone()['body']=='Latest before poll'
    upload(client,watched,'new.txt',b'Later ordinary change',replaces=latest['id']);poll(item,count=4)
    assert len(live_runs(user,item))==1
    child=folder(client,'Explicit child',watched['id']);upload(client,child,'child.txt',b'Inside selected subtree');poll(item,count=4)
    assert len(live_runs(user,item))==2
    outside=folder(client,'Outside');upload(client,outside,'outside.txt',b'No authority');poll(item,count=4)
    assert len(live_runs(user,item))==2


@pytest.mark.usefixtures('isolated_database')
def test_pause_and_edit_close_their_pending_decision_cards():
    from test_code_management import payload
    client,user=account();item=entry(client,plan(dict(kind='text',text='Approval text'),node('approval'),node('notify')))
    url,run,_=start(client,item);run=advance(client,url,run);run=advance(client,url,run)
    assert run['state']=='waiting_approval'
    changed=client.put('/api/code-library/'+item['id'],json=payload(item,title='Changed while waiting'))
    assert changed.status_code==200,changed.text
    with connection(user['id']) as db:
        assert db.execute('SELECT resolved FROM notifications WHERE id=%s',(run['value']['approval_notice_id'],)).fetchone()['resolved']
    # Explicit trigger pause must follow the same durable card lifecycle even
    # though it pauses runs through SQL rather than the individual run endpoint.
    from test_code_triggers_v3 import clock_source
    scheduled=entry(client,plan(clock_source(),node('approval'),node('notify')))
    url,current,_=start(client,scheduled);current=advance(client,url,current);current=advance(client,url,current)
    assert current['state']=='waiting_approval'
    status=client.get('/api/code-library/'+scheduled['id']+'/block-trigger').json()
    paused=client.patch('/api/code-library/'+scheduled['id']+'/block-trigger',json=dict(revision=1,trigger_revision=status['revision'],enabled=False,pause_runs=True))
    assert paused.status_code==200,paused.text
    with connection(user['id']) as db:
        assert db.execute('SELECT resolved FROM notifications WHERE id=%s',(current['value']['approval_notice_id'],)).fetchone()['resolved']


@pytest.mark.usefixtures('isolated_database')
def test_producer_hold_rejects_new_work_and_preserves_pause_cancel(request):
    client,_=account();item=entry(client,plan(dict(kind='text',text='Hold'),node('approval'),node('notify')))
    url,run,_=start(client,item)
    # The native Code owner reads the operator hold from its own process environment.
    native=request.getfixturevalue('rust_server');native.rust_env['LUMEN_CODE_EVENTS']='false';native.rust_restart()
    assert client.post(url,json=dict(revision=1,testing=True,idempotency_key=str(uuid4()))).status_code==503
    assert client.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='next')).status_code==503
    paused=advance(client,url,run,'pause');assert paused['state']=='paused'
    assert advance(client,url,paused,'cancel')['state']=='cancelled'


@pytest.mark.usefixtures('isolated_database')
def test_folder_explanation_observes_event_filter_and_is_honest_when_unknown(monkeypatch,tmp_path):
    from test_code_folder_triggers import prepared,source
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,_,watched,sample,_=prepared();chosen=source(watched,sample);chosen['trigger']['event']='created'
    item=entry(client,plan(chosen,node('notify')));path='/api/code-library/'+item['id']+'/event-test'
    for event,expected in (('created',True),('changed',False)):
        response=client.post(path,json=dict(revision=1,event=dict(event=event)))
        assert response.status_code==200,response.text
        assert response.json()['matched'] is expected and not response.json()['qualified']
    unknown=client.post(path,json=dict(revision=1)).json()
    assert unknown['matched'] is None and unknown['requires_full_test']


def test_capabilities_describe_real_connectors_and_optional_subfolders():
    from server.code_blocks import capabilities
    value=capabilities();text=str(value)
    assert 'pasted data, not inbox/calendar connectors' not in text and 'No subfolders' not in text
    assert 'recursive:true' in text and 'event-catalog/event-sources' in text


@pytest.mark.usefixtures('isolated_database')
def test_native_goal_creation_uses_exact_code_and_tasks_grants():
    from code_fixtures import credential
    from code_fixtures import grant_native
    client,user=account()
    phone,profile,_=credential((client,user),'mobile',['code','tasks'])
    response=phone.post('/api/code-library/creation-plan',json=dict(goal='Prüfe gewählten Inhalt',idempotency_key=uuid4().hex))
    assert response.status_code==200,response.text
    task=response.json();path='/api/code-library/creation-plan/'+task['id']
    assert phone.get(path).status_code==409  # authentic pending proposal, no fabricated completion
    grant_native(client,profile['device_id'],['code'])
    assert phone.get(path).status_code==403
    assert phone.post('/api/code-library/creation-plan',json=dict(goal='Denied',idempotency_key=uuid4().hex)).status_code==403
    grant_native(client,profile['device_id'],['tasks'])
    assert phone.get(path).status_code==403


@pytest.mark.usefixtures('isolated_database')
@pytest.mark.parametrize('mode',['task_status','task_created','material'])
def test_project_filters_only_start_for_the_selected_real_project_change(mode):
    from test_projects import collection,create,save
    from test_code_triggers_v3 import test_saved,due
    from datetime import datetime,timedelta,timezone
    client,user=account();project=collection(client)
    parent=create(client,project['id'],project['id'],'Selected goal')
    task=create(client,project['id'],parent['id'],'Existing task','manual')
    project=client.get('/api/project-collections/'+project['id']).json()['project']
    source=dict(kind='project',project_id=project['id'],revision=project['revision'],trigger=dict(kind='project',event=mode))
    item=entry(client,plan(source,node('save_note','Only '+mode)))
    test_saved(client,item);assert enable(client,item).status_code==200
    # A title-only change advances the cursor, never masquerades as any of the
    # selected task/material event types.
    response=client.put('/api/project-collections/'+project['id'],json=dict(revision=project['revision'],title='Renamed',notes='',archived=False))
    assert response.status_code==200,response.text
    now=datetime.now(timezone.utc);due(item,now);tick(now)
    assert all(r['testing'] for r in client.get('/api/code-library/'+item['id']+'/block-runs').json())
    if mode=='task_status':assert save(client,project['id'],task,done=True).status_code==200
    elif mode=='task_created':create(client,project['id'],parent['id'],'A real new task','manual')
    else:
        note=client.post('/api/documents',json=dict(title='Real material',body='Material',ai_allowed=True)).json()
        linked=client.post('/api/project-collections/'+project['id']+'/links',json=dict(revision=response.json()['revision'],kind='note',resource_id=note['id']))
        assert linked.status_code==200,linked.text
    due(item,now)
    for offset in range(4):tick(now+timedelta(seconds=offset))
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM documents WHERE title=%s',('Only '+mode,)).fetchone()['n']==1


@pytest.mark.usefixtures('isolated_database')
@pytest.mark.parametrize('change',['subtree_move','membership'])
def test_recursive_scope_rechecks_subtree_and_source_rights_before_output(monkeypatch,tmp_path,change):
    from test_code_folder_triggers import prepared,source,folder,upload,poll,live_runs,revoke_project_source
    from test_code_triggers_v3 import test_saved
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,target,sample,_=prepared(project_source=change=='membership');child=folder(client,'Authorized child',target['id'])
    chosen=source(target,sample);chosen['trigger']['recursive']=True
    item=entry(client,plan(chosen,node('save_note','Never after subtree removal')))
    test_saved(client,item);assert enable(client,item).status_code==200
    upload(client,child,'new.txt',b'Pending child source');poll(item,count=1)
    assert live_runs(user,item)[0]['cursor']==1
    if change=='subtree_move':
        outside=folder(client,'Outside scope')
        moved=client.patch('/api/file-folders/'+child['id'],json=dict(name=child['name'],parent_id=outside['id'],revision=child['revision'],trashed=False))
        assert moved.status_code==200,moved.text
    else:
        revoke_project_source(user,target)
    poll(item)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM documents WHERE author_id=%s AND title='Never after subtree removal'",(user['id'],)).fetchone()
        assert db.execute('SELECT state FROM code_block_runs WHERE entry_id=%s AND NOT testing',(item['id'],)).fetchone()['state']=='failed'


@pytest.mark.usefixtures('isolated_database')
def test_legacy_folder_rebind_is_atomic_and_capable_editor_can_change_source(monkeypatch,tmp_path):
    import copy,json
    from test_code_folder_triggers import prepared,source,folder,upload,poll
    from test_code_management import payload
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,target,sample,_=prepared();chosen=source(target,sample);chosen['trigger'].update(event='created',recursive=True)
    item=entry(client,plan(chosen,node('approval'),node('save_note','Preserved action')))
    url,test,_=start(client,item,True)
    test=advance(client,url,test);test=advance(client,url,test);test=advance(client,url,test,'approve');test=advance(client,url,test)
    assert test['state']=='completed' and enable(client,item).status_code==200
    upload(client,target,'pending.txt',b'Pending protected input');poll(item,count=3)
    base='/api/code-library/'+item['id'];before=client.get(base).json();trigger=client.get(base+'/block-trigger').json()
    pending=next(r for r in client.get(url).json() if not r['testing']);assert pending['state']=='waiting_approval'
    other=folder(client,'Newly selected folder');other_sample=upload(client,other,'sample.txt',b'Explicit new sample')
    # Exact old Web chooseFolder replacement shape: it drops event/recursive.
    old_web=copy.deepcopy(json.loads(before['definition']['flow']))
    old_web['nodes'][0]['config']=json.dumps(source(other,other_sample))
    body=payload(before,definition={**before['definition'],'flow':json.dumps(old_web)})
    denied=client.put(base,json=body);assert denied.status_code==409,denied.text
    assert client.get(base).json()==before and client.get(base+'/block-trigger').json()==trigger
    assert next(r for r in client.get(url).json() if r['id']==pending['id'])==pending
    # Formatting is not a source change; intentional action/title edits retain it.
    actions=copy.deepcopy(json.loads(before['definition']['flow']))
    actions['nodes'][0]['config']=json.dumps(chosen,indent=2,sort_keys=True)
    actions['nodes'][-1]['title']='Updated action title'
    edited=client.put(base,json=payload(before,definition={**before['definition'],'flow':json.dumps(actions)}))
    assert edited.status_code==200,edited.text
    assert json.loads(json.loads(edited.json()['definition']['flow'])['nodes'][0]['config'])==chosen
    assert client.put(base,json={**body,'event_settings_version':1}).status_code==409
    changed=client.put(base,json={**body,'revision':edited.json()['revision'],'event_settings_version':1})
    assert changed.status_code==200,changed.text
    assert json.loads(json.loads(changed.json()['definition']['flow'])['nodes'][0]['config'])==source(other,other_sample)


@pytest.mark.parametrize('source',[
    dict(kind='file',ref=None,trigger=dict(kind='note',event='changed')),
    dict(kind='message',trigger=dict(kind='message')),
    dict(kind='calendar',trigger=dict(kind='calendar')),
    dict(kind='text',trigger=dict(kind='service')),
    dict(kind='project',trigger=dict(kind='project',event='task_created')),
])
def test_legacy_source_guard_covers_all_extended_kinds_and_project_events(source):
    import json
    from fastapi import HTTPException
    from server.code_event_sources import guard_legacy_edit
    before=json.dumps(plan(source,node('notify')));after=json.dumps(plan(dict(kind='text',text='Reset'),node('notify')))
    with pytest.raises(HTTPException) as rejected:guard_legacy_edit(before,after,None)
    assert rejected.value.status_code==409
    guard_legacy_edit(before,after,1)
