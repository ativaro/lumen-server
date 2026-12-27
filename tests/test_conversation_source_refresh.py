import native_worker
"""A source chosen again: a note is read as it stands and the conversation goes on (the owner's decision of 25.12.2026); a text confirmed
as a copy drops the stale model context, without rewriting history or granting other sources."""

import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch as tools

import native_worker as task_execution
from database import connection
from test_auth import account

OLD = 'OLD_PRIVATE_SOURCE_AND_DERIVED_CLAIM'
CURRENT = 'CURRENT_AUTHORIZED_VALUE'


def note(client, body=OLD):
    result = client.post('/api/documents', json=dict(title='Versioned source', body=body, ai_allowed=True))
    assert result.status_code == 200, result.text
    return result.json()


def ref(source, revision=1, mode='reference'):
    return dict(id=source['id'], kind='note', revision=revision, mode=mode)


def send(client, parent=None, **extra):
    result = client.post('/api/tasks', json=dict(prompt='Use the selected source', parent_id=parent,
                         idempotency_key=str(uuid4()), **extra))
    assert result.status_code == 200, result.text
    return result.json()


def raw(identity):
    with connection() as db:
        return db.execute('SELECT * FROM tasks WHERE id=%s', (identity,)).fetchone()


def update(client, source, **extra):
    result = client.patch('/api/documents/'+source['id'], json=dict(revision=source['revision'],
        title=source['title'], body=CURRENT, ai_allowed=True, **extra))
    assert result.status_code == 200, result.text
    return result.json()


















@pytest.fixture
def model(monkeypatch):
    """The model answers the old, then the current claim; each answer first runs the run's own check."""
    contexts = []
    def answer(task, context, check, progress):
        check()
        contexts.append(context)
        return OLD if len(contexts) == 1 else CURRENT
    monkeypatch.setattr(native_worker, 'run', answer)
    return contexts


def test_reader_checks_sibling_turn_ancestors_instead_of_the_current_path(isolated_database):
    client, _ = account()
    source = note(client)
    root = send(client)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (root['id'],))
    branch = send(client, root['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (branch['id'],))
    tools.execute(raw(branch['id']), 'lumen_notes_read', dict(id=source['id']), uuid4(), lambda: None)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (OLD, branch['id']))
    derived = send(client, branch['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (OLD, derived['id']))
    current = send(client)
    with connection() as db:
        # Shared conversation metadata alone does not prove an ancestry path.
        db.execute("UPDATE tasks SET state='completed',conversation_id=%s WHERE id=%s",
                   (root['id'], current['id']))
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (source['id'],))
    with pytest.raises(HTTPException):
        tools.invoke(raw(current['id']), 'lumen_conversation_read', dict(view='turn', id=derived['id']), uuid4())


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_refresh_does_not_bypass_another_revoked_explicit_source(isolated_database, model):
    client, _ = account()
    source, other = note(client), note(client, 'OTHER_REVOKED_CONTENT')
    first = send(client, attachments=[ref(source), ref(other)])
    task_execution.execute(first['id'])
    updated = update(client, source)
    result = client.patch('/api/documents/'+other['id'], json=dict(revision=1,
        title=other['title'], body=other['body'], ai_allowed=False))
    assert result.status_code == 200, result.text
    current = send(client, first['id'], attachments=[ref(updated, 2)])
    task_execution.execute(current['id'])
    assert client.get('/api/tasks/'+current['id']).json()['state'] == 'failed'
    assert len(model) == 1



# Given along the model has the text; an attached note is named to it with its version, and read with the tool.
@pytest.mark.parametrize('given, seen', [
    (lambda row: dict(context_ids=[row['id']]), lambda body, revision: body),
    (lambda row: dict(attachments=[ref(row, row['revision'])]), lambda body, revision: 'revision %d. Content has not been read' % revision),
], ids=['given along', 'attached'])
def test_a_changed_note_is_read_as_it_stands_and_the_conversation_goes_on(given, seen, isolated_database, model):
    client, _ = account()
    source = note(client, 'FIRST_VERSION')
    first = send(client, **given(source))
    task_execution.execute(first['id'])
    assert seen('FIRST_VERSION', 1) in model[-1]
    # Changed and given again, then not even given again: the note as it stands, and what was said before.
    updated = update(client, source)
    parent = first['id']
    for extra in (given(updated), {}, given(source)):
        current = send(client, parent, **extra)
        parent = current['id']
        task_execution.execute(parent)
        saved = client.get('/api/tasks/'+parent).json()
        assert saved['state'] == 'completed', saved['error']
        assert seen('FIRST_VERSION', 1) not in model[-1] and OLD in model[-1] and 'Source context refreshed' not in model[-1]
        assert seen(CURRENT, 2) in model[-1]
    # The bin and the lock end it as before.
    client.delete('/api/documents/'+source['id'], params=dict(revision=updated['revision'])).raise_for_status()
    last = send(client, parent)
    task_execution.execute(last['id'])
    assert client.get('/api/tasks/'+last['id']).json()['state'] == 'failed' and len(model) == 4



def test_selected_project_refresh_checks_current_inventory_and_preserves_other_selected_sources(isolated_database, model):
    from test_project_chat import setup, start
    client, _, project, source = setup()
    other = note(client, 'OTHER_STILL_AUTHORIZED_SOURCE')
    linked = client.post('/api/project-collections/'+project['id']+'/links', json=dict(
        revision=project['revision'], kind='note', resource_id=other['id']))
    assert linked.status_code == 200, linked.text
    project = linked.json()
    response = start(client, project, sources=[{key: item[key] for key in ('id', 'kind', 'revision')}
                                               for item in (ref(source), ref(other))])
    assert response.status_code == 200, response.text
    first = response.json()['task']
    task_execution.execute(first['id'])
    updated = update(client, source)
    current = send(client, first['id'], attachments=[ref(updated, 2)])
    task_execution.execute(current['id'])
    saved = client.get('/api/tasks/'+current['id']).json()
    assert saved['state'] == 'completed' and saved['conversation_id'] == first['conversation_id']
    with connection() as db:
        old_scope = db.execute('SELECT sources FROM project_chat_contexts WHERE task_id=%s', (first['id'],)).fetchone()
        new_scope = db.execute('SELECT sources FROM project_chat_contexts WHERE task_id=%s', (current['id'],)).fetchone()
    assert {item['id']: item['revision'] for item in old_scope['sources']} == {source['id']: 1, other['id']: 1}
    assert {item['id']: item['revision'] for item in new_scope['sources']} == {source['id']: 2, other['id']: 1}
    assert OLD in model[-1] and 'Source context refreshed' not in model[-1]  # its answer from the note's first version stays said
    outside = note(client, 'OUTSIDE_PROJECT')
    denied = client.post('/api/tasks', json=dict(prompt='Try to expand', parent_id=current['id'],
        attachments=[ref(outside)], idempotency_key=str(uuid4())))
    assert denied.status_code == 403
    revoked = client.patch('/api/documents/'+other['id'], json=dict(revision=1,
        title=other['title'], body=other['body'], ai_allowed=False))
    assert revoked.status_code == 200, revoked.text
    updated = update(client, updated)
    denied = client.post('/api/tasks', json=dict(prompt='Refresh only the first source', parent_id=current['id'],
        attachments=[ref(updated, 3)], idempotency_key=str(uuid4())))
    assert denied.status_code == 409
    assert len(model) == 2



def test_rerun_snapshot_and_checkpoint_cannot_restore_pre_refresh_content(isolated_database, model):
    client, _ = account()
    source = note(client)
    first = send(client, attachments=[ref(source, mode='copy')])
    task_execution.execute(first['id'])
    assert OLD in model[-1]
    update(client, source)
    current = send(client, first['id'], attachments=[ref(source, 2, 'copy')])
    with connection() as db:
        db.execute('UPDATE tasks SET checkpoint=%s WHERE id=%s', (OLD, current['id']))
    task_execution.execute(current['id'])
    saved = client.get('/api/tasks/'+current['id']).json()
    repeated = client.post('/api/tasks/'+current['id']+'/rerun', json=dict(revision=saved['revision'], request_id=str(uuid4())))
    assert repeated.status_code == 200, repeated.text
    rerun = repeated.json()
    task_execution.execute(rerun['id'])
    assert client.get('/api/tasks/'+rerun['id']).json()['state'] == 'completed'
    assert OLD not in model[-1] and 'Source context refreshed' in model[-1]
    retained = raw(rerun['id'])
    assert retained['checkpoint'] == OLD and OLD in json.dumps(retained['history_snapshot'])
