"""Pause is a mutation of the originating Compose task, never a read-side takeover."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request
from server.auth import current_user
from server.db import connection
from server.handoffs import pause
from server.jobs import get_task
from server.translate import TextRequest, transform
from test_auth import account
from test_desktop_app_tasks import environment, queued
from test_desktop_app_scopes import app_client
from test_account_sync import share


def profile_path(token):
    """A read the session kind may use; /api/me itself is served natively."""
    from server.identity import digest
    with connection() as db:
        row = db.execute("SELECT d.kind,a.app FROM sessions s LEFT JOIN devices d ON d.id=s.device_id"
                         " LEFT JOIN desktop_app_logins a ON a.session_hash=s.token_hash WHERE s.token_hash=%s",
                         (digest(token),)).fetchone()
    if row and row['kind'] == 'desktop':
        if row['app'] == 'vault':  # the Vault app's only remaining Python route (one-use consent execution)
            return '/api/vault/assistant/requests/{identity}/approve'
        return '/api/note-collections' if row['app'] == 'notes' else '/api/tasks/{identity}'
    return '/api/mobile/events/stream'


def principal(client):
    token = client.cookies.get('lumen_session')
    path = profile_path(token)
    request = Request({'type':'http', 'method':'POST' if path.endswith('/approve') else 'GET', 'path':path,
                       'headers':[(b'cookie', ('lumen_session=' + token).encode())],
                       'route':SimpleNamespace(path=path)})
    return current_user(request)


def expose_corrupt_bound_row(task, owner, reader, role='editor'):
    """An actual project row is visible to the member but loses its private execution proof."""
    scope = share(owner, reader, role)
    with connection() as db:
        db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s', (scope, task['id']))
    with connection(reader['id']) as db:
        assert db.execute('SELECT id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
    return scope


@pytest.fixture
def paused_task(environment):
    task, _ = queued(environment)
    actor = principal(environment[4])
    assert actor['desktop_app'] == 'compose'
    return environment, task, actor


def snapshot(identity):
    with connection() as db:
        return {'task':db.execute('SELECT state,revision,result,target,generation FROM tasks WHERE id=%s', (identity,)).fetchone(),
                'events':db.execute("SELECT id,kind,payload FROM events WHERE payload->>'id'=%s ORDER BY id", (str(identity),)).fetchall(),
                'outbox':db.execute('SELECT * FROM outbox WHERE task_id=%s', (identity,)).fetchall(),
                'binding':db.execute('SELECT * FROM desktop_app_tasks WHERE task_id=%s', (identity,)).fetchone()}


def wait_blocked(blocker, future):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as db:
            if db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker,)).fetchone():
                return
        if future.done():
            break
        Event().wait(0.01)
    raise AssertionError('No actual PostgreSQL blocker observed')


def revoke(environment):
    owner, user, device, *_ = environment
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas':[], 'revision':owner.get(path).json()['revision']}).raise_for_status()


def test_owner_browser_reads_but_cannot_pause_or_publish_event(paused_task):
    environment, task, actor = paused_task
    owner = environment[0]
    assert owner.get('/api/tasks/' + str(task['id'])).status_code == 200
    before = snapshot(task['id'])
    response = owner.post('/api/tasks/' + str(task['id']) + '/pause')
    after = snapshot(task['id'])
    assert (response.status_code, after['task']['state'], len(after['events']) - len(before['events'])) == (403, 'queued', 0)
    assert after == before


def test_new_real_session_can_read_but_cannot_take_over_pause(paused_task):
    environment, task, actor = paused_task
    owner, user, device, native, *_ = environment
    replacement = principal(app_client(native, user, device, 'compose'))
    assert get_task(task['id'], replacement)['id'] == task['id']
    before = snapshot(task['id'])
    with pytest.raises(HTTPException) as error:
        pause(task['id'], replacement)
    assert error.value.status_code == 403 and snapshot(task['id']) == before


def test_foreign_account_pause_preserves_existing_rls(paused_task):
    _, task, _ = paused_task
    stranger, _ = account()
    before = snapshot(task['id'])
    assert stranger.post('/api/tasks/' + str(task['id']) + '/pause').status_code == 404
    assert snapshot(task['id']) == before


def test_readable_foreign_editor_has_no_originating_app_authority(paused_task):
    environment, task, _ = paused_task
    stranger, person = account()
    assert environment[0].get('/api/tasks/' + str(task['id'])).status_code == 200
    expose_corrupt_bound_row(task, environment[1], person)
    assert stranger.get('/api/tasks/' + str(task['id'])).status_code == 403
    before = snapshot(task['id'])
    response = stranger.post('/api/tasks/' + str(task['id']) + '/pause')
    assert response.status_code == 403, response.text
    assert snapshot(task['id']) == before


@pytest.mark.parametrize('state,expected', [('queued','paused'), ('running','pause_requested')])
def test_original_real_app_principal_pauses_internally_without_opening_route(paused_task, state, expected):
    environment, task, actor = paused_task
    with connection() as db:
        db.execute('UPDATE tasks SET state=%s WHERE id=%s', (state, task['id']))
    before = snapshot(task['id'])
    assert environment[4].post('/api/tasks/' + str(task['id']) + '/pause').status_code == 403
    assert snapshot(task['id']) == before
    result = pause(task['id'], actor)
    after = snapshot(task['id'])
    assert result['state'] == expected and after['task']['state'] == expected
    assert after['task']['revision'] == before['task']['revision'] + 1
    assert len(after['events']) == len(before['events']) + 1 and after['events'][-1]['kind'] == 'task.changed'
    assert after['binding'] == before['binding'] and after['outbox'] == before['outbox']


@pytest.mark.parametrize('change', ['grant','expiry'])
def test_pause_rechecks_authority_after_real_initial_guard_wait(paused_task, change):
    environment, task, actor = paused_task
    before = snapshot(task['id'])
    if change == 'expiry':
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('desktop-task:' + str(task['id']),))
            attempt = pool.submit(pause, task['id'], actor)
            wait_blocked(blocker.info.backend_pid, attempt)
            if change == 'grant':
                revoke(environment)
            else:
                Event().wait(1.05)
        with pytest.raises(HTTPException) as error:
            attempt.result(timeout=5)
    assert error.value.status_code == 403 and snapshot(task['id']) == before


def test_pause_rechecks_real_expiry_after_event_publication_wait(paused_task):
    _, task, actor = paused_task
    before = snapshot(task['id'])
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (str(task['data_owner']),))
            attempt = pool.submit(pause, task['id'], actor)
            wait_blocked(blocker.info.backend_pid, attempt)
            assert snapshot(task['id']) == before
            Event().wait(1.05)
        with pytest.raises(HTTPException) as error:
            attempt.result(timeout=5)
    assert error.value.status_code == 403 and snapshot(task['id']) == before


def test_pause_holds_revocation_until_authorized_commit(paused_task):
    environment, task, actor = paused_task
    before = snapshot(task['id'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (str(task['data_owner']),))
            attempt = pool.submit(pause, task['id'], actor)
            wait_blocked(blocker.info.backend_pid, attempt)
            with connection() as db:
                publisher = db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker.info.backend_pid,)).fetchone()['pid']
            removal = pool.submit(revoke, environment)
            wait_blocked(publisher, removal)
            with connection() as db:
                assert db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid)) AND wait_event_type='Lock' AND wait_event IN ('transactionid','tuple')", (publisher,)).fetchone(), 'Revoke must wait on held authority rows, not the event advisory queue'
            assert not removal.done() and snapshot(task['id']) == before
        assert attempt.result(timeout=5)['state'] == 'paused'
        removal.result(timeout=5)
    after = snapshot(task['id'])
    assert after['task']['revision'] == before['task']['revision'] + 1
    assert len(after['events']) == len(before['events']) + 1 and after['binding'] == before['binding']
    with pytest.raises(HTTPException) as error:
        pause(task['id'], actor)
    assert error.value.status_code == 403 and snapshot(task['id']) == after


@pytest.mark.parametrize('kind', ['browser-text','native-text','assistant','native-assistant'])
def test_existing_unbound_and_native_pause_paths_remain_usable(environment, kind):
    owner, user, device, native, *_ = environment
    if kind in ('browser-text','native-text'):
        if kind == 'browser-text':
            actor = principal(owner)
        else:
            from server.devices import device_user
            actor = device_user(Request({'type':'http','headers':[(b'authorization',native.headers['Authorization'].encode())]}))
        task = transform(TextRequest(text='Existing unbound text',mode='correct',idempotency_key=str(uuid4())), actor)
    else:
        body = {'prompt':'Existing assistant pause','idempotency_key':str(uuid4())}
        if kind == 'native-assistant':
            paired = owner.post('/api/devices', json={'name':'Existing native executor','capabilities':['tasks','desktop']}).json()
            body['target'] = paired['id']
        response = owner.post('/api/tasks',json=body)
        assert response.status_code == 200, response.text
        task = response.json()
    before = snapshot(task['id'])
    assert before['binding'] is None
    response = owner.post('/api/tasks/' + str(task['id']) + '/pause')
    assert response.status_code == 200 and response.json()['state'] == 'paused', response.text
    after = snapshot(task['id'])
    assert after['task']['revision'] == before['task']['revision'] + 1
    assert len(after['events']) == len(before['events']) + 1 and after['binding'] is None
