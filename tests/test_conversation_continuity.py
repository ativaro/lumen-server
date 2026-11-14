import native_worker
"""Conversation recovery reads original authorized turns and receipts, never replays them."""

import json
from math import ceil
from statistics import median
from time import perf_counter
from uuid import uuid4

import pytest
import psycopg
from fastapi import HTTPException
from pydantic import ValidationError
from psycopg.types.json import Jsonb

import tool_dispatch as tools

import native_worker as task_execution
from database import connection
from test_auth import account


def turn(client, prompt, parent=None, result='Acknowledged', **extra):
    response = client.post('/api/tasks', json=dict(prompt=prompt, parent_id=str(parent) if parent else None,
        idempotency_key=str(uuid4()), **extra))
    assert response.status_code == 200, response.text
    saved = response.json()
    with connection() as db:
        return db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *",
                          (result, saved['id'])).fetchone()


def read(task, **arguments):
    """The tool as the running turn calls it; tools exist only while their task runs."""
    with connection() as db:
        state = db.execute("UPDATE tasks t SET state='running',lease_until=now()+interval '60 seconds' FROM tasks o "
                           "WHERE t.id=%s AND o.id=t.id RETURNING o.state", (task['id'],)).fetchone()['state']
    try:
        return tools.invoke(task, 'lumen_conversation_read', arguments, uuid4())
    finally:
        with connection() as db:
            db.execute("UPDATE tasks SET state=%s WHERE id=%s AND state='running'", (state, task['id']))




def test_receipts_are_discoverable_and_uncertain_outcome_never_replayed(isolated_database):
    client, _ = account()
    old = turn(client, 'Inspect actual progress')
    call_id = uuid4()
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result) "
                   "VALUES(%s,%s,%s,%s,'lumen_system_status','{}','started',%s)",
                   (call_id, old['id'], old['data_owner'], old['actor_id'], Jsonb(dict(uncertain=True))))
    current = turn(client, 'Continue', old['id'])
    listed = read(current, view='calls')
    assert listed['items'][0]['id'] == str(call_id)
    assert listed['items'][0]['uncertain'] is True
    detail = read(current, view='call', id=str(call_id))
    assert detail['state'] == 'started' and detail['uncertain'] is True
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM assistant_tool_calls').fetchone()['n'] == 1
    other, _ = account()
    foreign = turn(other, 'Foreign receipts')
    with pytest.raises(HTTPException) as denied:
        read(foreign, view='call', id=str(call_id))
    assert denied.value.status_code == 404


def test_recovered_content_remains_bound_to_current_source_permission(isolated_database):
    client, user = account()
    note = client.post('/api/documents', json=dict(title='Source', body='Private measured value', ai_allowed=True)).json()
    old = turn(client, 'Read source', result='Private measured value')
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (old['id'],))
    tools.execute(old, 'lumen_notes_read', dict(id=note['id']), uuid4(), lambda: None)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (old['id'],))
    current = turn(client, 'Recover it', old['id'])
    recovered = read(current, view='turn', id=str(old['id']))
    assert 'Private measured value' in recovered['text']
    with connection() as db:
        db.execute('UPDATE tasks SET state=\'running\',lease_until=now()+interval \'60 seconds\' WHERE id=%s', (current['id'],))
        current = db.execute('SELECT * FROM tasks WHERE id=%s', (current['id'],)).fetchone()
    tools.execute(current, 'lumen_conversation_read', dict(view='turn', id=str(old['id'])), uuid4(), lambda: None)
    with connection() as db:
        receipt = db.execute("SELECT result FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_conversation_read'",
                             (current['id'],)).fetchone()
        assert '_conversation_cipher' in receipt['result']
        assert 'Private measured value' not in json.dumps(receipt['result'])
    assert 'Private measured value' in tools.history(current)[0]['result']['text']
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (note['id'],))
    with pytest.raises(HTTPException):
        read(current, view='turn', id=str(old['id']))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException):
            tools.validate_reads(db, current, [current['id']])




def test_mobile_recovery_uses_current_grants_without_request_cookies(isolated_database):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    owner, _, mobile, device = paired_mobile()
    grants(owner, device, ['tasks', 'notes'])
    note = owner.post('/api/documents', json=dict(title='Source', body='Mobile permitted source', ai_allowed=True)).json()
    original = turn(owner, 'Use the source', result='Mobile permitted source',
                    attachments=[dict(id=note['id'], kind='note', revision=1, mode='reference')])
    response = mobile.post('/api/tasks', json=dict(prompt='Recover earlier context', parent_id=str(original['id']),
                           idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    with connection() as db:
        current = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                             (response.json()['id'],)).fetchone()
    assert 'Mobile permitted source' in read(current, view='turn', id=str(original['id']))['text']
    with pytest.raises(HTTPException):
        read({**current, 'generation': current['generation']+1})
    grants(owner, device, ['tasks'])
    with pytest.raises((HTTPException, RuntimeError)):
        read(current, view='turn', id=str(original['id']))


def test_project_reader_cannot_select_another_conversation(isolated_database):
    from test_project_chat import setup, start

    client, _, project, _ = setup()
    first = start(client, project).json()['task']
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Project answer' WHERE id=%s", (first['id'],))
    response = client.post('/api/tasks', json=dict(prompt='Continue the project', parent_id=first['id'],
                           idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    with connection() as db:
        current = db.execute('SELECT * FROM tasks WHERE id=%s', (response.json()['id'],)).fetchone()
    outside = turn(client, 'Outside this project')
    assert 'Project answer' in read(current, view='turn', id=first['id'])['text']
    with pytest.raises(HTTPException) as denied:
        read(current, view='turn', id=str(outside['id']))
    assert denied.value.status_code == 404


def test_revoked_ancestor_cannot_return_through_later_answers_beyond_ten_turns(isolated_database, monkeypatch):
    client, _ = account()
    note = client.post('/api/documents', json=dict(title='Source', body='Private ancestor', ai_allowed=True)).json()
    original = turn(client, 'Read the source')
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (original['id'],))
    tools.execute(original, 'lumen_notes_read', dict(id=note['id']), uuid4(), lambda: None)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Private ancestor' WHERE id=%s", (original['id'],))
    parent = original
    for index in range(12):
        parent = turn(client, f'Quote that answer {index}', parent['id'], result='Private ancestor')
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (note['id'],))
    pending = client.post('/api/tasks', json=dict(prompt='Continue', parent_id=str(parent['id']),
                          idempotency_key=str(uuid4()))).json()
    def forbidden(*args):
        raise AssertionError('A revoked ancestor reached the model')
    monkeypatch.setattr(native_worker,'run', forbidden)
    task_execution.execute(pending['id'])
    assert client.get('/api/tasks/'+pending['id']).json()['state'] == 'failed'
    with pytest.raises(HTTPException):
        read(parent, view='turn', id=str(parent['id']))


