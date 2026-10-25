import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server import worker
from server.db import connection
from test_code_project_runs import case as _case, grant_native
from test_code_project_agent import workspace as _workspace, create, model_for
from test_code_project_preparation import path, head
from test_code_project_readers import credential

case = _case
workspace = _workspace


def continued(case, seed, key=None, mode='build'):
    return case[0].post('/api/code-library/'+case[4]['id']+'/coding-runs', json={
        'prompt': 'Add a second change without losing the first.', 'entry_revision': 1,
        'repo_revision': 1, 'seed_run_id': seed, 'mode': mode, 'idempotency_key': key or uuid4().hex})


def prepared(case, monkeypatch, client=None):
    run = create(case, client)
    model, _ = model_for(run['task_id'])
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(run['task_id'])
    return run


def test_followup_build_reads_unapplied_candidate_and_applies_combined_diff(case, workspace, monkeypatch):
    first = prepared(case, monkeypatch)
    key = uuid4().hex
    response = continued(case, first['run_id'], key)
    assert response.status_code == 200, response.text
    second = response.json()
    assert continued(case, first['run_id'], key).json()['run_id'] == second['run_id']
    def respond(task, context, check, progress=None):
        check()
        assert 'Files prepared' in context
        with connection() as db:
            calls = db.execute('SELECT result FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id', (task['id'],)).fetchall()
        if not calls:
            return json.dumps({'action': 'tool', 'tool': 'lumen_code_file_read', 'arguments': {'path': 'main.py'}})
        if len(calls) == 1:
            assert calls[0]['result']['text'] == 'value=2\n'
            return json.dumps({'action': 'tool', 'tool': 'lumen_code_file_write', 'arguments': {
                'path': 'main.py', 'text': 'value=3\n', 'expected_sha256': calls[0]['result']['sha256']}})
        return json.dumps({'action': 'answer', 'text': 'Both changes preserved.'})
    monkeypatch.setattr(worker, 'respond', respond)
    worker.execute(second['task_id'])
    result = case[0].get(path(case, {'id': second['run_id']}), params={'entry_revision': 1})
    assert result.status_code == 200, result.text
    value = result.json()
    assert value['files']['main.py'] == 'value=3\n'
    assert value['files']['README.md'] == 'A real prepared file.\n'
    assert '+value=3' in value['manifest']['diff']['output'] and 'b/README.md' in value['manifest']['diff']['output']
    assert head(case)['revision'] == 1
    applied = case[0].post(path(case, {'id': second['run_id']})+'/apply', json={
        'entry_revision': 1, 'repo_revision': 1, 'sha256': value['manifest']['source_sha256'], 'confirm_unverified': True})
    assert applied.status_code == 200, applied.text
    assert head(case)['revision'] == 2
    assert continued(case, first['run_id']).status_code == 409


def test_seed_identity_is_bound_to_retry_and_original_grant(case, workspace, monkeypatch):
    client, device, _ = credential(case, 'code', ['code', 'tasks', 'artifacts'])
    first = prepared(case, monkeypatch, client)
    assert continued(case, str(uuid4())).status_code == 404
    key = uuid4().hex
    response = continued(case, first['run_id'], key)
    assert response.status_code == 200, response.text
    second = response.json()
    conflict = case[0].post('/api/code-library/'+case[4]['id']+'/coding-runs', json={
        'prompt': 'Add a second change without losing the first.', 'entry_revision': 1,
        'repo_revision': 1, 'idempotency_key': key})
    assert conflict.status_code == 409
    grant_native(case[0], device['device_id'], ['code'])
    grant_native(case[0], device['device_id'], ['code', 'tasks', 'artifacts'])
    assert continued(case, first['run_id'], key).status_code == 403
    with pytest.raises(HTTPException) as error:
        worker.execute(second['task_id'])
    assert error.value.status_code == 403
    with connection() as db:
        task = db.execute('SELECT state FROM tasks WHERE id=%s', (second['task_id'],)).fetchone()
        assert task['state'] in ('queued', 'failed', 'cancelled')
        assert db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (second['run_id'],)).fetchone()['result_snapshot'] is None
    assert head(case)['revision'] == 1


def test_history_is_revalidated_between_model_rounds(case, workspace, monkeypatch):
    client, device, _ = credential(case, 'code', ['code', 'tasks', 'artifacts'])
    prepared(case, monkeypatch, client)
    second = create(case)
    rounds = []
    def respond(task, context, check, progress=None):
        assert 'Files prepared' in context
        rounds.append(len(rounds))
        assert rounds == [0]
        grant_native(case[0], device['device_id'], ['code'])
        return json.dumps({'action': 'tool', 'tool': 'lumen_code_files', 'arguments': {}})
    monkeypatch.setattr(worker, 'respond', respond)
    worker.execute(second['task_id'])
    assert rounds == [0]
    with connection() as db:
        assert db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (second['run_id'],)).fetchone()['result_snapshot'] is None


def test_plan_can_read_seed_without_changing_it_and_foreign_seed_is_rejected(case, workspace, monkeypatch):
    first = prepared(case, monkeypatch)
    response = continued(case, first['run_id'], mode='plan')
    assert response.status_code == 200, response.text
    plan = response.json()
    def respond(task, context, check, progress=None):
        assert task['_coding_files'][1].read('main.py')['text'] == 'value=2\n'
        with pytest.raises(HTTPException):
            task['_coding_files'][1].write('forbidden.txt', 'not allowed', None)
        return json.dumps({'action': 'answer', 'text': 'Plan from the visible candidate.'})
    monkeypatch.setattr(worker, 'respond', respond)
    worker.execute(plan['task_id'])
    with connection() as db:
        row = db.execute('SELECT * FROM code_project_runs WHERE id=%s', (plan['run_id'],)).fetchone()
        assert row['mode'] == 'plan' and row['result_snapshot'] is None and row['state'] == 'completed'
    assert head(case)['revision'] == 1
    foreign = case[2].post('/api/code-library', json={'kind': 'code', 'title': 'Other private code', 'definition': {}}).json()
    initialized = case[2].post('/api/code-library/'+foreign['id']+'/sources', json={'entry_revision': 1, 'files': {'main.py': 'value=1\n'}})
    assert initialized.status_code == 200
    denied = case[2].post('/api/code-library/'+foreign['id']+'/coding-runs', json={
        'prompt': 'Use a foreign seed', 'entry_revision': 1, 'repo_revision': 1,
        'seed_run_id': first['run_id'], 'idempotency_key': uuid4().hex})
    assert denied.status_code == 404
