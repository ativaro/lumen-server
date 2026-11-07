"""Paired readers keep independent task/source grants on shared project operations."""
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_projects import collection, create, save
from test_project_sync import paired
from test_rust_api import rust_server as rust_server


def test_native_paired_activity_and_history_require_separate_grants(rust_server):
    owner,user=account()
    project=collection(owner)['id']
    note=owner.post('/api/documents',json={'title':'Project note','body':'Private body','ai_allowed':True}).json()
    version=owner.get('/api/project-collections/'+project).json()['project']['revision']
    owner.post('/api/project-collections/'+project+'/links',json={'revision':version,'kind':'note','resource_id':note['id']}).raise_for_status()
    parent=create(owner,project,project,'Preparation')
    item=create(owner,project,parent['id'],'Analysis','analysis')
    item=save(owner,project,item,goal='Summarize the selected evidence.').json()
    task=owner.post(f"/api/projects/{project}/items/{item['id']}/runs",json={'revision':item['revision'],'request_id':str(uuid4())})
    task.raise_for_status()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Synthetic result' WHERE id=%s",(task.json()['id'],))
    limited,_=paired(owner,['projects'])
    reader,device=paired(owner,['projects','tasks'])
    path='/bridge/projects/'+project
    assert rust_server.get(path+'/activity',headers=dict(limited.headers)).status_code==403
    runpath=path+f"/items/{item['id']}/runs"
    assert rust_server.get(runpath,headers=dict(limited.headers)).status_code==403
    history=rust_server.get(runpath,headers=dict(reader.headers))
    assert history.status_code==200,history.text
    assert history.json()==reader.get(runpath).json()
    activity=rust_server.get(path+'/activity',headers=dict(reader.headers))
    assert activity.status_code==200,activity.text
    assert activity.json()==reader.get(path+'/activity').json()
    assert activity.json()['notes']==[]
    full,_=paired(owner,['projects','tasks','notes','drive'])
    activity=rust_server.get(path+'/activity',headers=dict(full.headers))
    assert activity.status_code==200,activity.text
    assert activity.json()==full.get(path+'/activity').json()
    assert activity.json()['notes'][0]['id']==note['id']
    assert 'Private body' not in activity.text
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device['id'],))
    assert rust_server.get(runpath,headers=dict(reader.headers)).status_code in (401,403)


def test_native_paired_source_picker_uses_current_project_and_note_grants(rust_server):
    owner,_=account()
    project=collection(owner)['id']
    note=owner.post('/api/documents',json={'title':'Source','body':'No body in picker','ai_allowed':True}).json()
    version=owner.get('/api/project-collections/'+project).json()['project']['revision']
    owner.post('/api/project-collections/'+project+'/links',json={'revision':version,'kind':'note','resource_id':note['id']}).raise_for_status()
    device,_=paired(owner,['projects','notes'])
    path='/bridge/project-collections/'+project+'/question-sources'
    result=rust_server.get(path,headers=dict(device.headers))
    assert result.status_code==200,result.text
    assert result.json()==device.get(path).json()
    assert 'No body in picker' not in result.text
    outsider,_=account()
    foreign,_=paired(outsider,['projects','notes'])
    assert rust_server.get(path,headers=dict(foreign.headers)).status_code==404


def test_native_paired_creation_run_and_schedule_keep_independent_task_grant(rust_server):
    owner,user=account()
    project=collection(owner)['id']
    restricted,_=paired(owner,['projects'])
    client,_=paired(owner,['projects','tasks'])
    path='/bridge/projects/'+project
    request={'id':str(uuid4()),'parent_id':project,'kind':'initiative','title':'Paired plan'}
    parent=rust_server.post(path+'/items',headers=dict(restricted.headers),json=request)
    assert parent.status_code==200,parent.text
    assert rust_server.post(path+'/items',headers=dict(restricted.headers),json=request).json()==parent.json()
    assert rust_server.post(path+'/items',headers=dict(restricted.headers),json={**request,'title':'Different'}).status_code==409
    child={**request,'id':str(uuid4()),'parent_id':parent.json()['id'],'kind':'analysis','title':'Paired analysis'}
    item=rust_server.post(path+'/items',headers=dict(client.headers),json=child)
    assert item.status_code==200,item.text
    item=save(owner,project,item.json(),goal='Produce an evidence-based summary.').json()
    route=path+'/items/'+item['id']
    config={'revision':item['revision'],'enabled':True}
    assert rust_server.post(route+'/automation',headers=dict(restricted.headers),json=config).status_code==403
    configured=rust_server.post(route+'/automation',headers=dict(client.headers),json=config)
    assert configured.status_code==200,configured.text
    assert configured.json()['enabled']
    command={'revision':item['revision'],'request_id':str(uuid4())}
    assert rust_server.post(route+'/runs',headers=dict(restricted.headers),json=command).status_code==403
    queued=rust_server.post(route+'/runs',headers=dict(client.headers),json=command)
    assert queued.status_code==200,queued.text
    replay=rust_server.post(route+'/runs',headers=dict(client.headers),json=command)
    assert replay.status_code==200,replay.text
    assert all(replay.json()[key]==value for key,value in queued.json().items())
    assert client.post(route+'/runs',json=command).json()==replay.json()
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM outbox WHERE task_id=%s',(queued.json()['id'],)).fetchone()['n']==1


def test_native_paired_edit_and_archive_replay_do_not_repeat_mutations(rust_server):
    owner,user=account()
    project=collection(owner)['id']
    client,_=paired(owner,['projects'])
    path='/bridge/projects/'+project+'/items/'+project
    restored=rust_server.post(path+'/archive',headers=dict(client.headers),json={'revision':0,'archived':False})
    assert restored.status_code==200 and restored.json()['revision']==0,restored.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_items WHERE project_id=%s',(project,)).fetchone()['n']==0
    request={'revision':0,'title':'Paired edited title','notes':'Notes from the paired client'}
    changed=rust_server.post(path,headers=dict(client.headers),json=request)
    assert changed.status_code==200,changed.text
    replay=rust_server.post(path,headers=dict(client.headers),json=request)
    assert replay.status_code==200,replay.text
    assert replay.json()['revision']==changed.json()['revision']
    assert replay.json()==client.post(path,json=request).json()
    assert rust_server.post(path,headers=dict(client.headers),json={**request,'notes':'Stale changed notes'}).status_code==409
    archive={'revision':changed.json()['revision'],'archived':True}
    first=rust_server.post(path+'/archive',headers=dict(client.headers),json=archive)
    assert first.status_code==200,first.text
    again=rust_server.post(path+'/archive',headers=dict(client.headers),json=archive)
    assert again.status_code==200,again.text
    assert again.json()['revision']==first.json()['revision']
    assert again.json()==client.post(path+'/archive',json=archive).json()
    assert rust_server.post(path+'/archive',headers=dict(client.headers),json={**archive,'archived':False}).status_code==409
