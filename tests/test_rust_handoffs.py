"""Generation-bound transfer receipts across the real native HTTP boundary."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from uuid import uuid4
import pytest

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body


def example(owner):
    device=owner.post('/api/devices',json={'name':'Synthetic handoff receiver'}).json()
    created=owner.post('/api/tasks',json=body()).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Original answer' WHERE id=%s",(created['id'],))
    task=owner.get('/api/tasks/'+created['id']).json()
    return device,task


def transfer(task,target,**changes):
    return {'revision':task['revision'],'target':target,'checkpoint':'Weiter mit geprüftem Stand 🔎','idempotency_key':str(uuid4()),**changes}


def test_native_handoff_is_one_receipt_and_preserves_old_generation(rust_server):
    owner,_=account()
    device,task=example(owner)
    path='/api/tasks/'+task['id']
    request=transfer(task,device['id'])
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:rust_server.post(path+'/handoff',headers=auth(owner),json=request),range(4)))
    assert all(r.status_code==200 for r in results),[(r.status_code,r.text) for r in results]
    receipt=results[0].json()
    assert len({r.json()['id'] for r in results})==1
    assert receipt['request_hash']==hashlib.sha256(json.dumps(request,sort_keys=True).encode()).hexdigest()
    assert receipt['generation']==2 and receipt['source']=='server' and receipt['target']==device['id']
    assert rust_server.post(path+'/handoff',headers=auth(owner),json={**request,'checkpoint':'Changed'}).status_code==409
    current=owner.get(path).json()
    assert current['state']=='waiting_device' and current['generation']==2 and current['result']==''
    assert current['checkpoint']==request['checkpoint'] and current['handoff_hops']==1
    assert rust_server.get(path+'/handoffs',headers=auth(owner)).json()==owner.get(path+'/handoffs').json()


def test_native_handoff_rechecks_destination(rust_server):
    owner,_=account()
    other,_=account()
    device,task=example(owner)
    foreign=other.post('/api/devices',json={'name':'Other owner'}).json()
    path='/api/tasks/'+task['id']+'/handoff'
    assert rust_server.post(path,headers=auth(other),json=transfer(task,device['id'])).status_code==404
    assert rust_server.post(path,headers=auth(owner),json=transfer(task,foreign['id'])).status_code==403
    assert rust_server.post(path,headers=auth(owner),json=transfer(task,'server')).status_code==403
    assert owner.delete('/api/devices/'+device['id']).status_code==200
    assert rust_server.post(path,headers=auth(owner),json=transfer(task,device['id'])).status_code==403
    assert owner.get('/api/tasks/'+task['id']).json()['generation']==1


def test_native_handoff_requires_current_checkpoint_and_limits_hops(rust_server):
    owner,_=account()
    device,task=example(owner)
    path='/api/tasks/'+task['id']
    assert rust_server.post(path+'/handoff',headers=auth(owner),json=transfer(task,device['id'],revision=task['revision']+1)).status_code==409
    for hop in range(4):
        with connection() as db:
            db.execute("UPDATE tasks SET state='paused' WHERE id=%s",(task['id'],))
        task=owner.get(path).json()
        target=device['id'] if hop%2==0 else 'server'
        result=rust_server.post(path+'/handoff',headers=auth(owner),json=transfer(task,target))
        assert result.status_code==200,result.text
    with connection() as db:
        db.execute("UPDATE tasks SET state='paused' WHERE id=%s",(task['id'],))
    task=owner.get(path).json()
    assert rust_server.post(path+'/handoff',headers=auth(owner),json=transfer(task,device['id'])).status_code==409


@pytest.mark.parametrize('mode',['reference','copy'])
def test_native_handoff_obeys_revoked_reference_but_retains_authorized_copy(rust_server,mode):
    owner,_=account()
    device=owner.post('/api/devices',json={'name':'Synthetic receiver'}).json()
    note=owner.post('/api/documents',json={'title':'Selected note','body':'Source text','ai_allowed':True}).json()
    response=owner.post('/api/tasks',json=body(attachments=[{'kind':'note','id':note['id'],'revision':note['revision'],'mode':mode}]))
    response.raise_for_status()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Answer' WHERE id=%s",(response.json()['id'],))
    task=owner.get('/api/tasks/'+response.json()['id']).json()
    owner.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    result=rust_server.post('/api/tasks/'+task['id']+'/handoff',headers=auth(owner),json=transfer(task,device['id']))
    assert result.status_code==(403 if mode=='reference' else 200),result.text


def test_native_handoff_to_busy_receiver_does_not_deadlock(rust_server):
    owner,_=account()
    device,task=example(owner)
    with connection() as held:
        held.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE',(device['id'],))
        response=rust_server.post('/api/tasks/'+task['id']+'/handoff',headers=auth(owner),json=transfer(task,device['id']),timeout=1)
        assert response.status_code==503,response.text
    assert owner.get('/api/tasks/'+task['id']).json()['state']=='completed'
