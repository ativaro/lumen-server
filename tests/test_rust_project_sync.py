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
