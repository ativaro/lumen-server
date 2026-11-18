"""Native file actions use the actual artifact reader, never an owner file join."""
from rust_tool_fixture import native_artifact_route as native_artifact_route
from test_rust_api import rust_server as rust_server

from concurrent.futures import ThreadPoolExecutor
import hashlib
from threading import Event
from time import monotonic
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
import file_fixtures as files
import paired_mcp as mcp
from gateway_app import app
from database import connection
from database import DataOwner
from paired_mcp import token_user
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_artifact_reads import published as published
from test_desktop_compose_pause import wait_blocked
from test_auth import account
from test_account_sync import share


@pytest.fixture
def native_files(published):
    env, task, identity, data = published
    owner, user = env[:2]
    device = owner.post('/api/devices', json={
        'name': 'Lumen artifact-only consumer', 'capabilities': ['desktop', 'artifacts'],
    }).json()
    actor = token_user(device['token'])
    actor['_test_bearer'] = device['token']
    assert set(actor['capabilities']) == {'desktop', 'artifacts'}
    assert 'csrf' not in actor and 'device_kind' not in actor
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    ordinary = files.immutable_file(uuid4(), DataOwner(user['id']), user,
                                    'ordinary.txt', b'Independent user file', 'text/plain')
    return env, task, identity, data, device, actor, native, ordinary


def open_on_self(actor, identity):
    return mcp.call('lumen_server_open_artifact', {'file_id': str(identity)}, bearer=actor['_test_bearer'])


@pytest.mark.parametrize('kind', ['user', 'result'])
def test_actual_native_without_tasks_opens_previews_and_replays(native_files, kind):
    env, task, identity, data, device, actor, native, ordinary = native_files
    source = identity if kind == 'result' else ordinary['id']
    # A fresh reader is independent of the original producing cookie.
    with connection() as db:
        db.execute('DELETE FROM sessions WHERE csrf=%s', (env[5]['csrf'],))
    action = open_on_self(actor, source)
    path = '/bridge/actions/' + action['id']
    preview = native.get(path)
    assert preview.status_code == 200, preview.text
    expected = data if kind == 'result' else b'Independent user file'
    assert preview.json()['size'] == len(expected)
    assert preview.json()['sha256'] == hashlib.sha256(expected).hexdigest()
    assert preview.json()['name'].endswith('.md' if kind == 'result' else 'ordinary.txt')
    assert preview.json()['file_id'] == str(source)
    claimed = native.post(path, json={'revision': 1, 'state': 'claimed'})
    assert claimed.status_code == 200, claimed.text
    replay = native.post(path, json={'revision': 1, 'state': 'claimed'})
    assert replay.status_code == 200 and replay.json().get('replayed'), replay.text
    completed = native.post(path, json={'revision': 2, 'state': 'completed'})
    assert completed.status_code == 200, completed.text
    replay = native.post(path, json={'revision': 2, 'state': 'completed'})
    assert replay.status_code == 200 and replay.json().get('replayed'), replay.text


def test_parallel_actual_mcp_self_sends_terminate_without_lock_upgrades(native_files):
    _, _, identity, _, device, actor, _, _ = native_files
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(open_on_self, actor, identity) for _ in range(2)]
        results = [attempt.result(timeout=12) for attempt in attempts]
    assert len({row['id'] for row in results}) == 2
    assert all(row['device_id'] == device['id'] for row in results)


@pytest.mark.parametrize('operation', ['preview', 'decision', 'replay'])
@pytest.mark.parametrize('damage', ['source_owner', 'kind', 'pointer'])
def test_actual_file_source_loss_denies_metadata_decision_and_replay(native_files, operation, damage):
    env, task, identity, _, _, actor, native, _ = native_files
    action = open_on_self(actor, identity)
    path = '/bridge/actions/' + action['id']
    if operation == 'replay':
        native.post(path, json={'revision': 1, 'state': 'claimed'}).raise_for_status()
    _, foreign = account()
    with connection() as db:
        before = db.execute('SELECT * FROM desktop_actions WHERE id=%s', (action['id'],)).fetchone()
        if damage == 'source_owner':
            db.execute('UPDATE files SET data_owner=%s WHERE id=%s', (DataOwner(foreign['id']), identity))
        elif damage == 'kind':
            db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (task['id'],))
        else:
            db.execute('UPDATE tasks SET artifact_id=NULL WHERE id=%s', (task['id'],))
    # Direct provenance mutations are corruption hardening, not a public editing capability.
    response = native.get(path) if operation == 'preview' else native.post(
        path, json={'revision': 1, 'state': 'claimed'})
    assert response.status_code in (403, 404, 409), response.text
    assert not {'name', 'mime', 'size', 'sha256', 'file_id'} & response.json().keys()
    with connection() as db:
        assert db.execute('SELECT * FROM desktop_actions WHERE id=%s', (action['id'],)).fetchone() == before


def wait_expired(expiry):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as db:
            if db.execute('SELECT %s::timestamptz<=clock_timestamp() expired', (expiry,)).fetchone()['expired']:
                return
        Event().wait(0.01)
    raise AssertionError('Actual PostgreSQL expiry did not elapse')


@pytest.mark.parametrize('loss', ['expired', 'logout'])
def test_browser_send_rechecks_actual_cookie_after_target_device_wait(native_files, loss):
    env, _, identity, _, device, _, _, _ = native_files
    owner = env[0]
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (device['id'],))
            if loss == 'expired':
                with connection() as db:
                    expiry = db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' "
                                        'WHERE csrf=%s RETURNING expires', (owner.headers['X-Lumen-CSRF'],)).fetchone()['expires']
            attempt = pool.submit(owner.post, '/api/devices/' + device['id'] + '/open-artifact',
                                  json={'file_id': str(identity)})
            wait_blocked(blocker.info.backend_pid, attempt)
            if loss == 'expired':
                wait_expired(expiry)
            else:
                owner.post('/api/auth/logout').raise_for_status()
        response = attempt.result(timeout=8)
    assert response.status_code == 403, response.text
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM desktop_actions WHERE file_id=%s', (identity,)).fetchone()['n'] == 0


@pytest.mark.parametrize('operation', ['preview', 'decision', 'replay'])
def test_native_action_expiry_after_actual_action_row_wait(native_files, operation):
    _, _, identity, _, _, actor, native, _ = native_files
    action = open_on_self(actor, identity)
    path = '/bridge/actions/' + action['id']
    if operation == 'replay':
        native.post(path, json={'revision': 1, 'state': 'claimed'}).raise_for_status()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            expiry = blocker.execute("UPDATE desktop_actions SET expires=clock_timestamp()+interval '1 second' "
                                     'WHERE id=%s RETURNING expires', (action['id'],)).fetchone()['expires']
            before = blocker.execute('SELECT state,revision,result FROM desktop_actions WHERE id=%s',
                                     (action['id'],)).fetchone()
            attempt = pool.submit(native.get, path) if operation == 'preview' else pool.submit(
                native.post, path, json={'revision': 1, 'state': 'claimed'})
            wait_blocked(blocker.info.backend_pid, attempt)
            wait_expired(expiry)
        response = attempt.result(timeout=8)
    assert response.status_code == 410, response.text
    with connection() as db:
        assert db.execute('SELECT state,revision,result FROM desktop_actions WHERE id=%s',
                          (action['id'],)).fetchone() == before






def test_current_reader_holds_real_device_revoke_until_action_finishes(native_files):
    env, _, identity, _, device, actor, native, _ = native_files
    action = open_on_self(actor, identity)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM files WHERE id=%s FOR UPDATE', (identity,))
            attempt = pool.submit(native.get, '/bridge/actions/' + action['id'])
            wait_blocked(blocker.info.backend_pid, attempt)
            with connection() as db:
                reader = db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() '
                                    'AND %s=ANY(pg_blocking_pids(pid))', (blocker.info.backend_pid,)).fetchone()['pid']
            removal = pool.submit(env[0].delete, '/api/devices/' + device['id'])
            wait_blocked(reader, removal)
        assert attempt.result(timeout=8).status_code == 200
        removal.result(timeout=8).raise_for_status()
    assert native.get('/bridge/actions/' + action['id']).status_code == 401


def test_completed_device_revoke_precedes_stale_real_native_principal(native_files):
    env, _, identity, _, device, actor, _, _ = native_files
    env[0].delete('/api/devices/' + device['id']).raise_for_status()
    with pytest.raises(HTTPException) as denied:
        open_on_self(actor, identity)
    # A removed device's key no longer authenticates at all.
    assert denied.value.status_code == 401
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM desktop_actions WHERE device_id=%s',
                          (device['id'],)).fetchone()['n'] == 0




def test_user_disable_waits_for_authorized_send_without_user_device_session_cycle(native_files):
    env, _, identity, _, device, _, _, _ = native_files
    owner, user = env[:2]
    admin, administrator = account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (administrator['id'],))
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (device['id'],))
            sending = pool.submit(owner.post, '/api/devices/' + device['id'] + '/open-artifact',
                                  json={'file_id': str(identity)})
            wait_blocked(blocker.info.backend_pid, sending)
            with connection() as db:
                sender = db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() '
                                    'AND %s=ANY(pg_blocking_pids(pid))', (blocker.info.backend_pid,)).fetchone()['pid']
            disabling = pool.submit(admin.post, '/api/people/' + str(user['id']) + '/disable')
            wait_blocked(sender, disabling)
        assert sending.result(timeout=8).status_code == 200
        disabling.result(timeout=8).raise_for_status()
    assert owner.get('/api/me').status_code == 401
