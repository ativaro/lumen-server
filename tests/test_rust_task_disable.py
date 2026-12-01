"""Stopping an automation fences the whole set of outstanding runs atomically."""
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body


def example():
    owner,user=account()
    routine=owner.post('/api/routines',json={'name':'Stop this schedule','kind':'assistant','prompt':'Synthetic summary'}).json()
    tasks=[owner.post('/api/tasks',json=body(kind='assistant')).json() for _ in range(3)]
    with connection() as db:
        for task,state in zip(tasks,['completed','running','waiting_device']):
            db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s,state=%s WHERE id=%s',(routine['id'],routine['revision'],state,task['id']))
    return owner,user,routine,tasks


def test_native_disable_cancels_pending_runs_and_keeps_completed_result(rust_server):
    owner,user,routine,tasks=example()
    url='/api/tasks/'+tasks[0]['id']+'/disable-automation'
    response=rust_server.post(url,headers=auth(owner),json={'revision':routine['revision']})
    assert response.status_code==200,response.text
    assert response.json()['state']=='completed' and response.json()['routine_enabled'] is False
    assert response.json()['current_routine_revision']==routine['revision']+1
    assert rust_server.post(url,headers=auth(owner),json={'revision':routine['revision']}).status_code==409
    assert [owner.get('/api/tasks/'+task['id']).json()['state'] for task in tasks]==['completed','cancelled','cancelled']
    with connection() as db:
        events=db.execute("SELECT kind,payload FROM events WHERE payload->>'id'=ANY(%s) AND kind IN ('routine.changed','task.changed')",([routine['id'],*[t['id'] for t in tasks]],)).fetchall()
    assert len(events)==3


def test_native_disable_requires_current_revision_and_owner(rust_server):
    owner,user,routine,tasks=example()
    other,_=account()
    url='/api/tasks/'+tasks[0]['id']+'/disable-automation'
    assert rust_server.post(url,headers=auth(other),json={'revision':routine['revision']}).status_code==404
    assert rust_server.post(url,headers=auth(owner),json={'revision':routine['revision']+1}).status_code==409
    assert rust_server.post(url,headers=auth(owner),json={'revision':0}).status_code==422
    assert owner.get('/api/tasks/'+tasks[1]['id']).json()['state']=='running'


def test_native_disable_rejects_missing_routine(rust_server):
    owner,_=account()
    task=owner.post('/api/tasks',json=body()).json()
    response=rust_server.post('/api/tasks/'+task['id']+'/disable-automation',headers=auth(owner),json={'revision':1})
    assert response.status_code==404,response.text


def test_native_disable_does_not_wait_on_concurrent_child_control(rust_server):
    owner,user,routine,tasks=example()
    url='/api/tasks/'+tasks[0]['id']+'/disable-automation'
    with connection() as blocker:
        blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE',(tasks[1]['id'],))
        result=rust_server.post(url,headers=auth(owner),json={'revision':routine['revision']},timeout=1)
        assert result.status_code==503,result.text
        assert owner.get('/api/tasks/'+tasks[2]['id']).json()['state']=='waiting_device'
    response=rust_server.post(url,headers=auth(owner),json={'revision':routine['revision']})
    assert response.status_code==200,response.text
