"""Actual paired Code routes, durable clock dispatch and scoped task readback."""
from datetime import datetime, timedelta, timezone
from uuid import UUID,uuid4
import json

from server.db import connection
from server.code_clock import default
from test_desktop_code_delegation import environment
from test_code_block_v3 import node,plan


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


def test_actual_clock_dispatch_continues_after_ui_expiry_and_keeps_original_device():
    from server.code_block_triggers import tick
    owner,user,device,native,code,actor=environment()
    day=(datetime.now(timezone.utc)+timedelta(days=2)).date().isoformat()
    source={'kind':'text','text':'Lumen geplant','trigger':{'kind':'clock','timezone':'Europe/Zurich',
            'clock':{**default(),'kind':'once','date':day,'time':'12:00'}}}
    item=create(code,plan(source,node('save_note','Lumen Uhrzeit Ergebnis')))
    run_to_completion(code,item)
    base='/api/code-library/'+item['id']+'/block-trigger'
    trigger_response=code.get(base)
    assert trigger_response.status_code==200,trigger_response.text
    trigger=trigger_response.json()
    enabled=code.patch(base,json={'revision':item['revision'],'trigger_revision':trigger['revision'],'enabled':True})
    assert enabled.status_code==200,enabled.text
    row=enabled.json()
    assert row['device_id']==device['id'] and row['device_revision']>0 and row['desktop_bound'] is True
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(actor['csrf'],))
    due=datetime.fromisoformat(row['next_run'])+timedelta(seconds=1)
    for offset in range(5):tick(due+timedelta(seconds=offset))
    with connection(user['id']) as db:
        actual=db.execute("SELECT * FROM code_block_runs WHERE entry_id=%s AND NOT testing",(UUID(item['id']),)).fetchone()
        assert actual['state']=='completed',actual
        assert actual['value']['device_id']==device['id'] and actual['value']['desktop_code_revision']==row['device_revision']
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Lumen Uhrzeit Ergebnis'").fetchone()['n']==1
        assert db.execute('SELECT enabled FROM code_block_triggers WHERE entry_id=%s',(UUID(item['id']),)).fetchone()['enabled'] is False


def test_clock_does_not_revive_when_original_grant_is_removed_and_regranted():
    from server.code_block_triggers import tick
    owner,user,device,native,code,actor=environment()
    source={'kind':'text','text':'Lumen geplant','trigger':{'kind':'clock','timezone':'Europe/Zurich',
            'clock':{**default(),'kind':'interval','minutes':60}}}
    item=create(code,plan(source,node('save_note','Lumen blockierter Zeitplan')))
    run_to_completion(code,item)
    base='/api/code-library/'+item['id']+'/block-trigger'
    trigger_response=code.get(base)
    assert trigger_response.status_code==200,trigger_response.text
    trigger=trigger_response.json()
    enabled=code.patch(base,json={'revision':item['revision'],'trigger_revision':trigger['revision'],'enabled':True})
    assert enabled.status_code==200,enabled.text
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    removed=owner.put(path,json={'areas':['notes'],'revision':before['revision']}).json()
    assert owner.put(path,json={'areas':['code','tasks','notes','notifications'],'revision':removed['revision']}).status_code==200
    due=datetime.fromisoformat(enabled.json()['next_run'])+timedelta(seconds=1)
    tick(due)
    with connection(user['id']) as db:
        state=db.execute('SELECT enabled,error FROM code_block_triggers WHERE entry_id=%s',(UUID(item['id']),)).fetchone()
        assert not state['enabled'] and state['error']
        assert not db.execute("SELECT 1 FROM code_block_runs WHERE entry_id=%s AND NOT testing",(UUID(item['id']),)).fetchone()
        assert not db.execute("SELECT 1 FROM documents WHERE title='Lumen blockierter Zeitplan'").fetchone()


def test_code_task_readback_is_limited_to_the_code_collection(monkeypatch):
    from server.worker import execute
    owner,user,device,native,code,actor=environment()
    item=create(code,plan({'kind':'text','text':'Lumen Daten'},node('ai','Fasse zusammen.')))
    base='/api/code-library/'+item['id']+'/block-runs'
    run=code.post(base,json={'revision':item['revision'],'idempotency_key':str(uuid4())}).json()
    for _ in range(2):
        response=code.post(base+'/'+run['id'],json={'revision':run['revision'],'action':'next'})
        assert response.status_code==200,response.text
        run=response.json()
    identity=run['value']['steps'][run['cursor']]['task_id']
    monkeypatch.setattr('server.worker.respond',lambda *args:'{"text":"Lumen Ergebnis"}')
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


def test_explicitly_desktop_bound_trigger_cannot_dispatch_with_null_revision():
    import pytest
    from fastapi import HTTPException
    from server.code_block_triggers import dispatch
    from test_desktop_code_delegation import revoke_and_regrant
    owner,user,device,native,code,actor=environment()
    source={'kind':'text','text':'Lumen geplant','trigger':{'kind':'clock','timezone':'Europe/Zurich',
            'clock':{**default(),'kind':'interval','minutes':60}}}
    item=create(code,plan(source,node('save_note','Lumen Nullzeitplan')))
    run_to_completion(code,item)
    base='/api/code-library/'+item['id']+'/block-trigger'
    trigger=code.get(base).json()
    enabled=code.patch(base,json={'revision':item['revision'],'trigger_revision':trigger['revision'],'enabled':True})
    assert enabled.status_code==200,enabled.text
    assert enabled.json()['desktop_bound'] is True
    from psycopg.errors import CheckViolation
    with pytest.raises(CheckViolation):
        with connection(user['id']) as db:
            db.execute('UPDATE code_block_triggers SET device_revision=NULL WHERE entry_id=%s',(UUID(item['id']),))
    revoke_and_regrant(owner,device)
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            entry=db.execute('SELECT * FROM code_library WHERE id=%s',(UUID(item['id']),)).fetchone()
            row=db.execute('SELECT * FROM code_block_triggers WHERE entry_id=%s',(UUID(item['id']),)).fetchone()
            malformed={**row,'desktop_bound':True,'device_revision':None}
            dispatch(db,entry,malformed,{'id':user['id']},row['next_run']+timedelta(seconds=1))
    assert error.value.status_code==403
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM code_block_runs WHERE entry_id=%s AND NOT testing',(UUID(item['id']),)).fetchone()
