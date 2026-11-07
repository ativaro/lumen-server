"""Native project execution queues one task and preserves its material and result scope."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_projects import collection, create, save
from test_rust_api import auth, rust_server as rust_server


def example():
    owner,user=account()
    project=collection(owner)['id']
    parent=create(owner,project,project,'Plan')
    item=create(owner,project,parent['id'],'Compare sources','analysis')
    return owner,user,project,parent,item


def test_native_project_run_replay_result_history_and_source_context(rust_server):
    owner,user,project,parent,item=example()
    note=owner.post('/api/documents',json={'title':'Material','body':'Exact evidence','ai_allowed':True}).json()
    root=owner.get('/api/projects/'+project).json()['project']
    saved=save(owner,project,root,notes='Project notes',attachments=[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':'copy'}])
    assert saved.status_code==200,saved.text
    parent=save(owner,project,parent,notes='Section notes').json()
    item=save(owner,project,item,goal='An evidence-based comparison').json()
    path='/api/projects/'+project+'/items/'+item['id']+'/runs'
    request={'revision':item['revision'],'request_id':str(uuid4())}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:rust_server.post(path,headers=auth(owner),json=request),range(4)))
    assert all(r.status_code==200 for r in results),[(r.status_code,r.text) for r in results]
    task=results[0].json()
    assert all(r.json()['id']==task['id'] for r in results)
    assert 'Project notes' in task['prompt'] and 'Section notes' in task['prompt']
    assert task['attachments'][0]['text']=='Exact evidence'
    assert owner.post(path,json=request).json()['id']==task['id']
    via_queue=owner.post('/api/tasks',json={'prompt':task['prompt'],'attachments':[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':'copy'}],'idempotency_key':'project:'+request['request_id']})
    assert via_queue.status_code==200,via_queue.text
    assert via_queue.json()['id']==task['id']
    assert rust_server.post(path,headers=auth(owner),json={**request,'request_id':str(uuid4())}).status_code==409
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM outbox WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
        db.execute("UPDATE tasks SET state='completed',result='Compared' WHERE id=%s",(task['id'],))
    native=rust_server.get(path,headers=auth(owner))
    assert native.status_code==200,native.text
    assert native.json()==owner.get(path).json()
    assert len(native.json()[0]['snapshot'])==3
    # A Python-created run also replays through the native route with its existing receipt.
    another={**request,'request_id':str(uuid4())}
    created=owner.post(path,json=another)
    assert created.status_code==200,created.text
    replay=rust_server.post(path,headers=auth(owner),json=another)
    assert replay.status_code==200,replay.text
    assert replay.json()==owner.post(path,json=another).json()


def test_native_run_dependencies_and_read_permissions(rust_server):
    owner,user,project,parent,item=example()
    reader,person=account()
    outsider,_=account()
    first=create(owner,project,parent['id'],'Complete this first','manual')
    item=save(owner,project,item,goal='Review materials',depends=[first['id']]).json()
    path='/api/projects/'+project+'/items/'+item['id']+'/runs'
    request={'revision':item['revision'],'request_id':str(uuid4())}
    assert rust_server.post(path,headers=auth(owner),json=request).status_code==409
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,person['id']))
    assert rust_server.post(path,headers=auth(reader),json=request).status_code in (403,404)
    assert rust_server.get(path,headers=auth(outsider)).status_code==404
    save(owner,project,first,done=True).raise_for_status()
    result=rust_server.post(path,headers=auth(owner),json=request)
    assert result.status_code==200,result.text
    assert rust_server.get(path,headers=auth(reader)).json()==[]
    assert rust_server.post(path,headers=auth(owner),json={**request,'revision':item['revision']+1}).status_code==409


def test_native_run_has_no_queue_side_effect_when_source_was_revoked(rust_server):
    owner,user,project,parent,item=example()
    note=owner.post('/api/documents',json={'title':'Private note','body':'NEVER_PUBLISH','ai_allowed':True}).json()
    item=save(owner,project,item,goal='Compare',attachments=[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':'reference'}]).json()
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
    path='/api/projects/'+project+'/items/'+item['id']+'/runs'
    response=rust_server.post(path,headers=auth(owner),json={'revision':item['revision'],'request_id':str(uuid4())})
    assert response.status_code==403,response.text
    assert 'NEVER_PUBLISH' not in response.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0
        assert db.execute('SELECT count(*) AS n FROM project_runs WHERE project_id=%s',(project,)).fetchone()['n']==0
