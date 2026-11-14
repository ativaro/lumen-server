"""Actual paired Code routes, durable clock dispatch and scoped task readback."""
from datetime import datetime, timedelta, timezone
from uuid import UUID,uuid4
import json

from database import connection
from test_desktop_code_delegation import environment
from code_plans import node,plan


def create(code,value):
    response=code.post('/api/code-library',json={'kind':'automation','title':'Lumen Ablauf',
                       'definition':{'flow':json.dumps(value)}})
    assert response.status_code==200,response.text
    return response.json()


def run_to_completion(code,item,testing=True):
    base='/api/code-library/'+item['id']+'/block-runs'
    key=str(uuid4())
    response=code.post(base,json={'revision':item['revision'],'testing':testing,'idempotency_key':key})
    assert response.status_code==200,response.text
    run=response.json()
    assert code.post(base,json={'revision':item['revision'],'testing':testing,'idempotency_key':key}).json()['id']==run['id']
    for _ in range(10):
        if run['state']=='completed':return run
        response=code.post(base+'/'+run['id'],json={'revision':run['revision'],'action':'next'})
        assert response.status_code==200,response.text
        run=response.json()
    raise AssertionError(run)


def test_actual_code_app_can_test_run_pause_and_cancel_without_task_bypass():
    owner,user,device,native,code,actor=environment()
    item=create(code,plan({'kind':'text','text':'Lumen Inhalt'},node('save_note','Lumen HTTP Ergebnis')))
    tested=run_to_completion(code,item)
    assert tested['testing'] is True
    completed=run_to_completion(code,item,testing=False)
    assert completed['testing'] is False
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Lumen HTTP Ergebnis'").fetchone()['n']==1
    assert code.post('/api/tasks',json={'prompt':'Not an automation','idempotency_key':str(uuid4())}).status_code==403
    base='/api/code-library/'+item['id']+'/block-runs'
    run=code.post(base,json={'revision':item['revision'],'idempotency_key':str(uuid4())}).json()
    paused=code.post(base+'/'+run['id'],json={'revision':run['revision'],'action':'pause'})
    assert paused.status_code==200 and paused.json()['state']=='paused'
    stopped=code.post(base+'/'+run['id'],json={'revision':paused.json()['revision'],'action':'cancel'})
    assert stopped.status_code==200 and stopped.json()['state']=='cancelled'






def test_code_task_readback_is_limited_to_the_code_collection(monkeypatch):
    from native_worker import execute
    owner,user,device,native,code,actor=environment()
    item=create(code,plan({'kind':'text','text':'Lumen Daten'},node('ai','Fasse zusammen.')))
    base='/api/code-library/'+item['id']+'/block-runs'
    run=code.post(base,json={'revision':item['revision'],'idempotency_key':str(uuid4())}).json()
    for _ in range(2):
        response=code.post(base+'/'+run['id'],json={'revision':run['revision'],'action':'next'})
        assert response.status_code==200,response.text
        run=response.json()
    identity=run['value']['steps'][run['cursor']]['task_id']
    monkeypatch.setattr('native_worker.respond',lambda *args:'{"text":"Lumen Ergebnis"}')
    execute(UUID(identity))
    response=code.get('/api/tasks/'+identity)
    assert response.status_code==200,response.text
    assert response.json()['state']=='completed' and response.json()['can_control'] is False
    unrelated=owner.post('/api/tasks',json={'prompt':'Private conversation','idempotency_key':str(uuid4())}).json()
    assert code.get('/api/tasks/'+unrelated['id']).status_code==404


def test_legacy_manual_blocks_keep_the_same_explicit_device_binding():
    owner,user,device,native,code,actor=environment()
    item=create(code,{'version':2,'nodes':[node('manual'),node('notify',title='Lumen V2 Nachricht')]})
    completed=run_to_completion(code,item,testing=False)
    assert completed['value']['device_id']==device['id'] and completed['value']['desktop_code_revision']>0
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE title='Lumen V2 Nachricht'").fetchone()['n']==1


