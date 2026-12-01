"""Real mobile credentials, original-device proofs and exact manual candidates."""
from uuid import UUID, uuid4

import pytest
from rust_tool_fixture import drive_tools as drive_tools
from fastapi import HTTPException
import native_worker as task_execution
from database import connection
from code_fixtures import case, grant_native
from code_fixtures import credential


def tool(phone):
    response = phone.post('/api/code-library', json={'kind':'tool','title':'Lumen Test','definition':{'prompt':'Antworte kurz.'}})
    assert response.status_code == 200, response.text
    return response.json()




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
    response=phone.post('/api/routines',json={'name':'Lumen Wochenblick','kind':'assistant','prompt':'Fasse kurz zusammen.'})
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
