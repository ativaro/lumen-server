import native_worker
"""An explicit source refresh drops stale model context without rewriting history or granting other sources."""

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


