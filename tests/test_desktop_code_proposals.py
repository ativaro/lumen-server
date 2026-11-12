"""Existing Code goal and automation proposal UI use device-bound pure tasks."""
from uuid import UUID,uuid4
import json

from server.db import connection
from test_desktop_code_delegation import environment
from test_desktop_code_http import create
from test_code_block_v3 import node,plan
import pytest


def test_goal_recommendation_has_real_worker_result_and_explicit_review(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    body={'goal':'Prüfe den ausgewählten Text.','idempotency_key':str(uuid4())}
    response=code.post('/api/code-library/creation-plan',json=body)
    assert response.status_code==200,response.text
    task=response.json()
    assert code.post('/api/code-library/creation-plan',json=body).json()['id']==task['id']
    expected={'kind':'tool','title':'Lumen prüfen','prompt':'Prüfe den Text.','reason':'Wiederverwendbar','checks':['Offene Punkte nennen']}
    monkeypatch.setattr('server.task_execution.respond',lambda *args:json.dumps(expected))
    execute(UUID(task['id']))
    result=code.get('/api/code-library/creation-plan/'+task['id'])
    assert result.status_code==200,result.text
    assert result.json()==expected
    assert code.get('/api/tasks/'+task['id']).json()['can_control'] is False
    assert code.get('/api/code-library').json()['items']==[]


def test_automation_first_proposal_and_stop_use_same_pure_task_contract(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    body={'request':'Speichere den Text als Notiz.','idempotency_key':str(uuid4())}
    response=code.post('/api/code-library/block-proposal',json=body)
    assert response.status_code==200,response.text
    task=response.json()
    assert code.post('/api/code-library/block-proposal',json=body).json()['id']==task['id']
    expected=plan({'kind':'text','text':''},node('save_note','Lumen Ergebnis'))
    monkeypatch.setattr('server.task_execution.respond',lambda *args:json.dumps(expected))
    execute(UUID(task['id']))
    parsed=code.get('/api/code-library/block-proposal/'+task['id'])
    assert parsed.status_code==200,parsed.text
    assert parsed.json()['version']==3
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Lumen Ergebnis'").fetchone()
        assert not db.execute('SELECT 1 FROM code_library').fetchone()
    pending=code.post('/api/code-library/block-proposal',json={**body,'idempotency_key':str(uuid4())}).json()
    stopped=code.post('/api/tasks/'+pending['id']+'/cancel',json={})
    assert stopped.status_code==200 and stopped.json()['state']=='cancelled',stopped.text


def test_existing_entry_proposal_remains_a_draft_until_user_saves(monkeypatch):
    from server.task_execution import execute
    owner,user,device,native,code,actor=environment()
    item=create(code,plan({'kind':'text','text':'Lumen Daten'},node('save_note','Lumen alt')))
    base='/api/code-library/'+item['id']
    response=code.post(base+'/block-proposal',json={'request':'Auch benachrichtigen.','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    task=response.json()
    expected=plan({'kind':'text','text':''},node('notify',title='Lumen Nachricht'))
    monkeypatch.setattr('server.task_execution.respond',lambda *args:json.dumps(expected))
    execute(UUID(task['id']))
    result=code.get(base+'/block-proposal/'+task['id'],params={'revision':item['revision']})
    assert result.status_code==200,result.text
    fresh=code.get(base).json()
    assert fresh['definition']==item['definition'] and fresh['revision']==item['revision']
    assert code.post(base+'/block-preview',json={'revision':item['revision']}).status_code==200


def test_code_can_neither_cancel_an_unrelated_task_nor_skip_its_tasks_grant():
    owner,user,device,native,code,actor=environment()
    unrelated=owner.post('/api/tasks',json={'prompt':'Unrelated conversation','idempotency_key':str(uuid4())}).json()
    assert code.post('/api/tasks/'+unrelated['id']+'/cancel',json={}).status_code==404
    owner,user,device,native,code,actor=environment(('code','notes'))
    response=code.post('/api/code-library/creation-plan',json={'goal':'No implicit tasks grant','idempotency_key':str(uuid4())})
    assert response.status_code==403,response.text


@pytest.mark.parametrize('field,value',[('tools_enabled',True),('kind','assistant')])
def test_invalid_bound_plan_never_falls_back_to_ordinary_entry_task_reads(field,value):
    from psycopg import sql
    owner,user,device,native,code,actor=environment()
    item=create(code,plan({'kind':'text','text':'Lumen'},node('notify')))
    response=code.post('/api/code-library/'+item['id']+'/block-proposal',json={
        'request':'Lumen Entwurf','idempotency_key':str(uuid4())})
    assert response.status_code==200,response.text
    task=response.json()
    with connection(user['id']) as db:
        db.execute(sql.SQL('UPDATE tasks SET {}=%s WHERE id=%s').format(sql.Identifier(field)),(value,UUID(task['id'])))
    result=code.get('/api/tasks/'+task['id'])
    assert result.status_code==403,result.text
