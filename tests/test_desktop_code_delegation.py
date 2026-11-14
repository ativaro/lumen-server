"""A saved Code automation delegates exact device grants, not a borrowed UI cookie."""
from uuid import UUID, uuid4
import json

import pytest
from fastapi import HTTPException

from database import connection
from code_clock import tick
from test_desktop_app_scopes import app_client, grant_all
from code_plans import node, plan


def environment(areas=('code','tasks','notes','notifications')):
    owner,user,device,native=grant_all()
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    saved=owner.put(path,json={'areas':list(areas),'revision':before['revision']})
    assert saved.status_code==200,saved.text
    client=app_client(native,user,device,'code')
    actor={**user,'device_kind':'desktop','device_id':UUID(device['id']),
           'desktop_app':'code','csrf':client.headers['X-Lumen-CSRF'],'capabilities':['code'],'client':client}
    return owner,user,device,native,client,actor


def stored(owner,user,value):
    entry=owner.post('/api/code-library',json={'kind':'automation','title':'Lumen Automation',
                     'definition':{'flow':json.dumps(value)}})
    assert entry.status_code==200,entry.text
    with connection(user['id']) as db:
        return db.execute('SELECT * FROM code_library WHERE id=%s',(entry.json()['id'],)).fetchone()


def begin(user,actor,item,testing=True):
    response=actor['client'].post('/api/code-library/'+str(item['id'])+'/block-runs',
                                  json=dict(revision=item['revision'],testing=testing,idempotency_key=str(uuid4())))
    if response.status_code!=200:raise HTTPException(response.status_code,response.json()['detail'])
    return response.json()


def next_step(user,item,run):
    """The worker clock continues the saved run without any UI session."""
    tick()
    with connection(user['id']) as db:
        return db.execute('SELECT * FROM code_block_runs WHERE id=%s',(UUID(str(run['id'])),)).fetchone()




def test_revoked_then_regranted_device_does_not_revive_a_saved_run():
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Ergebnis'},node('save_note','Lumen gesperrte Notiz')))
    run=begin(user,actor,item)
    run=next_step(user,item,run)
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    removed=owner.put(path,json={'areas':['notes'],'revision':before['revision']}).json()
    assert owner.put(path,json={'areas':['code','tasks','notes','notifications'],'revision':removed['revision']}).status_code==200
    run=next_step(user,item,run)
    assert run['state']=='failed' and run['value']['steps'][run['cursor']]['state']=='failed'
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Lumen gesperrte Notiz'").fetchone()


def test_workflow_needs_tasks_grant_in_addition_to_code():
    owner,user,device,native,client,actor=environment(('code','notes'))
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Ergebnis'},node('save_note','Lumen verweigert')))
    with pytest.raises(HTTPException) as error:
        begin(user,actor,item)
    assert error.value.status_code==403
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM code_block_runs WHERE entry_id=%s',(item['id'],)).fetchone()


def test_actual_worker_rechecks_original_device_before_publishing(monkeypatch):
    from native_worker import execute
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Eingabe'},node('ai','Fasse die Eingabe zusammen.')))
    run=begin(user,actor,item)
    run=next_step(user,item,run)
    run=next_step(user,item,run)
    identity=UUID(run['value']['steps'][run['cursor']]['task_id'])
    monkeypatch.setattr('native_worker.respond',lambda *args:'{"text":"Lumen geprüft"}')
    execute(identity)
    with connection(user['id']) as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(identity,)).fetchone()['state']=='completed'
    run=next_step(user,item,run)
    assert run['state']=='completed'




def revoke_and_regrant(owner,device):
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    removed=owner.put(path,json={'areas':['notes'],'revision':before['revision']})
    assert removed.status_code==200,removed.text
    assert owner.put(path,json={'areas':['code','tasks','notes','notifications'],
                               'revision':removed.json()['revision']}).status_code==200


# Restored after the R26 cleanup: these tests exercise the native owner.

REVISION = 'desktop_code_revision'


def null_saved_revision(user, run):
    with connection(user['id']) as db:
        return db.execute("UPDATE code_block_runs SET value=jsonb_set(value,ARRAY[%s],'null'::jsonb) WHERE id=%s RETURNING *",
                          (REVISION, run['id'])).fetchone()




def test_null_stored_revision_never_recaptures_regranted_authority_for_an_effect():
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Daten'},node('save_note','Lumen null verweigert')))
    run=next_step(user,item,begin(user,actor,item,testing=False))
    run=null_saved_revision(user,run)
    revoke_and_regrant(owner,device)
    run=next_step(user,item,run)
    assert run['state']=='failed',run['state']
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Lumen null verweigert'").fetchone()



def test_worker_never_recaptures_a_null_stored_revision_after_regrant(monkeypatch):
    from native_worker import execute
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Eingabe'},node('ai','Fasse zusammen.')))
    run=next_step(user,item,begin(user,actor,item))
    run=next_step(user,item,run)
    identity=UUID(run['value']['steps'][run['cursor']]['task_id'])
    null_saved_revision(user,run)
    revoke_and_regrant(owner,device)
    calls=[]
    monkeypatch.setattr('native_worker.respond',lambda *args:calls.append(True) or '{"text":"Kein neuer Zugriff"}')
    execute(identity)
    assert calls==[]
    with connection(user['id']) as db:
        row=db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s',(identity,)).fetchone()
        assert row['state']=='cancelled' and not row['result'] and row['artifact_id'] is None
