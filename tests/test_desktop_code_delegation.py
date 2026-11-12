"""A saved Code automation delegates exact device grants, not a borrowed UI cookie."""
from uuid import UUID, uuid4
import json

import pytest
from fastapi import HTTPException

from server.db import connection
from server.code_app_access import REVISION
from code_clock import tick
from test_desktop_app_scopes import app_client, grant_all
from test_code_block_v3 import node, plan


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


def test_saved_automation_can_continue_after_ui_cookie_expires():
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Ergebnis'},node('save_note','Lumen delegierte Notiz')))
    run=begin(user,actor,item,testing=False)
    assert run['value'][REVISION]>0 and run['value']['device_id']==device['id']
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",(actor['csrf'],))
    run=next_step(user,item,run)
    run=next_step(user,item,run)
    assert run['state']=='completed',run
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Lumen delegierte Notiz'").fetchone()['n']==1
    assert next_step(user,item,run)['state']=='completed'
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Lumen delegierte Notiz'").fetchone()['n']==1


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
    from server.task_execution import execute
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Eingabe'},node('ai','Fasse die Eingabe zusammen.')))
    run=begin(user,actor,item)
    run=next_step(user,item,run)
    run=next_step(user,item,run)
    identity=UUID(run['value']['steps'][run['cursor']]['task_id'])
    monkeypatch.setattr('server.task_execution.respond',lambda *args:'{"text":"Lumen geprüft"}')
    execute(identity)
    with connection(user['id']) as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(identity,)).fetchone()['state']=='completed'
    run=next_step(user,item,run)
    assert run['state']=='completed'


def test_saved_task_is_guarded_inside_the_shared_publication_transaction():
    from server.desktop_app_tasks import lock,Denied
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Eingabe'},node('ai','Fasse die Eingabe zusammen.')))
    run=begin(user,actor,item)
    run=next_step(user,item,run)
    run=next_step(user,item,run)
    identity=UUID(run['value']['steps'][run['cursor']]['task_id'])
    with connection(user['id']) as db:
        assert lock(db,identity) is True
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    assert owner.put(path,json={'areas':['code','notes'],'revision':before['revision']}).status_code==200
    with pytest.raises(Denied):
        with connection(user['id']) as db:
            lock(db,identity)


def revoke_and_regrant(owner,device):
    path='/api/devices/'+device['id']+'/data-access'
    before=owner.get(path).json()
    removed=owner.put(path,json={'areas':['notes'],'revision':before['revision']})
    assert removed.status_code==200,removed.text
    assert owner.put(path,json={'areas':['code','tasks','notes','notifications'],
                               'revision':removed.json()['revision']}).status_code==200


def null_saved_revision(user,run):
    with connection(user['id']) as db:
        return db.execute("UPDATE code_block_runs SET value=jsonb_set(value,ARRAY[%s],'null'::jsonb) WHERE id=%s RETURNING *",
                          (REVISION,run['id'])).fetchone()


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
    from server.task_execution import execute
    owner,user,device,native,client,actor=environment()
    item=stored(owner,user,plan({'kind':'text','text':'Lumen Eingabe'},node('ai','Fasse zusammen.')))
    run=next_step(user,item,begin(user,actor,item))
    run=next_step(user,item,run)
    identity=UUID(run['value']['steps'][run['cursor']]['task_id'])
    null_saved_revision(user,run)
    revoke_and_regrant(owner,device)
    calls=[]
    monkeypatch.setattr('server.task_execution.respond',lambda *args:calls.append(True) or '{"text":"Kein neuer Zugriff"}')
    execute(identity)
    assert calls==[]
    with connection(user['id']) as db:
        row=db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s',(identity,)).fetchone()
        assert row['state']=='cancelled' and not row['result'] and row['artifact_id'] is None


@pytest.mark.parametrize('revision',[None,True,False,0,-1,1.0,'1'])
def test_run_rejects_invalid_stored_revision_before_fresh_device_lookup(monkeypatch,revision):
    from server import code_app_access
    monkeypatch.setattr(code_app_access,'device',lambda *args:pytest.fail('Stored provenance must not request fresh authority'))
    with pytest.raises(HTTPException) as error:
        code_app_access.run_actor(object(),{'owner_id':uuid4(),'value':{REVISION:revision,'device_id':str(uuid4())}}, {})
    assert error.value.status_code==403
