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
from server import files, mcp
from server.app import app
from server.db import connection
from server.data_ownership import DataOwner
from server.devices import token_user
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
    marker = mcp.caller.set(actor)
    credential = mcp._bearer.set(actor['_test_bearer'])
    try:
        return mcp.lumen_server_open_artifact(str(identity))
    finally:
        mcp._bearer.reset(credential)
        mcp.caller.reset(marker)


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
    assert native.post(path, json={'revision': 1, 'state': 'claimed'}).json()['replayed']
    completed = native.post(path, json={'revision': 2, 'state': 'completed'})
    assert completed.status_code == 200, completed.text
    assert native.post(path, json={'revision': 2, 'state': 'completed'}).json()['replayed']


def test_parallel_actual_mcp_self_sends_terminate_without_lock_upgrades(native_files):
    _, _, identity, _, device, actor, _, _ = native_files
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(open_on_self, actor, identity) for _ in range(2)]
        results = [attempt.result(timeout=12) for attempt in attempts]
    assert len({row['id'] for row in results}) == 2
    assert all(row['device_id'] == device['id'] for row in results)


def test_file_guards_and_action_sql_share_actual_actor_transaction(native_files, monkeypatch):
    _, _, identity, _, _, actor, native, _ = native_files
    original_read, original_execute = files._read_file, psycopg.Connection.execute
    reads, actions = [], []

    def state(db):
        return original_execute(db, "SELECT pg_backend_pid() pid,txid_current() tx,current_role role,"
                                "lumen_uid()::text actor,current_setting('lumen.user_id',true) guc").fetchone()

    def reading(db, identity, user, **kwargs):
        before = state(db)
        row = original_read(db, identity, user, **kwargs)
        assert state(db) == before
        reads.append(before)
        return row

    def executing(db, query, *args, **kwargs):
        text = query if isinstance(query, str) else query.as_string(db)
        if 'desktop_actions' in text and ('FOR UPDATE' in text or text.startswith(('INSERT', 'UPDATE'))):
            actions.append(state(db))
        return original_execute(db, query, *args, **kwargs)

    monkeypatch.setattr(files, '_read_file', reading)
    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    action = open_on_self(actor, identity)
    # Native send is covered by real PostgreSQL wait/expiry cases below;
    # this instrumentation applies to the remaining Python action consumers.
    path = '/bridge/actions/' + action['id']
    for operation in ('preview', 'decision', 'replay'):
        reads.clear()
        actions.clear()
        response = native.get(path) if operation == 'preview' else native.post(
            path, json={'revision': 1, 'state': 'claimed'})
        assert response.status_code == 200, response.text
        assert reads and actions
        assert all(row['role'] == 'lumen_app' and row['actor'] == str(actor['id']) for row in reads)
        assert all(row['actor'] == str(actor['id']) and row['guc'] == str(actor['id']) for row in actions)
        assert len({(row['pid'], row['tx']) for row in reads + actions}) == 1
        assert bool(response.json().get('replayed')) == (operation == 'replay')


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


def test_result_guard_sql_error_preserves_real_actor_and_outer_transaction(native_files, monkeypatch):
    _, _, identity, _, _, actor, _, _ = native_files
    original = psycopg.Connection.execute

    def failing(db, query, *args, **kwargs):
        if isinstance(query, str) and query.startswith('SELECT lumen_lock_desktop_task_result('):
            return original(db, 'SELECT * FROM nonexistent_native_consumer_fixture')
        return original(db, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, 'execute', failing)
    with connection(actor['id']) as db:
        query = "SELECT current_role role,lumen_uid()::text actor,current_setting('lumen.user_id',true) guc,txid_current() tx"
        before = db.execute(query).fetchone()
        with pytest.raises(psycopg.errors.UndefinedTable):
            files._consumer_file(db, identity, actor)
        assert db.execute(query).fetchone() == before
        assert before['role'] == 'lumen_app' and before['actor'] == str(actor['id'])
        assert db.execute('SELECT id FROM files WHERE id=%s', (identity,)).fetchone()['id'] == identity


def test_source_guard_refuses_actual_owner_connection_without_changing_it(native_files):
    _, _, identity, _, _, actor, _, _ = native_files
    with connection() as db:
        query = "SELECT current_role role,current_setting('lumen.user_id',true) guc,txid_current() tx"
        before = db.execute(query).fetchone()
        with pytest.raises(HTTPException) as denied:
            files._consumer_file(db, identity, actor)
        assert denied.value.status_code == 403
        assert db.execute(query).fetchone() == before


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
    assert denied.value.status_code == 403
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM desktop_actions WHERE device_id=%s',
                          (device['id'],)).fetchone()['n'] == 0


def test_source_acl_change_between_owner_guard_and_file_lock_fails_closed(native_files, monkeypatch):
    _, _, _, _, _, actor, _, ordinary = native_files
    _, other = account()
    scope = share(other, actor, 'editor')
    original = psycopg.Connection.execute
    entered, release = Event(), Event()

    def executing(db, query, *args, **kwargs):
        result = original(db, query, *args, **kwargs)
        if isinstance(query, str) and query == 'SELECT lumen_data_role(%s) AS role':
            entered.set()
            assert release.wait(4)
        return result

    monkeypatch.setattr(psycopg.Connection, 'execute', executing)

    def read():
        with connection(actor['id']) as db:
            return files._consumer_file(db, ordinary['id'], actor)

    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(read)
        try:
            assert entered.wait(3)
            # The new project source stays readable; the captured ownership must still match.
            with connection() as db:
                db.execute('UPDATE files SET data_owner=%s WHERE id=%s',
                           (scope, ordinary['id']))
        finally:
            release.set()
        with pytest.raises(HTTPException) as denied:
            attempt.result(timeout=6)
        assert denied.value.status_code == 409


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


def test_actual_expiry_after_decision_sql_rolls_back_before_dto(native_files, monkeypatch):
    _, _, identity, _, _, actor, native, _ = native_files
    action = open_on_self(actor, identity)
    with connection() as db:
        expiry = db.execute("UPDATE desktop_actions SET expires=clock_timestamp()+interval '1 second' "
                            'WHERE id=%s RETURNING expires', (action['id'],)).fetchone()['expires']
    original = psycopg.Connection.execute
    entered, release = Event(), Event()

    def executing(db, query, *args, **kwargs):
        result = original(db, query, *args, **kwargs)
        if isinstance(query, str) and query.startswith('UPDATE desktop_actions SET state='):
            entered.set()
            assert release.wait(4)
        return result

    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt = pool.submit(native.post, '/bridge/actions/' + action['id'],
                              json={'state': 'claimed', 'revision': 1})
        try:
            assert entered.wait(3)
            wait_expired(expiry)
        finally:
            release.set()
        response = attempt.result(timeout=6)
    assert response.status_code == 410, response.text
    with connection() as db:
        row = db.execute('SELECT state,revision,result FROM desktop_actions WHERE id=%s', (action['id'],)).fetchone()
    assert row == dict(state='pending', revision=1, result=None)
