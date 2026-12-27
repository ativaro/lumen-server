"""Project tools of a Code turn reach only that turn's own runtime project."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

import native_tool
from database import connection
from rust_tool_fixture import receipt
from code_fixtures import fake_runtime as fake_runtime


def turn(client, base, mode, **fields):
    response = client.post(base + '/turns', json={'entry_revision': 1, 'prompt': 'Project tools', 'mode': mode,
                                                  'session_id': 'ses_test', 'idempotency_key': str(uuid4()), **fields})
    assert response.status_code == 200, response.text
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                          (response.json()['id'],)).fetchone()
    # The executing worker marks its Code turn for the catalogue; the native tool proves the turn itself.
    return {**task, '_code_project': True, '_code_mode': mode}


def tool(task, name, arguments):
    """The tool body itself with its own receipt; a Code turn's dispatcher scope is not in front of it."""
    return native_tool.execute(task, name, arguments, receipt(task, name, arguments))


def test_project_tools_use_the_turns_own_runtime_project(isolated_database, fake_runtime, monkeypatch):
    from test_code_followups import prepared

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: ((200, {'head': 'a' * 40}) if path.endswith('/create')
                                                      else (200, {'id': 'job'}) if path.endswith('/git') else answer(method, path, body))
    client, user, entry, base = prepared(monkeypatch)
    task = turn(client, base, 'build')
    project = '/projects/' + str(user['id']) + '/' + entry['id'] + '/'
    assert tool(task, 'lumen_code_git', {'operation': 'inspect'}) == {'id': 'job'}
    assert fake_runtime.calls[-1][:2] == ('POST', project + 'git')
    result = tool(task, 'lumen_code_result', {'kind': 'note', 'title': 'Report', 'path': 'docs/report.md'})
    assert result['status'] == 'review_required' and result['path'] == 'docs/report.md'
    with pytest.raises(HTTPException):
        tool(task, 'lumen_code_result', {'kind': 'note', 'title': 'Report', 'path': '../outside.md'})
    with connection() as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task['id'],))
    calls = len(fake_runtime.calls)
    with pytest.raises(HTTPException):
        tool(task, 'lumen_code_git', {'operation': 'inspect'})
    assert len(fake_runtime.calls) == calls


def test_a_planning_turn_changes_and_runs_nothing_in_its_project(isolated_database, fake_runtime, monkeypatch):
    from test_code_followups import prepared

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: (200, {'head': 'a' * 40}) if path.endswith('/create') else answer(method, path, body)
    client, user, entry, base = prepared(monkeypatch)
    task = turn(client, base, 'plan')
    calls = len(fake_runtime.calls)
    # The native tool refuses on its own, also when the catalogue check is not in front of it.
    for name, arguments in (('lumen_code_git', {'operation': 'inspect'}), ('lumen_code_ports', {}),
                            ('lumen_computer_run', {'command': 'make'})):
        with pytest.raises(HTTPException) as refused:
            tool({**task, '_code_mode': 'build'}, name, arguments)
        assert 'Plan' in refused.value.detail, (name, refused.value.detail)
    assert len(fake_runtime.calls) == calls


def test_a_selected_note_reads_as_it_stands_and_a_copy_at_its_revision(isolated_database, fake_runtime, monkeypatch):
    from test_code_followups import prepared

    answer = fake_runtime.answer
    fake_runtime.answer = lambda method, path, body: (200, {'head': 'a' * 40}) if path.endswith('/create') else answer(method, path, body)
    client, user, entry, base = prepared(monkeypatch)
    document = lambda title, body: client.post('/api/documents', json={'kind': 'note', 'title': title, 'body': body, 'ai_allowed': True}).json()
    note, long = document('Chosen note', 'Chosen note body'), document('Copied note', 'c' * 13000)
    refs = [{'id': note['id'], 'kind': 'note', 'revision': note['revision'], 'mode': 'reference'},
            {'id': long['id'], 'kind': 'note', 'revision': long['revision'], 'mode': 'copy'}]
    task = turn(client, base, 'plan', attachments=refs)
    read = lambda **args: tool(task, 'lumen_code_material_read', args)
    first = read(id=long['id'], kind='note', revision=long['revision'])
    assert first['copied'] and first['next_offset'] == 12000 and first['text'] in 'c' * 13000 + first['text']
    assert read(id=long['id'], kind='note', revision=long['revision'], offset=12000)['next_offset'] is None
    chosen = read(id=note['id'], kind='note', revision=note['revision'])
    assert chosen['text'] == 'Chosen note body' and chosen['next_offset'] is None
    for refused in (dict(id=long['id'], kind='note', revision=long['revision'], page=1),  # a copy has no page images
                    dict(id=long['id'], kind='note', revision=long['revision'] + 1),  # not the copied revision
                    dict(id=str(uuid4()), kind='note', revision=1)):  # never selected
        with pytest.raises(HTTPException) as no:
            read(**refused)
    # The refusal says what reads the rest: without it a real run asked the person to select the note and stopped.
    assert 'lumen_notes_read' in no.value.detail
    edit = lambda row, **changes: client.patch('/api/documents/' + row['id'], json={**client.get('/api/documents/' + row['id']).json(), **changes}).raise_for_status()
    edit(note, body='Edited')
    assert read(id=note['id'], kind='note', revision=note['revision'])['text'] == 'Edited'
    edit(long, body='Edited')
    assert read(id=long['id'], kind='note', revision=long['revision'])['text'] == 'c' * 12000  # the text that was confirmed
    edit(note, ai_allowed=False)
    with pytest.raises(HTTPException):
        read(id=note['id'], kind='note', revision=note['revision'])
