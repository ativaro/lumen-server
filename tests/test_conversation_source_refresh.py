import native_worker
"""An explicit source refresh drops stale model context without rewriting history or granting other sources."""

import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import assistant_tools as tools, jobs, native_tools

import native_worker as task_execution
from server.db import connection
from test_auth import account

OLD = 'OLD_PRIVATE_SOURCE_AND_DERIVED_CLAIM'
CURRENT = 'CURRENT_AUTHORIZED_VALUE'


def note(client, body=OLD):
    result = client.post('/api/documents', json=dict(title='Versioned source', body=body, ai_allowed=True))
    assert result.status_code == 200, result.text
    return result.json()


def ref(source, revision=1):
    return dict(id=source['id'], kind='note', revision=revision, mode='reference')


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
    contexts = []
    def answer(task, context, check, progress):
        check()
        contexts.append(context)
        return OLD if len(contexts) == 1 else CURRENT
    monkeypatch.setattr(native_worker,'run', answer)
    monkeypatch.setattr('server.memory_learner.learn', lambda task: None)
    return contexts


def test_updated_source_excludes_old_claims_and_preserves_boundary_beyond_ten_turns(isolated_database, model):
    client, _ = account()
    source = note(client)
    first = send(client, attachments=[ref(source)])
    task_execution.execute(first['id'])
    updated = update(client, source)
    current = send(client, first['id'], attachments=[ref(updated, 2)])
    task_execution.execute(current['id'])
    assert client.get('/api/tasks/'+current['id']).json()['state'] == 'completed'
    for _ in range(11):
        current = send(client, current['id'])
        task_execution.execute(current['id'])
        assert client.get('/api/tasks/'+current['id']).json()['state'] == 'completed'
    assert all(OLD not in context and 'Source context refreshed' in context for context in model[1:])
    assert 'ask the user' in model[-1]
    original = raw(first['id'])
    assert original['result'] == OLD and original['attachments'][0]['revision'] == 1
    page = tools.invoke(raw(current['id']), 'lumen_conversation_read', {}, uuid4())
    older = tools.invoke(raw(current['id']), 'lumen_conversation_read', dict(before=page['next']), uuid4())
    old_item = next(item for item in older['items'] if item['id'] == first['id'])
    assert old_item['content_available'] is False and 'result' not in old_item and 'prompt' not in old_item
    with pytest.raises(HTTPException):
        tools.invoke(raw(current['id']), 'lumen_conversation_read', dict(view='turn', id=first['id']), uuid4())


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


def test_unversioned_source_reselection_uses_current_revision_and_keeps_new_section(isolated_database, model):
    client, _ = account()
    source = note(client)
    first = send(client, context_ids=[source['id']])
    task_execution.execute(first['id'])
    update(client, source)
    current = send(client, first['id'], context_ids=[source['id']])
    task_execution.execute(current['id'])
    assert client.get('/api/tasks/'+current['id']).json()['state'] == 'completed'
    assert CURRENT in model[-1] and OLD not in model[-1]
    following = send(client, current['id'])
    task_execution.execute(following['id'])
    assert client.get('/api/tasks/'+following['id']).json()['state'] == 'completed'
    assert CURRENT in model[-1] and OLD not in model[-1] and 'Source context refreshed' in model[-1]


def test_refresh_after_a_tool_read_keeps_its_old_receipt_unreadable(isolated_database, model):
    client, _ = account()
    source = note(client)
    first = send(client)
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (first['id'],))
    task = raw(first['id'])
    receipt = uuid4()
    tools.execute(task, 'lumen_notes_read', dict(id=source['id']), receipt, lambda: None)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (OLD, first['id']))
    updated = update(client, source)
    current = send(client, first['id'], attachments=[ref(updated, 2)])
    task_execution.execute(current['id'])
    assert client.get('/api/tasks/'+current['id']).json()['state'] == 'completed'
    assert OLD not in model[-1]
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (current['id'],))
    current_task = raw(current['id'])
    new_receipt = uuid4()
    tools.execute(current_task, 'lumen_system_status', {}, new_receipt, lambda: None)
    listed = tools.invoke(current_task, 'lumen_conversation_read', dict(view='calls'), uuid4())
    assert {str(receipt), str(new_receipt)} <= {row['id'] for row in listed['items']}
    detail = tools.invoke(current_task, 'lumen_conversation_read', dict(view='call', id=str(new_receipt)), uuid4())
    assert detail['state'] == 'completed' and OLD not in detail['text']
    with pytest.raises(HTTPException):
        tools.invoke(current_task, 'lumen_conversation_read', dict(view='call', id=str(receipt)), uuid4())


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
    assert OLD not in model[-1]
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
    first = send(client, attachments=[ref(source)])
    task_execution.execute(first['id'])
    updated = update(client, source)
    current = send(client, first['id'], attachments=[ref(updated, 2)])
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


def test_rerun_ancestry_never_crosses_data_owner(isolated_database):
    client, _ = account()
    stranger, _ = account()
    local, foreign = send(client), send(stranger)
    with connection() as db:
        db.execute('UPDATE tasks SET rerun_of=%s WHERE id=%s', (foreign['id'], local['id']))
    task = raw(local['id'])
    with connection(task['actor_id']) as db:
        selection = jobs.conversation_context(db, task)
    assert selection['ids'] == {local['id']}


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


def test_rerun_revalidates_stored_reader_provenance_in_its_original_conversation(isolated_database, model):
    client, _ = account()
    source = note(client)
    first = send(client, attachments=[ref(source)])
    task_execution.execute(first['id'])
    child = send(client, first['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (child['id'],))
    value = tools.execute(raw(child['id']), 'lumen_conversation_read',
                          dict(view='turn', id=first['id']), uuid4(), lambda: None)
    assert OLD in value['text']
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Supported original-context answer' WHERE id=%s", (child['id'],))
    child = client.get('/api/tasks/'+child['id']).json()
    repeated = client.post('/api/tasks/'+child['id']+'/rerun', json=dict(revision=child['revision'], request_id=str(uuid4())))
    assert repeated.status_code == 200, repeated.text
    repeated = repeated.json()
    assert repeated['conversation_id'] != first['conversation_id']
    task_execution.execute(repeated['id'])
    assert client.get('/api/tasks/'+repeated['id']).json()['state'] == 'completed'
    assert len(model) == 2 and OLD in model[-1]
    with pytest.raises(HTTPException) as denied:
        tools.invoke(raw(repeated['id']), 'lumen_conversation_read', dict(view='turn', id=first['id']), uuid4())
    assert denied.value.status_code == 404
    revoked = client.patch('/api/documents/'+source['id'], json=dict(revision=1,
        title=source['title'], body=source['body'], ai_allowed=False))
    assert revoked.status_code == 200, revoked.text
    following = send(client, repeated['id'])
    task_execution.execute(following['id'])
    assert client.get('/api/tasks/'+following['id']).json()['state'] == 'failed'
    assert len(model) == 2
