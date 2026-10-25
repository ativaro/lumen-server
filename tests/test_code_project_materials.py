import json
from uuid import uuid4
from pathlib import Path
import pytest
from fastapi import HTTPException
from server import worker
from server.db import connection
from test_code_project_runs import case as _case
from test_code_project_agent import workspace as _workspace

case = _case
workspace = _workspace


def note(client, text='Selected material: Saturday picnic.'):
    response = client.post('/api/documents', json={'title': 'Lumen build material', 'body': text, 'ai_allowed': True})
    assert response.status_code == 200, response.text
    value = response.json()
    return {'id': value['id'], 'kind': 'note', 'revision': value['revision'], 'mode': 'reference'}


def start(case, refs, key=None, mode='plan', client=None):
    return (client or case[0]).post('/api/code-library/'+case[4]['id']+'/coding-runs', json={
        'prompt': 'Use only the selected material.', 'entry_revision': 1, 'repo_revision': 1,
        'mode': mode, 'attachments': refs, 'idempotency_key': key or uuid4().hex})


@pytest.mark.parametrize('channel', ['browser', 'code', 'mobile'])
def test_selected_context_reaches_model_and_foreign_context_is_rejected(case, workspace, monkeypatch, channel):
    from test_code_project_readers import credential
    ref = note(case[0])
    foreign = note(case[2], 'Private foreign content')
    areas = ['code', 'tasks', 'artifacts', 'notes'] + (['memory'] if channel == 'code' else [])
    client, _, _ = credential(case, channel, areas)
    assert start(case, [foreign], client=client).status_code == 404
    key = uuid4().hex
    response = start(case, [ref], key, client=client)
    assert response.status_code == 200, response.text
    run = response.json()
    assert start(case, [ref], key, client=client).json()['run_id'] == run['run_id']
    assert start(case, [], key, client=client).status_code == 409
    seen = []
    def respond(task, context, check, progress=None):
        seen.append(context)
        assert 'Selected material: Saturday picnic.' in context and 'Private foreign content' not in context
        return json.dumps({'action': 'answer', 'text': 'Plan uses the selected picnic source.'})
    monkeypatch.setattr(worker, 'respond', respond)
    worker.execute(run['task_id'])
    assert len(seen) == 1
    assert case[0].get('/api/tasks/'+run['task_id']).json()['state'] == 'completed'
    followup = start(case, []).json()
    rounds = []
    def with_history(task, context, check, progress=None):
        assert 'Plan uses the selected picnic source.' in context
        rounds.append(1)
        changed = case[0].patch('/api/documents/'+ref['id'], json={
            'revision': ref['revision'], 'title': 'Lumen build material', 'body': 'Selected material: Saturday picnic.', 'ai_allowed': False})
        assert changed.status_code == 200
        return json.dumps({'action': 'tool', 'tool': 'lumen_code_files', 'arguments': {}})
    monkeypatch.setattr(worker, 'respond', with_history)
    worker.execute(followup['task_id'])
    assert rounds == [1]


def test_replaced_reference_invalidates_origin_and_source_withdrawal_stops_model(case, workspace, monkeypatch):
    ref = note(case[0])
    other = note(case[0], 'Different source')
    response = start(case, [ref])
    assert response.status_code == 200, response.text
    run = response.json()
    with connection() as db:
        from psycopg.types.json import Jsonb
        db.execute('UPDATE tasks SET attachments=%s WHERE id=%s', (Jsonb([{**other, 'title': 'Lumen build material'}]), run['task_id']))
    assert case[0].get('/api/tasks/'+run['task_id']).status_code == 403
    with connection() as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (run['task_id'],))
    fresh = start(case, [ref]).json()
    rounds = []
    def respond(task, context, check, progress=None):
        assert 'Selected material: Saturday picnic.' in context
        rounds.append(1)
        changed = case[0].patch('/api/documents/'+ref['id'], json={
            'revision': ref['revision'], 'title': 'Lumen build material', 'body': 'Selected material: Saturday picnic.', 'ai_allowed': False})
        assert changed.status_code == 200, changed.text
        return json.dumps({'action': 'tool', 'tool': 'lumen_code_files', 'arguments': {}})
    monkeypatch.setattr(worker, 'respond', respond)
    worker.execute(fresh['task_id'])
    assert rounds == [1]
    with connection() as db:
        assert db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (fresh['run_id'],)).fetchone()['result_snapshot'] is None
    with pytest.raises(HTTPException):
        worker.execute(fresh['task_id'])


def test_existing_empty_build_origin_proof_survives_material_contract(case):
    migrations = Path(__file__).parents[1] / 'server' / 'migrations'
    old = (migrations / '158_ownership_cutover.sql').read_text()
    begin = old.index('CREATE OR REPLACE FUNCTION public.lumen_code_project_contract(')
    old = old[begin:old.index('$function$;', begin)+len('$function$;')]
    new = (migrations / '160_code_project_run_mode.sql').read_text()
    new = new[new.index('CREATE OR REPLACE FUNCTION'):]
    with connection() as db:
        db.execute(old)
    key = uuid4().hex
    response = start(case, [], key, mode='build')
    assert response.status_code == 200, response.text
    run = response.json()
    with connection() as db:
        before = db.execute('SELECT contract_hash FROM code_project_origins WHERE run_id=%s', (run['run_id'],)).fetchone()['contract_hash']
        db.execute(new)
        current = db.execute('''SELECT lumen_code_project_contract(r,t,e) AS proof FROM code_project_runs r
            JOIN tasks t ON t.id=r.task_id JOIN code_library e ON e.id=r.entry_id WHERE r.id=%s''', (run['run_id'],)).fetchone()['proof']
    assert before == current
    assert case[0].get('/api/tasks/'+run['task_id']).status_code == 200
    assert start(case, [], key, mode='build').json()['run_id'] == run['run_id']
