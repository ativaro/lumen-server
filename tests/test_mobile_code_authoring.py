"""Real mobile credentials, original-device proofs and exact manual candidates."""
from uuid import UUID, uuid4

import pytest
from rust_tool_fixture import drive_tools as drive_tools
from fastapi import HTTPException
from server import code_app_access
import native_worker as task_execution
from server.db import connection
from code_fixtures import case, grant_native
from code_fixtures import credential


def tool(phone):
    response = phone.post('/api/code-library', json={'kind':'tool','title':'Lumen Test','definition':{'prompt':'Antworte kurz.'}})
    assert response.status_code == 200, response.text
    return response.json()


def test_mobile_tool_keeps_mobile_origin_and_executes_with_saved_grants(case, monkeypatch, drive_tools):
    phone, user, _ = credential(case, 'mobile', ['code','tasks'])
    with connection(user['id']) as db:
        db.execute('SELECT lumen_lock_code_workflow_device(%s,NULL)', (user['device_id'],))
    entry = tool(phone)
    response = phone.post('/api/code-library/'+entry['id']+'/runs', json={
        'revision':entry['revision'],'input':'Testeingabe','idempotency_key':str(uuid4()),'target':'server'})
    assert response.status_code == 200, response.text
    task = response.json()
    with connection(user['id']) as db:
        principal = code_app_access.device(db, user)
        assert 'desktop_app' not in principal and 'device_kind' not in principal
    with connection() as db:
        assert db.execute('SELECT kind FROM devices WHERE id=%s',(user['device_id'],)).fetchone()['kind']=='mobile'
    monkeypatch.setattr(task_execution, 'respond', lambda *args: '{"action":"answer","text":"Mobile Ergebnis"}')
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    task_execution.execute(UUID(task['id']))
    response=phone.get('/api/tasks/'+task['id'])
    assert response.status_code==200,response.text
    assert response.json()['state']=='completed' and response.json()['result']=='Mobile Ergebnis'


def test_mobile_code_revocation_and_regrant_never_revives_old_task(case, monkeypatch):
    phone,user,_=credential(case,'mobile',['code','tasks'])
    entry=tool(phone)
    response=phone.post('/api/code-library/'+entry['id']+'/runs',json={'revision':1,'input':'Test','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    grant_native(case[0],user['device_id'],['tasks'])
    grant_native(case[0],user['device_id'],['code','tasks'])
    monkeypatch.setattr(task_execution,'respond',lambda *args:pytest.fail('Revoked original grant must not reach a model'))
    task_execution.execute(UUID(response.json()['id']))
    with connection() as db:
        current=db.execute('SELECT state,result FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        assert current['state']=='cancelled' and not current['result']


def test_mobile_routine_run_is_bound_to_exact_schedule_revision(case,monkeypatch):
    phone,user,_=credential(case,'mobile',['code','tasks'])
    response=phone.post('/api/routines',json={'name':'Lumen Wochenblick','kind':'summary','prompt':'Fasse kurz zusammen.'})
    assert response.status_code==200,response.text
    routine=response.json();body={'revision':routine['revision'],'idempotency_key':str(uuid4())}
    response=phone.post('/api/routines/'+routine['id']+'/runs',json=body)
    assert response.status_code==200,response.text
    task=response.json()
    assert phone.post('/api/routines/'+routine['id']+'/runs',json=body).json()['id']==task['id']
    with connection() as db:db.execute('UPDATE routines SET revision=revision+1 WHERE id=%s',(routine['id'],))
    monkeypatch.setattr(task_execution,'respond',lambda *args:pytest.fail('Changed routine must not reach model'))
    task_execution.execute(UUID(task['id']))
    with connection() as db:
        current=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert current['state']=='cancelled' and not current['result']
