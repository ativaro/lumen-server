"""Creation and its current-reader response commit together; no workers or models."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server import jobs
from server.db import connection
from test_auth import account
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_pause import principal, wait_blocked


@pytest.fixture(params=['task'])
def creation(request, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    return client, principal(client), '/api/tasks', {
        'kind': 'summary', 'prompt': 'Synthetic creation 世界', 'idempotency_key': str(uuid4()),
    }


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts', 'events')}


def expires_during_response(monkeypatch, client, boundary):
    actor = principal(client)
    original_event, original_public = jobs.event, jobs.public_task
    inserted, built = [], []

    def event(db, storage, kind, payload):
        original_event(db, storage, kind, payload)
        if kind == 'task.created':
            assert db.execute('SELECT id FROM tasks WHERE id=%s', (payload['id'],)).fetchone()
            assert db.execute('SELECT task_id FROM outbox WHERE task_id=%s', (payload['id'],)).fetchone()
            inserted.append(payload['id'])
            if boundary == 'event':
                Event().wait(1.05)

    def public(row):
        value = original_public(row)
        built.append(value['id'])
        if boundary == 'payload':
            Event().wait(1.05)
        return value

    monkeypatch.setattr(jobs, 'event', event)
    monkeypatch.setattr(jobs, 'public_task', public)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    return inserted, built


def test_normal_response_preserves_enrichment_and_replay(creation):
    client, actor, path, body = creation
    before = snapshot()
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task['can_write'] is True and task['can_control'] is True
    assert {'routine_name', 'routine_enabled', 'current_routine_revision', 'project_item_id',
            'project_item_title', 'project_kind', 'conversation_title', 'project_context'} <= task.keys()
    assert not {'workspace_id', 'workspace_title', 'session_hash', 'contract_hash'} & task.keys()
    after = snapshot()
    assert len(after['tasks']) == len(before['tasks']) + 1
    assert len(after['outbox']) == len(before['outbox']) + 1
    assert after['desktop_app_task_inserts'] == before['desktop_app_task_inserts']
    assert after['desktop_app_tasks'] == before['desktop_app_tasks']
    assert len(after['events']) == len(before['events']) + 1
    replay = client.post(path, json=body)
    assert replay.status_code == 200 and replay.json()['id'] == task['id'], replay.text
    assert snapshot() == after
    assert client.get('/api/tasks/' + task['id']).status_code == 200


@pytest.mark.parametrize('boundary', ['event', 'payload'])
def test_actual_expiry_rolls_back_creation_and_queue(creation, monkeypatch, boundary):
    client, actor, path, body = creation
    before = snapshot()
    inserted, built = expires_during_response(monkeypatch, client, boundary)
    response = client.post(path, json=body)
    assert inserted and (boundary != 'payload' or built)
    assert response.status_code == 403, response.text
    assert snapshot() == before


def test_replay_denial_preserves_existing_task_and_receipt(creation, monkeypatch):
    client, actor, path, body = creation
    first = client.post(path, json=body)
    assert first.status_code == 200, first.text
    before = snapshot()
    inserted, built = expires_during_response(monkeypatch, client, 'payload')
    denied = client.post(path, json=body)
    assert not inserted and built
    assert denied.status_code == 403, denied.text
    assert snapshot() == before


def test_current_reader_holds_logout_until_creation_commit(creation, monkeypatch):
    client, actor, path, body = creation
    ready, release = Event(), Event()
    original_event, original_public = jobs.event, jobs.public_task
    writer = []

    def event(db, storage, kind, payload):
        original_event(db, storage, kind, payload)
        if kind == 'task.created':
            writer.append(db.info.backend_pid)

    def public(row):
        value = original_public(row)
        ready.set()
        assert release.wait(8), 'creation response was not released'
        return value

    monkeypatch.setattr(jobs, 'event', event)
    monkeypatch.setattr(jobs, 'public_task', public)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempt = pool.submit(client.post, path, json=body)
        try:
            assert ready.wait(8) and writer
            logout = pool.submit(client.post, '/api/auth/logout')
            wait_blocked(writer[0], logout)
            assert not logout.done()
        finally:
            release.set()
        response = attempt.result(timeout=8)
        assert response.status_code == 200, response.text
        assert logout.result(timeout=8).status_code == 200
    assert client.get('/api/tasks/' + response.json()['id']).status_code == 401
    with pytest.raises(HTTPException) as denied:
        jobs.get_task(response.json()['id'], actor)
    assert denied.value.status_code == 403
    with connection() as db:
        assert db.execute('SELECT id FROM tasks WHERE id=%s', (response.json()['id'],)).fetchone()


@pytest.mark.parametrize('boundary', ['event', 'payload'])
def test_bound_internal_creator_also_rolls_back_binding(environment, monkeypatch, boundary):
    owner, user, device, native, client, actor = environment
    before = snapshot()
    inserted, built = expires_during_response(monkeypatch, client, boundary)
    body = jobs.TaskRequest(prompt='Synthetic Compose input 世界', kind='text_transform', idempotency_key=str(uuid4()))
    # This exercises the existing internal creator, not an opened Compose HTTP route.
    with pytest.raises(HTTPException) as denied:
        jobs.create_task(body, actor)
    assert denied.value.status_code == 403
    assert inserted and (boundary != 'payload' or built)
    assert snapshot() == before


def test_task_request_conflict_remains_409():
    client, user = account()
    body = {'kind': 'summary', 'prompt': 'Original', 'idempotency_key': str(uuid4())}
    assert client.post('/api/tasks', json=body).status_code == 200
    before = snapshot()
    assert client.post('/api/tasks', json={**body, 'prompt': 'Different'}).status_code == 409
    assert snapshot() == before
