"""Project to-do contracts keep Code and notification permissions separate."""
from datetime import datetime, timedelta, timezone

from database import connection
from test_auth import account
from test_projects import collection
from test_project_checklist import task, edit
from test_rust_api import rust_server as rust_server, auth


def listed(client,project,identity):
    return next(i for i in client.get('/api/projects/'+project).json()['items'] if i['id']==identity)


def test_project_task_reads_match_personal_reminders_and_current_code(rust_server):
    owner,user=account()
    reader,person=account()
    outsider,_=account()
    project=collection(owner)['id']
    item=task(owner,project)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Saved action','definition':{'prompt':'Use the given inputs.'}}).json()
    item=edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision']).json()
    base='/api/project-collections/'+project+'/tasks'
    due=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
    response=reader.put(base+'/'+item['id']+'/reminder',json={'revision':item['revision'],'due':due,'phone':False})
    assert response.status_code==200,response.text
    for client in (owner,reader):
        for path in (base,base+'/'+item['id']):
            actual=rust_server.get(path,headers=auth(client))
            assert actual.status_code==200,actual.text
            assert actual.json()==client.get(path).json()
    hidden=rust_server.get(base,headers=auth(outsider))
    assert hidden.status_code==404
    saved=edit(owner,project,item,done=True)
    assert saved.status_code==200,saved.text
    actual=rust_server.get(base+'/'+item['id'],headers=auth(reader))
    assert actual.json()==reader.get(base+'/'+item['id']).json()
    assert actual.json()['reminder'] is None
    # The action never reveals the owning account's private Code definition to a project reader.
    assert actual.json()['action']=={'available':False}


def test_native_project_task_create_retry_and_parent_rules(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    owner,_=account()
    project=collection(owner)['id']
    base='/api/project-collections/'+project+'/tasks'
    body={'id':str(uuid4()),'title':'  To do 漢字  '}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:rust_server.post(base,headers=auth(owner),json=body),range(2)))
    assert all(r.status_code==200 for r in results),[r.text for r in results]
    item=results[0].json()
    assert item==results[1].json()==owner.get(base+'/'+body['id']).json()
    assert item['title']=='To do 漢字' and item['action'] is None and item['last_action'] is None
    saved=edit(owner,project,item,notes='Keep my later edit')
    assert saved.status_code==200,saved.text
    retried=rust_server.post(base,headers=auth(owner),json=body)
    assert retried.json()['notes']=='Keep my later edit'
    hierarchy='/api/projects/'+project+'/items'
    for kind in ('research','analysis','automation'):
        removed=rust_server.post(hierarchy,headers=auth(owner),json={'id':str(uuid4()),'parent_id':project,'kind':kind,'title':'Removed kind'})
        assert removed.status_code==422,removed.text
    parent=rust_server.post(hierarchy,headers=auth(owner),json={'id':str(uuid4()),'parent_id':project,'kind':'initiative','title':'Section'})
    assert parent.status_code==200,parent.text
    nested=rust_server.post(hierarchy,headers=auth(owner),json={'id':str(uuid4()),'parent_id':parent.json()['id'],'kind':'initiative','title':'Nested section'})
    assert nested.status_code==400,nested.text
    child=rust_server.post(hierarchy,headers=auth(owner),json={'id':str(uuid4()),'parent_id':parent.json()['id'],'kind':'manual','title':'Step'})
    assert child.status_code==200,child.text
    assert child.json()['attachments']==[] and 'code_entry_id' not in child.json()
    refs=owner.get('/api/project-collections/'+project).json()['links']
    assert len(refs)==2 and all(r['kind']=='project_task' for r in refs)


def test_native_task_edit_keeps_text_and_uses_code_only_as_a_link(rust_server):
    owner,_=account()
    other,_=account()
    project=collection(owner)['id']
    item=task(owner,project)
    base='/api/project-collections/'+project+'/tasks/'+item['id']
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Action','definition':{'prompt':'Review inputs.'}}).json()
    foreign=other.post('/api/code-library',json={'kind':'tool','title':'Private','definition':{'prompt':'Private'}}).json()
    body={'revision':item['revision'],'title':'  Updated  ','notes':'one\n\n\n\ntwo','done':True,'due':'2026-11-08','code_entry_id':tool['id'],'code_revision':tool['revision']}
    with connection() as db:
        before=db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']
    hidden=rust_server.put(base,headers=auth(owner),json={**body,'code_entry_id':foreign['id']})
    assert hidden.status_code==404,hidden.text
    stale=rust_server.put(base,headers=auth(owner),json={**body,'code_revision':tool['revision']+1})
    assert stale.status_code==409,stale.text
    saved=rust_server.put(base,headers=auth(owner),json=body)
    assert saved.status_code==200,saved.text
    assert saved.json()==owner.get(base).json()
    assert saved.json()['notes']=='one\n\n\n\ntwo' and saved.json()['done']
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']==before
    old=rust_server.put(base,headers=auth(owner),json=body)
    assert old.status_code==409
    for wrong in ({'due':'not-a-date'},{'code_entry_id':None},{'title':' '},{'extra':'field'}):
        result=rust_server.put(base,headers=auth(owner),json={**body,'revision':saved.json()['revision'],**wrong})
        assert result.status_code==422,result.text


def test_native_task_trash_is_recoverable_and_resolves_only_its_reminder(rust_server):
    owner,_=account()
    project=collection(owner)['id']
    item=task(owner,project)
    base='/api/project-collections/'+project+'/tasks'
    due=(datetime.now(timezone.utc)+timedelta(hours=2)).isoformat()
    notice=owner.put(base+'/'+item['id']+'/reminder',json={'revision':item['revision'],'due':due,'phone':False})
    assert notice.status_code==200,notice.text
    path=base+'/'+item['id']+'/archive'
    archived=rust_server.patch(path,headers=auth(owner),json={'revision':item['revision'],'archived':True})
    assert archived.status_code==200,archived.text
    assert archived.json()['archived'] and archived.json()['reminder'] is None
    assert owner.get(base).json()['items']==[]
    assert owner.get(base,params={'trashed':True}).json()['items'][0]['id']==item['id']
    restored=rust_server.patch(path,headers=auth(owner),json={'revision':archived.json()['revision'],'archived':False})
    assert restored.status_code==200,restored.text
    assert not restored.json()['archived'] and restored.json()['reminder'] is None
    assert restored.json()==owner.get(base+'/'+item['id']).json()


def test_item_retry_does_not_reveal_withdrawn_attachment(rust_server):
    from test_projects import create as planned, save
    owner,_=account()
    project=collection(owner)['id']
    parent=planned(owner,project,project,'Section')
    item=planned(owner,project,parent['id'],'Step','manual')
    note=owner.post('/api/documents',json={'title':'Withdrawn source','body':'Private','ai_allowed':True}).json()
    changed=save(owner,project,item,attachments=[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':'reference'}])
    assert changed.status_code==200,changed.text
    with connection() as db:
        db.execute('UPDATE documents SET deleted=true WHERE id=%s',(note['id'],))
    replay=rust_server.post('/api/projects/'+project+'/items',headers=auth(owner),json={'id':item['id'],'parent_id':parent['id'],'kind':'manual','title':item['title']})
    assert replay.status_code==200,replay.text
    assert replay.json()['attachments'][0]['available'] is False
    assert 'Withdrawn source' not in replay.text
    assert {**replay.json(),'state':'open'}==listed(owner,project,item['id'])
    empty=collection(owner)['id']
    archived=rust_server.patch('/api/projects/'+empty+'/items/'+empty+'/archive',headers=auth(owner),json={'revision':0,'archived':True})
    assert archived.status_code==200,archived.text
    assert archived.json()['revision']==1 and archived.json()['archived']


def test_project_window_task_code_grant_is_current(rust_server):
    from test_desktop_app_scopes import grant_all, app_client
    owner,user,device,native=grant_all()
    access='/api/devices/'+device['id']+'/data-access'
    grant=owner.get(access).json()
    owner.put(access,json={'areas':['projects','notes','code','tasks'],'revision':grant['revision']}).raise_for_status()
    project=collection(owner)['id']
    item=task(owner,project)
    tool=owner.post('/api/code-library',json={'kind':'tool','title':'Scoped action','definition':{'prompt':'Review the selected input.'}}).json()
    item=edit(owner,project,item,code_entry_id=tool['id'],code_revision=tool['revision']).json()
    path='/api/project-collections/'+project+'/tasks/'+item['id']
    window=app_client(native,user,device,'projects')
    actual=rust_server.get(path,headers=auth(window))
    assert actual.status_code==200,actual.text
    assert actual.json()==window.get(path).json()
    assert actual.json()['action']['available']
    grant=owner.get(access).json()
    owner.put(access,json={'areas':['projects','notes','tasks'],'revision':grant['revision']}).raise_for_status()
    window=app_client(native,user,device,'projects')
    actual=rust_server.get(path,headers=auth(window))
    assert actual.json()==window.get(path).json()
    assert actual.json()['action']=={'available':False}
    body={k:actual.json()[k] for k in ('revision','title','notes','done','due','code_entry_id','code_revision')}
    body['done']=True
    saved=rust_server.put(path,headers=auth(window),json=body)
    assert saved.status_code==200 and saved.json()['done'],saved.text


def test_project_overview_has_same_flat_metadata_and_independent_sources(rust_server):
    from test_projects import create as planned, save
    owner,user=account()
    reader,person=account()
    project=collection(owner)['id']
    path='/api/projects/'+project
    empty=rust_server.get(path,headers=auth(owner))
    assert empty.status_code==200,empty.text
    assert empty.json()==owner.get(path).json()
    parent=planned(owner,project,project,'Section')
    item=planned(owner,project,parent['id'],'Step','manual')
    note=owner.post('/api/documents',json={'title':'Source','body':'Never include this body','ai_allowed':True}).json()
    changed=save(owner,project,item,attachments=[{'id':note['id'],'kind':'note','revision':note['revision'],'mode':'reference'}])
    assert changed.status_code==200,changed.text
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    owner.post('/api/project-collections/'+project+'/links',json={'revision':owner.get('/api/project-collections/'+project).json()['project']['revision'],'kind':'note','resource_id':note['id']}).raise_for_status()
    for client in (owner,reader):
        actual=rust_server.get(path,headers=auth(client))
        assert actual.status_code==200,actual.text
        assert actual.json()==client.get(path).json()
        assert 'Never include this body' not in actual.text
    from test_project_sync import paired
    native,_=paired(owner,['projects'])
    snapshot=rust_server.get('/bridge/projects/'+project,headers=dict(native.headers))
    assert snapshot.status_code==200,snapshot.text
    assert snapshot.json()==native.get('/bridge/projects/'+project).json()


def test_project_overview_full_page_budget(rust_server, record_property):
    import json
    import time
    from psycopg.types.json import Jsonb
    owner,user=account()
    project=collection(owner)['id']
    first=task(owner,project)
    note=owner.post('/api/documents',json={'title':'Common source','body':'not transmitted','ai_allowed':True}).json()
    refs=[{'id':note['id'],'kind':'note','revision':note['revision'],'mode':'reference','title':'Common source'}]
    with connection() as db:
        db.execute("UPDATE project_items SET attachments=%s WHERE id=%s",(Jsonb(refs),first['id']))
        db.execute("INSERT INTO project_items(id,project_id,parent_id,kind,title,attachments) SELECT gen_random_uuid(),%s,%s,'manual','Large project '||n::text,%s FROM generate_series(1,998)n",(project,project,Jsonb(refs)))
    path='/api/projects/'+project
    timings=[]
    for _ in range(6):
        started=time.monotonic()
        response=rust_server.get(path,headers=auth(owner))
        timings.append(time.monotonic()-started)
        assert response.status_code==200,response.text[:200]
    started=time.monotonic()
    expected=owner.get(path)
    baseline=time.monotonic()-started
    assert expected.status_code==200,expected.text[:200]
    assert response.json()==expected.json()
    assert len(response.json()['items'])==999 and 'not transmitted' not in response.text
    record_property('project_full_page_profile',json.dumps({'items':999,'references':999,'native_ms':[round(x*1000,2) for x in timings],'python_ms':round(baseline*1000,2),'environment':'local HTTP debug binary; UI/WAN excluded'}))
    assert max(timings)<2.0


def test_native_planned_item_edit_checks_graph_and_manual_completion(rust_server):
    from test_projects import create as planned
    owner,_=account()
    reader,user=account()
    project=collection(owner)['id']
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,user['id']))
    section=planned(owner,project,project,'Section')
    first=planned(owner,project,section['id'],'First','manual')
    second=planned(owner,project,section['id'],'Second','manual')
    def native(item,client=owner,**changes):
        return rust_server.put('/api/projects/'+project+'/items/'+item['id'],headers=auth(client),json={**item,**changes})
    linked=native(second,depends=[first['id'],first['id']],notes='Preserve\n\n\nnewlines',due='2026-11-12')
    assert linked.status_code==200,linked.text
    second=linked.json()
    assert second['depends']==[first['id']] and second['notes']=='Preserve\n\n\nnewlines'
    assert native(first,depends=[second['id']]).status_code==400
    assert native(first,depends=[first['id']]).status_code==400
    assert native(second,done=True).status_code==409
    assert native(second,reader,notes='Forbidden').status_code in (403,404)
    done=native(first,done=True)
    assert done.status_code==200,done.text
    done=native(second,done=True)
    assert done.status_code==200,done.text
    assert {**done.json(),'state':'completed'}==listed(owner,project,second['id'])
    without_due={k:v for k,v in done.json().items() if k!='due'}
    preserved=native(without_due,notes='Keep due date')
    assert preserved.status_code==200,preserved.text
    assert preserved.json()['due']=='2026-11-12'
    root=owner.get('/api/projects/'+project).json()['project']
    assert native(root,depends=[first['id']]).status_code==400
    assert native(root,notes='Project goal').status_code==200


def test_native_item_source_prepare_and_stale_source_edit(rust_server):
    from test_projects import create as planned
    owner,_=account()
    project=collection(owner)['id']
    section=planned(owner,project,project,'Section')
    item=planned(owner,project,section['id'],'Step','manual')
    note=owner.post('/api/documents',json={'title':'Evidence','body':'Private source','ai_allowed':True}).json()
    path='/api/projects/'+project+'/items/'+item['id']
    source={'id':note['id'],'kind':'note','revision':note['revision'],'mode':'copy'}
    saved=rust_server.put(path,headers=auth(owner),json={**item,'attachments':[source]})
    assert saved.status_code==200,saved.text
    item=saved.json()
    assert item['attachments'][0]['title']=='Evidence'
    assert 'text' not in item['attachments'][0]
    assert {**item,'state':'open'}==listed(owner,project,item['id'])
    with connection() as db:
        db.execute('UPDATE documents SET deleted=true WHERE id=%s',(note['id'],))
    edited=rust_server.put(path,headers=auth(owner),json={**item,'notes':'May still edit my own notes'})
    assert edited.status_code==200,edited.text
    assert not edited.json()['attachments'][0]['available']
    again=rust_server.put(path,headers=auth(owner),json={**edited.json(),'attachments':[{**source,'mode':'reference'}]})
    assert again.status_code==404,again.text
