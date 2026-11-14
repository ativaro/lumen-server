"""Current result visibility never grants authority to mutate an old Compose task."""
from uuid import UUID, uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from database import connection
from paired_mcp import token_user
from test_auth import account
from test_desktop_app_scopes import app_client
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_pipeline import pipeline as pipeline, seeded, wait_blocked


def principal(client):
    actor = client.get('/api/me').json()['user']
    for key in ('id', 'device_id'):
        if actor.get(key):
            actor[key] = UUID(actor[key])
    return actor


@pytest.fixture
def writer(pipeline):
    owner, user, device, native, *_ = pipeline
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate', 'tasks', 'memory'],
                         'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = app_client(native, user, device, 'compose')
    return owner, user, device, native, client, principal(client)


def completed(writer):
    task = seeded(writer)
    with connection() as db:
        return db.execute("UPDATE tasks SET state='completed',result='Existing Compose result' WHERE id=%s RETURNING *",
                          (task['id'],)).fetchone()


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts', 'proposals', 'documents', 'events', 'routines')}


def old_proposal(writer, task, *, applied=False):
    owner, user, *_ = writer
    owner.put('/api/knowledge-permissions', json=dict(collection='Work', allowed=True, edit_notes=True, revision=0)).raise_for_status()
    note = owner.post('/api/documents', json=dict(title='Original note', body='Keep this body', collection='Work')).json()
    before = dict(title=note['title'], body=note['body'], kind='note', revision=note['revision'], source_task=None)
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO proposals(id,task_id,data_owner,author_id,document_id,document_revision,title,body,before,state) VALUES(%s,%s,%s,%s,%s,%s,'Changed note','Must not replace',%s,%s)",
                   (identity, task['id'], task['data_owner'], user['id'], note['id'], note['revision'],
                    Jsonb(before), 'applied' if applied else 'pending'))
        if applied:
            db.execute("UPDATE documents SET title='Previously applied',body='Previously applied body',revision=revision+1 WHERE id=%s", (note['id'],))
    return identity, note


@pytest.mark.parametrize('operation', ['cancel', 'dismiss', 'rerun'])
def test_owner_browser_can_read_but_cannot_control_bound_task(writer, operation):
    owner, *_ = writer
    task = seeded(writer) if operation == 'cancel' else completed(writer)
    path = '/api/tasks/' + str(task['id'])
    assert owner.get(path).status_code == 200
    before = snapshot()
    body = dict(revision=task['revision'], request_id=str(uuid4())) if operation == 'rerun' else {}
    response = owner.post(path + '/' + operation, json=body)
    assert response.status_code == 403, response.text
    assert snapshot() == before










# Revoke and undo exist only as native routes; the original actor keeps the Python helpers.












def test_independent_note_write_remains_available_after_read_only_result(writer):
    owner, *_ = writer
    task = completed(writer)
    assert owner.get('/api/tasks/' + str(task['id'])).json()['result'] == 'Existing Compose result'
    with connection() as db:
        count = db.execute('SELECT count(*) n FROM tasks').fetchone()['n']
    note = owner.post('/api/documents', json=dict(title='Independent save', body='Existing Compose result'))
    assert note.status_code == 200 and note.json()['body'] == 'Existing Compose result'
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == count


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_rerun_early_replay_still_requires_original_control(writer):
    task = completed(writer)
    request_id = uuid4()
    first = control(task, 'rerun', writer[-1], request_id)
    assert control(task, 'rerun', writer[-1], request_id)['id'] == first['id']
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        control(task, 'rerun', principal(writer[0]), request_id)
    assert error.value.status_code == 403 and snapshot() == before
