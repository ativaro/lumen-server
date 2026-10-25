import json
from uuid import uuid4
import psycopg
import pytest
from fastapi import HTTPException
from server import assistant_tools, worker, code_project_runs as runs
from server.db import connection
from test_code_project_runs import case as _case, running

from test_code_project_agent import workspace as _workspace

case = _case
workspace = _workspace


def plan(case, key=None):
    return case[0].post('/api/code-library/' + case[4]['id'] + '/coding-runs', json={
        'prompt': 'Read the project and plan the next change.', 'entry_revision': 1,
        'repo_revision': 1, 'mode': 'plan', 'idempotency_key': key or uuid4().hex})


def test_plan_cannot_be_upgraded_mutate_or_apply(case):
    a, user, _, _, item, _ = case
    key = uuid4().hex
    response = plan(case, key)
    assert response.status_code == 200, response.text
    run = response.json()
    with connection(user['id']) as db:
        row = db.execute('SELECT * FROM code_project_runs WHERE id=%s', (run['run_id'],)).fetchone()
    assert row['mode'] == 'plan'
    running(row)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute("UPDATE code_project_runs SET mode='build' WHERE id=%s", (row['id'],))
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            runs.prepare(db, row['task_id'], row['generation'], {'main.py': 'forbidden'})
    assert error.value.status_code == 403
    apply = a.post(f"/api/code-library/{item['id']}/coding-runs/{row['id']}/apply", json={
        'entry_revision': 1, 'repo_revision': 1, 'sha256': '0'*64, 'confirm_unverified': True})
    assert apply.status_code == 403
    upgrade = a.post('/api/code-library/' + item['id'] + '/coding-runs', json={
        'prompt': 'Read the project and plan the next change.', 'entry_revision': 1,
        'repo_revision': 1, 'mode': 'build', 'idempotency_key': key})
    assert upgrade.status_code == 409
    assert a.post('/api/tasks/'+str(row['task_id'])+'/cancel').status_code == 200
    listed = a.get('/api/code-library/'+item['id']+'/coding-runs?entry_revision=1')
    assert listed.status_code == 200 and listed.json()['items'][0]['state'] == 'cancelled'


def test_plan_worker_has_readonly_tools_and_no_candidate(case, workspace, monkeypatch):
    run = plan(case).json()
    def respond(task, context, check, progress=None):
        names = {branch['properties'].get('tool', {}).get('const') for branch in task['_service_schema']['anyOf']}
        assert 'lumen_code_file_read' in names
        assert not {'lumen_code_file_write', 'lumen_code_file_replace', 'lumen_code_file_delete'} & names
        for name, args in [('lumen_code_file_write', {'path': 'main.py', 'text': 'forbidden', 'expected_sha256': None}),
                           ('lumen_code_file_delete', {'path': 'main.py', 'expected_sha256': '0'*64})]:
            with pytest.raises(HTTPException) as error:
                assistant_tools.invoke(task, name, args, uuid4().hex)
            assert error.value.status_code == 403
        with pytest.raises(HTTPException):
            task['_coding_files'][1].write('new.txt', 'forbidden', None)
        return json.dumps({'action': 'answer', 'text': 'Implementation plan, files unchanged.'})
    monkeypatch.setattr(worker, 'respond', respond)
    worker.execute(run['task_id'])
    with connection() as db:
        row = db.execute('SELECT * FROM code_project_runs WHERE id=%s', (run['run_id'],)).fetchone()
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()
        assert row['mode'] == 'plan' and row['state'] == 'completed' and row['result_snapshot'] is None
        assert task['state'] == 'completed' and task['artifact_id'] is None
        assert task['result'] == 'Implementation plan, files unchanged.'
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s', (case[4]['id'],)).fetchone()['revision'] == 1
