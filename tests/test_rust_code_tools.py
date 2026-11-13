"""Project tools of a Code turn reach only that turn's own runtime project."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from native_worker import tool
from server.db import connection
from test_browsers import fake_runtime as fake_runtime


def turn(client, base, mode):
    response = client.post(base + '/turns', json={'entry_revision': 1, 'prompt': 'Project tools', 'mode': mode,
                                                  'session_id': 'ses_test', 'idempotency_key': str(uuid4())})
    assert response.status_code == 200, response.text
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                          (response.json()['id'],)).fetchone()
    # The executing worker marks its Code turn for the catalogue; the native tool proves the turn itself.
    return {**task, '_code_project': True, '_code_mode': mode}


def test_project_tools_use_the_turns_own_runtime_project(isolated_database, fake_runtime, monkeypatch):
    from test_code_followups import prepared

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: ((200, {'head': 'a' * 40}) if path.endswith('/create')
                                                      else (200, {'jobs': []}) if '/jobs' in path else answer(method, path, body))
    client, user, entry, base = prepared(monkeypatch)
    task = turn(client, base, 'build')
    project = '/projects/' + str(user['id']) + '/' + entry['id'] + '/'
    assert tool(task, 'lumen_code_process_status', {}) == {'jobs': []}
    assert fake_runtime.calls[-1][:2] == ('GET', project + 'jobs')
    tool(task, 'lumen_code_process_status', {'id': 'job 1/x', 'offset': 7})
    assert fake_runtime.calls[-1][1] == project + 'jobs/job%201%2Fx?offset=7'
    tool(task, 'lumen_code_process_start', {'command': 'make test'})
    assert fake_runtime.calls[-1] == ('POST', project + 'jobs', {'command': 'make test'})
    result = tool(task, 'lumen_code_result', {'kind': 'note', 'title': 'Report', 'path': 'docs/report.md'})
    assert result['status'] == 'review_required' and result['path'] == 'docs/report.md'
    with pytest.raises(HTTPException):
        tool(task, 'lumen_code_result', {'kind': 'note', 'title': 'Report', 'path': '../outside.md'})
    with connection() as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
    calls = len(fake_runtime.calls)
    with pytest.raises(HTTPException):
        tool(task, 'lumen_code_process_status', {})
    assert len(fake_runtime.calls) == calls


def test_planning_turn_only_reads_process_state(isolated_database, fake_runtime, monkeypatch):
    from test_code_followups import prepared

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: ((200, {'head': 'a' * 40}) if path.endswith('/create')
                                                      else (200, {'jobs': []}) if '/jobs' in path else answer(method, path, body))
    client, user, entry, base = prepared(monkeypatch)
    task = turn(client, base, 'plan')
    assert tool(task, 'lumen_code_process_status', {}) == {'jobs': []}
    calls = len(fake_runtime.calls)
    # The native tool refuses on its own, also when the catalogue check is not in front of it.
    for name, arguments in (('lumen_code_process_start', {'command': 'make'}), ('lumen_code_ports', {})):
        with pytest.raises(HTTPException):
            tool({**task, '_code_mode': 'build'}, name, arguments)
    assert len(fake_runtime.calls) == calls
