"""Paired executors retain generation, lease and immutable result boundaries."""
from fastapi.testclient import TestClient
import pytest

from gateway_app import app
from server.db import connection
from test_auth import account
from test_rust_api import rust_server as rust_server
from test_rust_task_create import body


def example(owner):
    device=owner.post('/api/devices',json={'name':'Synthetic desktop executor'}).json()
    native=TestClient(app,headers={'Authorization':'Bearer '+device['token']})
    task=owner.post('/api/tasks',json=body(target=device['id'])).json()
    path='/bridge/tasks/'+task['id']
    return device,native,task,path


@pytest.mark.parametrize('text',['Native result 🔎',''])
def test_native_executor_preview_lease_and_idempotent_result(rust_server,text):
    owner,_=account()
    device,native,task,path=example(owner)
    headers={'Authorization':'Bearer '+device['token']}
    preview=rust_server.get(path+'/handoff',headers=headers)
    assert preview.status_code==200,preview.text
    assert preview.json()==native.get(path+'/handoff').json()
    claimed=native.post(path+'/claim',json={'generation':task['generation'],'revision':task['revision']})
    claimed.raise_for_status()
    generation={k:claimed.json()[k] for k in ('generation','revision')}
    assert rust_server.post(path+'/lease',headers=headers,json=generation).status_code==200
    payload={**generation,'result':text}
    response=rust_server.post(path+'/complete',headers=headers,json=payload)
    assert response.status_code==200,response.text
    assert rust_server.post(path+'/complete',headers=headers,json=payload).json()=={'ok':True,'replayed':True}
    assert rust_server.post(path+'/complete',headers=headers,json={**payload,'result':'Different'}).status_code==409
    result=owner.get('/api/tasks/'+task['id']).json()
    assert result['state']=='completed' and result['result']==text and result['artifact_id']
    downloaded=owner.get('/api/files/'+result['artifact_id']+'/content')
    assert downloaded.status_code==200 and downloaded.content==text.encode()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files WHERE id=%s",(result['artifact_id'],)).fetchone()['n']==1


def test_native_executor_pause_and_expired_lease_deny_late_results(rust_server):
    owner,_=account()
    device,native,task,path=example(owner)
    headers={'Authorization':'Bearer '+device['token']}
    claimed=native.post(path+'/claim',json={'generation':1,'revision':task['revision']}).json()
    generation={k:claimed[k] for k in ('generation','revision')}
    with connection() as db:
        db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s",(task['id'],))
    assert rust_server.post(path+'/lease',headers=headers,json=generation).status_code==410
    assert rust_server.post(path+'/complete',headers=headers,json={**generation,'result':'Late'}).status_code==409
    owner.post('/api/tasks/'+task['id']+'/pause').raise_for_status()
    response=rust_server.post(path+'/paused',headers=headers,json=generation)
    assert response.status_code==200,response.text
    assert owner.get('/api/tasks/'+task['id']).json()['state']=='paused'
    owner.delete('/api/devices/'+device['id']).raise_for_status()
    assert rust_server.get(path+'/handoff',headers=headers).status_code==401


def test_native_executor_large_revision_is_a_conflict_without_panicking(rust_server):
    owner,_=account()
    device,native,task,path=example(owner)
    headers={'Authorization':'Bearer '+device['token']}
    for action,extra in [('lease',{}),('paused',{}),('complete',{'result':'Too late'})]:
        response=rust_server.post(path+'/'+action,headers=headers,json={'generation':1,'revision':2**63-1,**extra})
        assert response.status_code==409,response.text
    assert rust_server.get('/readyz').status_code==204
