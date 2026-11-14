"""A native question binds current project sources before it publishes a runnable task."""
from uuid import uuid4

import pytest

from database import connection
import tool_dispatch as assistant_tools
from test_project_chat import setup, raw
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


@pytest.mark.parametrize('project_chat,purpose',[(False,'conversation'),(True,'conversation'),(True,'analysis'),(True,'research')])
def test_native_question_preserves_replay_and_model_source_boundary(rust_server,project_chat,purpose):
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']+'/questions'
    body={'request_id':str(uuid4()),'revision':project['revision'],'question':' Compare the source. ','sources':[{'kind':'note','id':note['id'],'revision':1}],'project_chat':project_chat,'purpose':purpose}
    result=rust_server.post(path,headers=auth(owner),json=body)
    assert result.status_code==200,result.text
    value=result.json()
    existing=owner.post(path,json=body)
    assert existing.status_code==200,existing.text
    assert value==existing.json()
    repeated=rust_server.post(path,headers=auth(owner),json=body)
    assert repeated.status_code==200,repeated.text
    assert repeated.json()==value
    task=raw(value['task']['id'])
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM outbox WHERE task_id=%s',(task['id'],)).fetchone()['n']==1
    if project_chat:
        from rust_tool_fixture import receipt, invoke_project_source
        with connection() as db:  # The catalogue belongs to a running turn.
            db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s",(task['id'],))
        task=raw(task['id'])
        names={row['name'] for row in assistant_tools.catalogue(task)}
        assert 'lumen_project_source_read' in names and 'lumen_notes_read' not in names
        arguments={'project_id':project['id']}
        source=assistant_tools.invoke(task,'lumen_project_read',arguments,receipt(task,'lumen_project_read',arguments))['sources'][0]
        assert source['id']==note['id'] and source['revision']==1
        other=owner.post('/api/documents',json={'title':'Outside','body':'Not a project source','ai_allowed':True}).json()
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            invoke_project_source(task,{'kind':'note','id':other['id'],'revision':1},uuid4())


def test_native_question_no_side_effect_with_revoked_or_outside_source(rust_server):
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']+'/questions'
    body={'request_id':str(uuid4()),'revision':project['revision'],'question':'Read it','project_chat':True,'sources':[{'kind':'note','id':note['id'],'revision':1}]}
    outside=owner.post('/api/documents',json={'title':'Outside','body':'Not linked','ai_allowed':True}).json()
    denied=rust_server.post(path,headers=auth(owner),json={**body,'sources':[{'kind':'note','id':outside['id'],'revision':1}]})
    assert denied.status_code==409,denied.text
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s',(note['id'],))
    denied=rust_server.post(path,headers=auth(owner),json=body)
    assert denied.status_code==403,denied.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE actor_id=%s',(user['id'],)).fetchone()['n']==0


def test_native_desktop_project_question_is_bound_and_readable(rust_server):
    from test_desktop_project_chat import environment
    owner,user,device,native,app,project,note=environment(('projects','tasks','notes','drive'))
    path='/api/project-collections/'+project['id']+'/questions'
    body={'request_id':str(uuid4()),'revision':project['revision'],'question':'Help with this project','project_chat':True,'sources':[]}
    result=rust_server.post(path,headers=auth(app),json=body)
    assert result.status_code==200,result.text
    task=result.json()['task']
    assert task['project_context']['id']==project['id']
    assert app.get('/api/tasks/'+task['id']).status_code==200
    replay=rust_server.post(path,headers=auth(app),json=body)
    assert replay.status_code==200,replay.text
    assert replay.json()==result.json()
    with connection() as db:
        assert db.execute('SELECT task_id FROM project_app_tasks WHERE task_id=%s',(task['id'],)).fetchone()
    other,_=account()
    assert other.get('/api/tasks/'+task['id']).status_code==404


def test_native_question_concurrent_retry_and_paired_capability(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from test_project_sync import paired
    owner,user,project,note=setup()
    path='/api/project-collections/'+project['id']+'/questions'
    body={'request_id':str(uuid4()),'revision':project['revision'],'question':'Inspect selected source','project_chat':True,'sources':[{'kind':'note','id':note['id'],'revision':'1'}]}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:rust_server.post(path,headers=auth(owner),json=body),range(4)))
    assert all(r.status_code==200 for r in results),[(r.status_code,r.text) for r in results]
    assert len({r.json()['task']['id'] for r in results})==1
    limited,_=paired(owner,['projects'])
    denied=rust_server.post('/bridge/project-collections/'+project['id']+'/questions',headers=dict(limited.headers),json={**body,'request_id':str(uuid4()),'sources':[]})
    assert denied.status_code==403,denied.text
    enabled,_=paired(owner,['projects','tasks'])
    version=owner.get('/api/project-collections/'+project['id']).json()['project']['revision']
    accepted=rust_server.post('/bridge/project-collections/'+project['id']+'/questions',headers=dict(enabled.headers),json={**body,'revision':version,'request_id':str(uuid4()),'sources':[]})
    assert accepted.status_code==200,accepted.text
    assert accepted.json()['task']['project_context']['id']==project['id']
