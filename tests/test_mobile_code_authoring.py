"""Real mobile credentials, original-device proofs and exact manual candidates."""
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from server import worker, code_app_access
from server.db import connection
from test_code_project_runs import case, grant_native
from test_code_project_agent import workspace
from test_code_project_readers import credential


def tool(phone):
    response = phone.post('/api/code-library', json={'kind':'tool','title':'Lumen Test','definition':{'prompt':'Antworte kurz.'}})
    assert response.status_code == 200, response.text
    return response.json()


def test_mobile_tool_keeps_mobile_origin_and_executes_with_saved_grants(case, monkeypatch):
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
    monkeypatch.setattr(worker, 'respond', lambda *args: '{"action":"answer","text":"Mobile Ergebnis"}')
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    worker.execute(UUID(task['id']))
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
    monkeypatch.setattr(worker,'respond',lambda *args:pytest.fail('Revoked original grant must not reach a model'))
    worker.execute(UUID(response.json()['id']))
    with connection() as db:
        current=db.execute('SELECT state,result FROM tasks WHERE id=%s',(response.json()['id'],)).fetchone()
        assert current['state']=='cancelled' and not current['result']


def test_manual_mobile_files_are_exact_replay_safe_and_require_explicit_apply(case,workspace,monkeypatch):
    phone,user,_=credential(case,'mobile',['code','tasks','artifacts'])
    base='/api/code-library/'+case[4]['id']
    body={'entry_revision':1,'repo_revision':1,'prompt':'Exakte manuelle Änderung prüfen.','idempotency_key':uuid4().hex,
          'files':{'main.py':'value=3\n','README.md':'Manuell und exakt.\n'}}
    result=phone.post(base+'/source-drafts',json=body)
    assert result.status_code==200,result.text
    run=result.json()
    assert phone.post(base+'/source-drafts',json=body).json()['run_id']==run['run_id']
    assert phone.post(base+'/source-drafts',json={**body,'files':{'main.py':'different'}}).status_code==409
    monkeypatch.setattr(worker,'respond',lambda *args:pytest.fail('Manual files must not enter an LLM'))
    worker.execute(UUID(run['task_id']))
    reviewed=phone.get(base+'/coding-runs/'+run['run_id'],params={'entry_revision':1})
    assert reviewed.status_code==200,reviewed.text
    candidate=reviewed.json()
    assert candidate['files']==body['files']
    assert candidate['manifest']['test']['operation']=='not_run'
    apply={'entry_revision':1,'repo_revision':1,'sha256':candidate['manifest']['source_sha256']}
    assert phone.post(base+'/coding-runs/'+run['run_id']+'/apply',json=apply).status_code==409
    result=phone.post(base+'/coding-runs/'+run['run_id']+'/apply',json={**apply,'confirm_unverified':True})
    assert result.status_code==200,result.text
    saved=phone.get(base+'/sources',params={'entry_revision':1})
    assert saved.status_code==200 and saved.json()['files']==body['files']


def test_manual_snapshot_is_part_of_immutable_origin_contract(case,workspace):
    phone,user,_=credential(case,'mobile',['code','tasks','artifacts'])
    base='/api/code-library/'+case[4]['id']
    response=phone.post(base+'/source-drafts',json={'entry_revision':1,'repo_revision':1,'prompt':'Prüfen','idempotency_key':uuid4().hex,'files':{'main.py':'value=4'}})
    assert response.status_code==200,response.text
    with connection() as db:
        db.execute('UPDATE code_project_runs SET manual_snapshot=NULL WHERE id=%s',(response.json()['run_id'],))
    with connection(user['id']) as db,pytest.raises(HTTPException) as denied:
        from server.code_project_runs import origin
        origin(db,UUID(response.json()['run_id']))
    assert denied.value.status_code==403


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
    monkeypatch.setattr(worker,'respond',lambda *args:pytest.fail('Changed routine must not reach model'))
    worker.execute(UUID(task['id']))
    with connection() as db:
        current=db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert current['state']=='cancelled' and not current['result']
