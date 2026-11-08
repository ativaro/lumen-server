"""Project to-dos delegate explicit actions to the existing Code task model."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import pytest
from server.db import connection
from test_auth import account
from test_projects import collection
from test_project_checklist import task,edit
from test_rust_api import rust_server as rust_server,auth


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
