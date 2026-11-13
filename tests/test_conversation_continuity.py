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

from server import assistant_tools as tools, jobs, native_tools

import native_worker as task_execution
from server.db import connection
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
    return tools.invoke(task, 'lumen_conversation_read', arguments, uuid4())


def test_recovery_pages_beyond_ten_turns_and_reads_tail_corrections(isolated_database):
    client, _ = account()
    assert 'lumen_conversation_read' not in {row['name'] for row in client.get('/api/assistant/tools').json()}
    turns = []
    for index in range(14):
        turns.append(turn(client, f'Original request {index}', turns[-1]['id'] if turns else None,
                          result=('x' * 18000 + '\nCorrection: status remains uncertain') if not index else 'Done'))
    latest = turns[-1]
    with connection(latest['actor_id']) as db:
        assert len(jobs.history(db, latest['id'])) == 10
    first = read(latest)
    second = read(latest, before=first['next'])
    assert [row['id'] for row in first['items'] + second['items']] == [str(t['id']) for t in reversed(turns)]
    assert second['next'] is None
    original = read(latest, view='turn', id=str(turns[0]['id']))
    assert original['next_offset'] and original['evidence']['turns'][0]['id'] == str(turns[0]['id'])
    tail = read(latest, view='turn', id=str(turns[0]['id']), offset=original['next_offset'])
    assert 'Correction: status remains uncertain' in tail['text']
    assert tail['next_offset'] is None
    other = turn(client, 'Different conversation')
    for args in (dict(before=str(other['id'])), dict(view='turn', id=str(other['id']))):
        with pytest.raises(HTTPException) as denied:
            read(latest, **args)
        assert denied.value.status_code == 404
    with pytest.raises(ValidationError):
        read(latest, conversation_id=str(other['id']))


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


def test_start_projection_keeps_original_ids_latest_corrections_and_partial_status(isolated_database, monkeypatch):
    client, _ = account()
    original = turn(client, 'Original objective')
    parent = original
    for index in range(12):
        parent = turn(client, f'Follow-up {index}', parent['id'], result='x' * 10000)
    with connection() as db:
        db.execute("UPDATE tasks SET state='interrupted',result=%s WHERE id=%s",
                   ('x' * 10000 + '\nCorrection: still uncertain, nothing saved', parent['id']))
    pending = client.post('/api/tasks', json=dict(prompt='Continue accurately', parent_id=str(parent['id']),
                          idempotency_key=str(uuid4()))).json()
    captured = []
    monkeypatch.setattr(native_worker,'run', lambda task, context, check, progress: captured.append(context) or 'Done')
    monkeypatch.setattr('server.memory_learner.learn', lambda task: None)
    task_execution.execute(pending['id'])
    assert len(captured) == 1
    context = captured[0]
    assert 'Original objective' in context and str(original['id']) in context
    assert 'Correction: still uncertain, nothing saved' in context
    assert 'interrupted' in context and 'lumen_conversation_read' in context
    assert len(context) < 15000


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


def test_hundred_turn_reader_has_bounded_output_and_bulk_ancestor_validation(isolated_database, monkeypatch):
    client, _ = account()
    original = turn(client, 'Keep the original objective')
    with connection() as db:
        db.execute("""WITH ids AS MATERIALIZED (
            SELECT n,gen_random_uuid() AS id FROM generate_series(1,99) n
        ) INSERT INTO tasks(id,parent_id,conversation_id,data_owner,actor_id,title,prompt,result,kind,target,state,
                            idempotency_key,request_hash,created)
          SELECT id,coalesce(lag(id) OVER(ORDER BY n),%s),%s,%s,%s,'Continuity fixture',
                 'Follow-up '||n,'Uncertain; inspect actual receipts','assistant','server','completed',
                 id::text,id::text,%s::timestamptz+n*interval '1 microsecond' FROM ids""",
            (original['id'], original['conversation_id'], original['data_owner'], original['actor_id'], original['created']))
        current = db.execute('SELECT * FROM tasks WHERE conversation_id=%s ORDER BY created DESC,id DESC LIMIT 1',
                             (original['conversation_id'],)).fetchone()
        early = db.execute('SELECT * FROM tasks WHERE conversation_id=%s ORDER BY created,id OFFSET 11 LIMIT 1',
                           (original['conversation_id'],)).fetchone()
    execute = psycopg.Connection.execute
    queries = [0]
    def counted(db, *args, **kwargs):
        queries[0] += 1
        return execute(db, *args, **kwargs)
    monkeypatch.setattr(psycopg.Connection, 'execute', counted)
    started = perf_counter()
    early_page = read(early)
    early_ms, early_queries = (perf_counter()-started)*1000, queries[0]
    assert len(early_page['items']) == 10
    elapsed, query_counts, lengths = [], [], []
    for _ in range(5):
        count = queries[0]
        started = perf_counter()
        page = read(current)
        elapsed.append((perf_counter()-started)*1000)
        query_counts.append(queries[0]-count)
        lengths.append(len(json.dumps(page)))
        assert len(page['items']) == 10 and page['next']
    with connection(current['actor_id']) as db:
        assert len(jobs.conversation_ancestors(db, current, [current['id']])) == 100
        projection = jobs.conversation_projection(jobs.history(db, current['id'])[:-1], original)
    assert len(projection) < 15000 and max(lengths) < 15000
    print('continuity-runtime '+json.dumps(dict(turns=100, samples=len(elapsed),
        p50_ms=round(median(elapsed),2), p95_ms=round(sorted(elapsed)[ceil(.95*len(elapsed))-1],2),
        queries=query_counts, twelve_turn_ms=round(early_ms,2), twelve_turn_queries=early_queries,
        page_characters=max(lengths), projection_characters=len(projection))))
