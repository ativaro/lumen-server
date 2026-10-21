"""The narrow Compose HTTP pilot uses real cookies, row waits and actor transactions."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException, Response
from server.db import connection
from server.identity import digest
from server.translate import TextRequest, transform
from test_desktop_app_tasks import environment
from test_auth import account
from test_desktop_app_scopes import app_ticket, app_client
from test_desktop_app_session import EXCHANGE, web
from test_desktop_compose_pause import principal, wait_blocked


def snapshot(user):
    with connection() as db:
        return {
            'sessions': db.execute('SELECT * FROM sessions WHERE user_id=%s ORDER BY token_hash', (user['id'],)).fetchall(),
            'logins': db.execute('SELECT * FROM desktop_app_logins WHERE user_id=%s ORDER BY token_hash', (user['id'],)).fetchall(),
            **{table: db.execute('SELECT count(*) n FROM ' + table).fetchone()['n']
               for table in ('tasks', 'desktop_app_tasks', 'outbox', 'events')},
        }


@pytest.mark.parametrize('row', ['device', 'ticket', 'old_session'])
def test_exchange_rejects_deadline_crossed_during_actual_row_wait(environment, row):
    _, user, device, native, client, _ = environment
    body = app_ticket(native, user, device, 'compose')
    with connection() as db:
        db.execute("UPDATE desktop_app_logins SET expires=clock_timestamp()+interval '1 second' WHERE token_hash=%s", (digest(body['ticket']),))
    before = snapshot(user)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            if row == 'device':
                blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (device['id'],))
            elif row == 'ticket':
                blocker.execute('SELECT token_hash FROM desktop_app_logins WHERE token_hash=%s FOR UPDATE', (digest(body['ticket']),))
            else:
                blocker.execute('SELECT token_hash FROM sessions WHERE token_hash=%s FOR UPDATE', (digest(client.cookies.get('lumen_session')),))
            attempt = pool.submit(web().post, EXCHANGE, json=body)
            wait_blocked(blocker.info.backend_pid, attempt)
            Event().wait(1.05)
        result = attempt.result(timeout=5)
    assert result.status_code == 410, result.text
    assert 'set-cookie' not in result.headers
    assert snapshot(user) == before


def body(mode='correct'):
    return {'mode': mode, 'text': 'Synthetic Grüezi 世界', 'language': 'Deutsch',
            'style': '', 'idempotency_key': str(uuid4())}


@pytest.mark.parametrize('mode', ['translate', 'rewrite', 'correct'])
def test_real_http_translate_only_cookie_produces_one_bound_pure_text_job(environment, mode):
    owner, user, device, _, client, _ = environment
    request = body(mode)
    response = client.post('/api/translate', json=request)
    assert response.status_code == 200, response.text
    task = response.json()
    assert client.post('/api/translate', json=request).json()['id'] == task['id']
    assert client.post('/api/translate', json={**request, 'text': 'Changed'}).status_code == 409
    assert client.get('/api/tasks/' + task['id']).json()['id'] == task['id']
    assert owner.get('/api/tasks/' + task['id']).json()['id'] == task['id']
    assert not task['can_control'] and 'workspace_id' not in task and 'session_hash' not in task
    with connection() as db:
        binding = db.execute('SELECT * FROM desktop_app_tasks WHERE task_id=%s', (task['id'],)).fetchone()
        stored = db.execute('SELECT * FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert str(binding['device_id']) == device['id'] and str(binding['user_id']) == str(user['id'])
        assert binding['app'] == 'compose' and stored['kind'] == 'text_transform'
        assert stored['target'] == 'server' and not stored['tools_enabled'] and not stored['parent_id']
        assert not stored['attachments'] and not stored['context_ids'] and not stored['service_refs']
        assert not stored['history_snapshot'] and stored['conversation_id'] == stored['id']
        for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts'):
            assert db.execute('SELECT count(*) n FROM ' + table).fetchone()['n'] == 1


def test_fresh_cookie_reads_known_id_without_replay_or_binding_mutation(environment):
    _, user, device, native, client, _ = environment
    request = body()
    task = client.post('/api/translate', json=request).json()
    foreign, _ = account()
    assert foreign.get('/api/tasks/' + task['id']).status_code == 404
    replacement = app_client(native, user, device, 'compose')
    before = snapshot(user)
    assert replacement.get('/api/tasks/' + task['id']).json()['id'] == task['id']
    assert replacement.post('/api/translate', json=request).status_code == 403
    assert client.get('/api/tasks/' + task['id']).status_code in (401, 403)
    assert snapshot(user) == before


@pytest.mark.parametrize('app', ['notes', 'projects', 'code'])
def test_other_app_with_translate_grant_still_cannot_use_compose_http(environment, app):
    owner, user, device, native, client, _ = environment
    task = client.post('/api/translate', json=body()).json()
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate', app], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    other = app_client(native, user, device, app)
    before = snapshot(user)
    assert other.post('/api/translate', json=body()).status_code == 403
    assert other.get('/api/tasks/' + task['id']).status_code == 403
    assert snapshot(user) == before


@pytest.mark.parametrize('field', ['context_ids', 'attachments', 'service_ids', 'media_file', 'parent_id', 'model', 'tools_enabled', 'workspace_id', 'target', 'kind'])
def test_closed_translate_body_cannot_smuggle_other_capabilities(environment, field):
    _, user, _, _, client, _ = environment
    before = snapshot(user)
    result = client.post('/api/translate', json={**body(), field: True})
    assert result.status_code == 422, result.text
    assert snapshot(user) == before


def test_only_exact_two_new_http_operations_are_available(environment):
    _, user, _, _, client, _ = environment
    task = client.post('/api/translate', json=body()).json()
    before = snapshot(user)
    identity = task['id']
    for method, path, payload in [
        ('GET', '/api/tasks', None), ('GET', '/api/tasks?kind=text_transform&limit=20', None),
        ('POST', '/api/tasks', {'prompt': 'Forbidden', 'idempotency_key': str(uuid4())}),
        ('GET', '/api/tasks/' + identity + '/history', None),
        ('POST', '/api/tasks/' + identity + '/pause', {}),
        ('POST', '/api/tasks/' + identity + '/cancel', {}),
        ('GET', '/api/events', None), ('GET', '/api/files', None),
        ('GET', '/api/files/' + str(uuid4()) + '/content', None),
        ('GET', '/api/documents', None), ('GET', '/api/provider/models', None),
        ('GET', '/api/context/sources', None),
        ('POST', '/api/files/' + str(uuid4()) + '/save', {}),
        ('POST', '/api/documents', {'title': 'Forbidden'}),
    ]:
        response = client.request(method, path, json=payload)
        assert response.status_code == 403, (method, path, response.text)
    assert snapshot(user) == before
    assert client.post('/api/translate', json=body(), headers={'X-Lumen-CSRF': 'wrong'}).status_code == 403
    assert client.post('/api/translate', json=body(), headers={'Origin': 'https://foreign.invalid'}).status_code == 403
    assert snapshot(user) == before


def test_current_read_deadline_after_response_materialization_exposes_no_result(environment, monkeypatch):
    from server import jobs
    _, user, _, _, client, _ = environment
    task = client.post('/api/translate', json=body()).json()
    actor = principal(client)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    before = snapshot(user)
    original = jobs.public_task
    visited = []

    def delayed(row):
        result = original(row)
        visited.append(True)
        Event().wait(1.05)
        return result

    monkeypatch.setattr(jobs, 'public_task', delayed)
    result = client.get('/api/tasks/' + task['id'])
    assert visited and result.status_code == 403 and 'Synthetic' not in result.text
    assert snapshot(user) == before


def test_real_worker_http_result_needs_no_tasks_or_drive_grant(environment, monkeypatch, tmp_path):
    from server import worker
    _, user, _, _, client, _ = environment
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    with connection() as db:
        db.execute(worker.queue.schema_manager.get_schema())
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE kind='local'")
    task = client.post('/api/translate', json=body()).json()
    calls = []

    def model(row, context, check, progress):
        calls.append(row['id'])
        assert not row['tools_enabled'] and not context
        check()
        progress('Synthetic progress')
        return 'Synthetic corrected result 世界'

    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(task['id'])
    result = client.get('/api/tasks/' + task['id'])
    assert result.status_code == 200, result.text
    assert result.json()['state'] == 'completed' and result.json()['result'] == 'Synthetic corrected result 世界'
    assert len(calls) == 1 and result.json()['artifact_id'] and not result.json()['can_control']
    assert client.get('/api/files/' + result.json()['artifact_id'] + '/content').status_code == 403
    with connection() as db:
        assert db.execute('SELECT capabilities FROM devices WHERE id=%s', (environment[2]['id'],)).fetchone()['capabilities'] == ['translate']


def test_exchange_final_response_deadline_rolls_back_session_rotation(environment, monkeypatch):
    _, user, device, native, _, _ = environment
    body = app_ticket(native, user, device, 'compose')
    with connection() as db:
        db.execute("UPDATE desktop_app_logins SET expires=clock_timestamp()+interval '1 second' WHERE token_hash=%s", (digest(body['ticket']),))
    before = snapshot(user)
    original = Response.set_cookie
    visited = []

    def delayed(response, *args, **kwargs):
        original(response, *args, **kwargs)
        visited.append(True)
        Event().wait(1.05)

    monkeypatch.setattr(Response, 'set_cookie', delayed)
    result = web().post(EXCHANGE, json=body)
    assert visited and result.status_code == 410, result.text
    assert 'set-cookie' not in result.headers
    assert snapshot(user) == before


@pytest.mark.parametrize('http', [False, True])
def test_producer_response_deadline_rolls_back_real_insert_binding_queue_and_event(environment, monkeypatch, http):
    from server import translate
    _, user, _, _, client, _ = environment
    actor = principal(client)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    before = snapshot(user)
    original = translate.public_task
    visited = []

    def delayed(row):
        result = original(row)
        visited.append(True)
        Event().wait(1.05)
        return result

    monkeypatch.setattr(translate, 'public_task', delayed)
    body = TextRequest(mode='correct', text='Grüezi 世界', idempotency_key=str(uuid4()))
    if http:
        result = client.post('/api/translate', json=body.model_dump())
        assert visited and result.status_code == 403, result.text
    else:
        with pytest.raises(HTTPException) as error:
            transform(body, actor)
        assert visited and error.value.status_code == 403
    assert snapshot(user) == before
