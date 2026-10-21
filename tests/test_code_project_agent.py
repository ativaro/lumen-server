"""Actual queue, file capabilities and publication; only model decisions are scripted."""
import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

import pytest
from server import assistant_tools, worker
from server.db import connection
from test_code_project_runs import case, native_device, grant_native
from test_code_project_preparation import head, path
from test_code_project_readers import credential


@pytest.fixture
def workspace(case, monkeypatch):
    with tempfile.TemporaryDirectory(dir=os.environ['LUMEN_TEST_SOURCE_OBJECTS']) as directory:
        root = Path(directory)
        (root / '.lumen-storage').write_text('synthetic-agent-code')
        roots = json.loads(os.environ['LUMEN_STORAGE_ROOTS'])
        roots['synthetic-agent-code'] = {'path': str(root), 'marker': 'synthetic-agent-code', 'coding': True}
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps(roots))
        monkeypatch.setenv('LUMEN_CODING_WORK_ROOT', 'synthetic-agent-code')
        yield root
        if (root / 'coding-work').exists():
            assert sorted((root / 'coding-work').iterdir()) == [root / 'coding-work' / '.slot']


def create(case, client=None):
    response = (client or case[0]).post('/api/code-library/' + case[4]['id'] + '/coding-runs', json={
        'prompt': 'Set value to 2 and add a short readme.', 'entry_revision': case[4]['revision'],
        'repo_revision': case[5]['revision'], 'idempotency_key': uuid4().hex})
    assert response.status_code == 200, response.text
    return response.json()


def model_for(task_id, *, before_write=None, extra_path='README.md', extra_text='A real prepared file.\n'):
    steps = []
    def respond(task, context, check, progress=None):
        check()
        names = {branch['properties'].get('tool', {}).get('const') for branch in task['_service_schema']['anyOf']}
        assert {'lumen_code_files', 'lumen_code_file_read', 'lumen_code_file_write'} <= names
        assert 'lumen_notes_search' not in names
        with connection() as db:
            calls = db.execute('SELECT name,result FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id', (task_id,)).fetchall()
        n = len(calls); steps.append(n)
        if n == 0:
            return json.dumps({'action': 'tool', 'tool': 'lumen_code_files', 'arguments': {}})
        if n == 1:
            return json.dumps({'action': 'tool', 'tool': 'lumen_code_file_read', 'arguments': {'path': 'main.py'}})
        if n == 2:
            if before_write:
                before_write()
            return json.dumps({'action': 'tool', 'tool': 'lumen_code_file_write', 'arguments': {
                'path': 'main.py', 'text': 'value=2\n', 'expected_sha256': calls[-1]['result']['sha256']}})
        if n == 3:
            return json.dumps({'action': 'tool', 'tool': 'lumen_code_file_write', 'arguments': {
                'path': extra_path, 'text': extra_text, 'expected_sha256': None}})
        return json.dumps({'action': 'answer', 'text': 'Files prepared. Review the real diff.'})
    return respond, steps


@pytest.mark.parametrize('channel', ['browser', 'code'])
def test_actual_model_tools_queue_prepare_review_and_apply(case, workspace, monkeypatch, channel):
    client, _, _ = credential(case, channel, ['code', 'tasks', 'artifacts'])
    run = create(case, client)
    model, steps = model_for(run['task_id'])
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(run['task_id'])
    review = case[0].get(path(case, {'id': run['run_id']}), params={'entry_revision': 1})
    assert review.status_code == 200, review.text
    data = review.json()
    assert data['publication'] == 'prepared_unverified' and steps == [0, 1, 2, 3, 4]
    assert data['files']['main.py'] == 'value=2\n' and data['files']['README.md'] == 'A real prepared file.\n'
    assert data['manifest']['test']['operation'] == 'not_run' and head(case)['revision'] == 1
    response = case[0].post(path(case, {'id': run['run_id']}) + '/apply', json={
        'entry_revision': 1, 'repo_revision': 1, 'sha256': data['manifest']['source_sha256'], 'confirm_unverified': True})
    assert response.status_code == 200, response.text
    assert head(case)['revision'] == 2
    with connection() as db:
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()
        assert task['state'] == 'completed' and task['artifact_id']
        assert db.execute('SELECT count(*) n FROM assistant_tool_calls WHERE task_id=%s', (run['task_id'],)).fetchone()['n'] == 4
        assert not db.execute('SELECT 1 FROM storage_gc').fetchone()
    worker.execute(run['task_id'])
    assert steps == [0, 1, 2, 3, 4]


def test_revocation_and_regrant_between_model_and_tool_never_writes_a_candidate(case, workspace, monkeypatch):
    client, user, _ = credential(case, 'code', ['code', 'tasks', 'artifacts'])
    run = create(case, client)
    def revoke():
        grant_native(case[0], user['device_id'], ['code'])
        grant_native(case[0], user['device_id'], ['code', 'tasks', 'artifacts'])
    model, steps = model_for(run['task_id'], before_write=revoke)
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(run['task_id'])
    with connection() as db:
        assert db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (run['run_id'],)).fetchone()['result_snapshot'] is None
        assert db.execute('SELECT count(*) n FROM assistant_tool_calls WHERE task_id=%s', (run['task_id'],)).fetchone()['n'] == 2
    assert head(case)['revision'] == 1


def test_project_file_tools_are_not_exposed_to_an_ordinary_assistant(case):
    with connection(case[1]['id']) as db:
        storage = db.execute('SELECT id FROM workspaces WHERE owner_id=lumen_uid() AND private').fetchone()['id']
    task = {'actor_id': case[1]['id'], 'workspace_id': storage}
    names = {row['name'] for row in assistant_tools.catalogue(task)}
    assert 'lumen_code_file_read' not in names and 'lumen_code_file_write' not in names


def test_explicit_python_profile_uses_actual_isolator_and_report(case, workspace, monkeypatch):
    owner, user, other, foreign, entry, repo = case
    saved = owner.put('/api/code-library/' + entry['id'], json={
        **{key: entry[key] for key in ('kind', 'title', 'description', 'project_id', 'revision')},
        'definition': {**entry['definition'], 'verification': 'python'}})
    assert saved.status_code == 200, saved.text
    local = owner, user, other, foreign, saved.json(), repo
    run = create(local)
    model, _ = model_for(run['task_id'], extra_path='tests/test_value.py', extra_text='import unittest\nfrom main import value\nclass Check(unittest.TestCase):\n def test_value(self): self.assertEqual(value,2)\n')
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(run['task_id'])
    review = owner.get(path(local, {'id': run['run_id']}), params={'entry_revision': local[4]['revision']})
    assert review.status_code == 200, review.text
    report = review.json()['manifest']
    assert report['profile'] == 'python-v1' and report['test']['exit_code'] == 0, report
    assert 'OK' in report['test']['output'] and '+value=2' in report['diff']['output']
    assert owner.post(path(local, {'id': run['run_id']}) + '/apply', json={
        'entry_revision': local[4]['revision'], 'repo_revision': 1, 'sha256': report['source_sha256']}).status_code == 200


def test_run_list_is_private_and_never_revives_a_revoked_origin(case, workspace, monkeypatch):
    client, user, _ = credential(case, 'code', ['code', 'tasks', 'artifacts'])
    run = create(case, client)
    route = '/api/code-library/' + case[4]['id'] + '/coding-runs?entry_revision=1'
    assert client.get(route).json()['items'][0]['run_id'] == run['run_id']
    assert case[2].get(route).status_code == 404
    grant_native(case[0], user['device_id'], ['code'])
    grant_native(case[0], user['device_id'], ['code', 'tasks', 'artifacts'])
    assert case[0].get(route).json()['items'] == []


def test_project_membership_revocation_also_blocks_generic_task_and_result_readers(case, workspace, monkeypatch):
    owner, user, manager, _, entry, repo = case
    project = manager.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Lumen zugeordnetes Projekt'}).json()
    member = manager.put('/api/project-collections/' + project['id'] + '/members', json={
        'revision': project['revision'], 'email': user['email'], 'role': 'reader'})
    assert member.status_code == 200, member.text
    saved = owner.put('/api/code-library/' + entry['id'], json={
        **{key: entry[key] for key in ('kind', 'title', 'description', 'definition', 'revision')}, 'project_id': project['id']})
    assert saved.status_code == 200, saved.text
    local = owner, user, case[2], case[3], saved.json(), repo
    run = create(local)
    model, _ = model_for(run['task_id'])
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(run['task_id'])
    with connection() as db:
        artifact = db.execute('SELECT artifact_id FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()['artifact_id']
    assert artifact
    current = manager.get('/api/project-collections/' + project['id']).json()
    removed = manager.delete('/api/project-collections/' + project['id'] + '/members/' + str(user['id']),
                             params={'revision': current['project']['revision']})
    assert removed.status_code == 200, removed.text
    assert owner.get('/api/tasks/' + run['task_id']).status_code == 404
    assert owner.get('/api/files/' + str(artifact) + '/content').status_code == 404


def test_missing_runtime_still_prepares_real_files_without_claiming_a_test(case, workspace, monkeypatch):
    owner, user, other, foreign, entry, repo = case
    saved = owner.put('/api/code-library/' + entry['id'], json={
        **{key: entry[key] for key in ('kind', 'title', 'description', 'project_id', 'revision')},
        'definition': {**entry['definition'], 'verification': 'python'}})
    assert saved.status_code == 200, saved.text
    local = owner, user, other, foreign, saved.json(), repo
    run = create(local)
    model, _ = model_for(run['task_id'])
    monkeypatch.setattr(worker, 'respond', model)
    # An actual empty executable search path; no executor or filesystem operation is stubbed.
    monkeypatch.setenv('PATH', '/no-coding-binaries')
    worker.execute(run['task_id'])
    review = owner.get(path(local, {'id': run['run_id']}), params={'entry_revision': local[4]['revision']})
    assert review.status_code == 200, review.text
    candidate = review.json()
    assert candidate['files']['main.py'] == 'value=2\n'
    assert candidate['publication'] == 'prepared_unverified'
    assert candidate['manifest']['test'] == {'operation': 'not_run', 'reason': 'isolation_unavailable', 'profile': 'coding-text-diff/1'}
    assert head(local)['revision'] == 1
