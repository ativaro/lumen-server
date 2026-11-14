"""Real Compose session/job bindings; no model, worker or route activation."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege
from server.db import connection
from server.data_ownership import DataOwner
from server.jobs import TaskRequest, submit, public_task
from test_auth import account
from test_desktop_app_session import paired
from test_desktop_app_scopes import app_client


@pytest.fixture
def environment(isolated_database):
    owner, user, device, native = paired()
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = app_client(native, user, device, 'compose')
    actor = client.get('/api/me').json()['user']
    assert actor['capabilities'] == ['translate'] and actor['desktop_app'] == 'compose'
    return owner, user, device, native, client, actor


def queued(environment):
    from server import desktop_app_tasks as bound
    owner, user, device, native, client, actor = environment
    body = TaskRequest(prompt='Correct this input: Grüezi 世界', kind='text_transform', idempotency_key=str(uuid4()))
    with connection(user['id']) as db:
        task = submit(body, actor, transaction=db)
        assert bound.bind(db, task['id'], actor) is True
    return task, body


def binding(identity):
    with connection() as db:
        return db.execute('SELECT * FROM desktop_app_tasks WHERE task_id=%s', (identity,)).fetchone()


def test_one_real_queued_task_keeps_an_immutable_private_binding_on_replay(environment):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    original = binding(task['id'])
    assert str(original['user_id']) == str(user['id']) and str(original['device_id']) == device['id']
    assert original['app'] == 'compose' and original['origin'] == 'http://testserver'
    with connection(user['id']) as db:
        replay = submit(body, actor, transaction=db)
        assert replay['id'] == task['id'] and bound.access(db, replay['id'], actor) is True
        assert bound.bind(db, replay['id'], actor) is True
        assert bound.lock(db, task['id']) is True
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
    assert binding(task['id']) == original
    assert 'session_hash' not in public_task(task) and 'contract_hash' not in public_task(task)
    public = owner.get('/api/tasks/' + str(task['id']))
    assert public.status_code == 200 and 'session_hash' not in public.json() and 'contract_hash' not in public.json()
    for sql in ('SELECT * FROM desktop_app_tasks', 'UPDATE desktop_app_tasks SET app=app', 'DELETE FROM desktop_app_tasks'):
        with pytest.raises(InsufficientPrivilege):
            with connection(user['id']) as db:db.execute(sql)
    response = client.post('/api/translate', json={'mode': 'correct', 'text': 'Still closed', 'idempotency_key': str(uuid4())})
    assert response.status_code == 200, response.text
    created = binding(response.json()['id'])
    assert created is not None and created['task_id'] != original['task_id']
    assert created['user_id'] == original['user_id'] and created['device_id'] == original['device_id']
    assert created['app'] == 'compose' and created['origin'] == 'http://testserver'
    with connection(user['id']) as db:
        private = db.execute('SELECT data_owner FROM tasks WHERE id=%s AND actor_id=%s',
                             (response.json()['id'], user['id'])).fetchone()
        assert private is not None and private['data_owner'] == DataOwner(user['id'])
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 2
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 2
    assert binding(task['id']) == original


@pytest.mark.parametrize('mode', ['logout', 'delete_session', 'delete_login', 'expired', 'revoked', 'grant', 'revision', 'inactive', 'storage_acl', 'storage_owner'])
def test_lost_authority_never_erases_origin_or_becomes_unbound_legacy(environment, mode):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    original = binding(task['id'])
    foreign = account()[1] if mode == 'storage_acl' else None
    if mode == 'logout':
        client.post('/api/auth/logout').raise_for_status()
    else:
        with connection() as db:
            if mode == 'delete_session':db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
            elif mode == 'delete_login':db.execute('DELETE FROM desktop_app_logins WHERE device_id=%s', (device['id'],))
            elif mode == 'expired':db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (actor['csrf'],))
            elif mode == 'revoked':db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
            elif mode == 'grant':db.execute("UPDATE devices SET capabilities='{}',permissions_revision=permissions_revision+1 WHERE id=%s", (device['id'],))
            elif mode == 'revision':db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
            elif mode == 'inactive':db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
            elif mode == 'storage_acl':db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s', (DataOwner(foreign['id']), task['id']))
            else:
                project = uuid4()
                db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Changed task ownership')", (project,user['id']))
                db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s', (DataOwner(user['id'],project),task['id']))
    if mode in ('inactive', 'storage_acl'):
        with connection(user['id']) as db:
            assert not db.execute('SELECT id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
    for action in (lambda db: bound.lock(db, task['id']), lambda db: bound.access(db, task['id'], actor)):
        with pytest.raises(HTTPException) as error:
            with connection(user['id']) as db:
                action(db)
        assert error.value.status_code == 403
    assert binding(task['id']) == original


def test_new_cookie_foreign_account_and_native_principal_cannot_take_over(environment):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    other, foreign = account()
    original = binding(task['id'])
    replacement = app_client(native, user, device, 'compose').get('/api/me').json()['user']
    native_actor = {'id': user['id'], 'device_id': device['id'], 'device_kind': 'desktop'}
    for identity, proof in [(user['id'], replacement), (foreign['id'], actor), (user['id'], native_actor)]:
        with pytest.raises(HTTPException) as error:
            with connection(identity) as db:
                bound.access(db, task['id'], proof)
        assert error.value.status_code == 403
    with pytest.raises(HTTPException):
        with connection(user['id']) as db:bound.bind(db, task['id'], replacement)
    with pytest.raises(HTTPException):
        with connection() as db:
            bound.lock(db, task['id'])
    assert binding(task['id']) == original


def test_another_real_device_session_cannot_read_or_rebind_the_job(environment):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    from fastapi.testclient import TestClient
    from gateway_app import app
    other_device = owner.post('/api/devices', json={'name': 'Second synthetic desktop', 'capabilities': []}).json()
    path = '/api/devices/' + other_device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    second = TestClient(app, headers={'Authorization': 'Bearer ' + other_device['token']})
    other = app_client(second, user, other_device, 'compose').get('/api/me').json()['user']
    original = binding(task['id'])
    for action in (bound.access, bound.bind):
        with pytest.raises(HTTPException):
            with connection(user['id']) as db:action(db, task['id'], other)
    with connection(user['id']) as db:assert bound.lock(db, task['id']) is True
    assert binding(task['id']) == original


@pytest.mark.parametrize('change', [{'kind': 'assistant'}, {'kind': 'summary'}, {'target': 'desktop'}])
def test_failed_binding_rolls_back_the_real_task_and_queue(environment, change):
    owner, user, device, native, client, actor = environment
    from server import desktop_app_tasks as bound
    body = TaskRequest(**({'prompt': 'Reject this scope', 'kind': 'text_transform', 'idempotency_key': str(uuid4())} | change))
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            task = submit(body, actor, transaction=db)
            bound.bind(db, task['id'], actor)
    assert error.value.status_code == 403
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks WHERE actor_id=%s', (user['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM outbox').fetchone()
        assert not db.execute('SELECT 1 FROM desktop_app_tasks').fetchone()


@pytest.mark.parametrize('change', [
    "prompt='Different request'", "tools_enabled=true", "kind='assistant'", "target='desktop'",
    "attachments='[{\"kind\":\"note\"}]'", "context_ids='[\"00000000-0000-0000-0000-000000000000\"]'",
    "service_refs='[{\"id\":\"00000000-0000-0000-0000-000000000000\"}]'", "history_snapshot='[{\"prompt\":\"Private history\"}]'",
])
def test_bound_contract_cannot_gain_tools_context_or_a_different_request(environment, change):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    with connection() as db:db.execute('UPDATE tasks SET ' + change + ' WHERE id=%s', (task['id'],))
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:bound.lock(db, task['id'])
    assert error.value.status_code == 403 and binding(task['id']) is not None


def test_unbound_legacy_jobs_are_not_adopted_by_a_compose_session(environment):
    owner, user, device, native, client, actor = environment
    from server import desktop_app_tasks as bound
    native_actor = {'id': user['id'], 'device_id': device['id']}
    body = TaskRequest(prompt='Legacy text', kind='text_transform', idempotency_key=str(uuid4()))
    task = submit(body, native_actor)
    with connection(user['id']) as db:
        assert bound.lock(db, task['id']) is False
        assert bound.access(db, task['id'], native_actor) is False
        assert bound.access(db, task['id'], user) is False
    for action in (bound.access, bound.bind):
        with pytest.raises(HTTPException) as error:
            with connection(user['id']) as db:action(db, task['id'], actor)
        assert error.value.status_code == 403
    with pytest.raises(HTTPException):
        with connection(user['id']) as db:
            db.execute("UPDATE tasks SET title='Renamed legacy job' WHERE id=%s", (task['id'],))
            bound.bind(db, task['id'], actor)
    assert binding(task['id']) is None


@pytest.mark.parametrize('mutation', ['update', 'upsert'])
def test_mutable_created_cannot_forge_original_insert_provenance(environment, mutation):
    owner, user, device, native, client, actor = environment
    from server import desktop_app_tasks as bound
    task = submit(TaskRequest(prompt='Committed native job', kind='text_transform', idempotency_key=str(uuid4())),
                  {'id': user['id'], 'device_id': device['id']})
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            if mutation == 'update':
                db.execute('UPDATE tasks SET created=transaction_timestamp() WHERE id=%s', (task['id'],))
            else:
                columns = ('id', 'data_owner', 'actor_id', 'title', 'prompt', 'kind', 'target',
                           'tool_device_id', 'idempotency_key', 'request_hash', 'conversation_id', 'tools_enabled')
                db.execute('INSERT INTO tasks(' + ','.join(columns) + ') VALUES(' + ','.join(['%s'] * len(columns)) +
                           ') ON CONFLICT(id) DO UPDATE SET created=transaction_timestamp()', tuple(task[key] for key in columns))
            bound.bind(db, task['id'], actor)
    assert error.value.status_code == 403
    assert binding(task['id']) is None


def test_insert_receipt_is_private_and_cannot_be_forged_or_disabled(environment):
    owner, user, device, native, client, actor = environment
    from server import desktop_app_tasks as bound
    task = submit(TaskRequest(prompt='Native job', kind='text_transform', idempotency_key=str(uuid4())),
                  {'id': user['id'], 'device_id': device['id']})
    with connection() as db:
        original = db.execute('SELECT * FROM desktop_app_task_inserts WHERE task_id=%s', (task['id'],)).fetchone()
    assert original is not None
    for sql in (
        'INSERT INTO desktop_app_task_inserts VALUES(%s,pg_current_xact_id())',
        'UPDATE desktop_app_task_inserts SET created_xact=pg_current_xact_id() WHERE task_id=%s',
        'DELETE FROM desktop_app_task_inserts WHERE task_id=%s',
    ):
        with pytest.raises(InsufficientPrivilege):
            with connection(user['id']) as db:db.execute(sql, (task['id'],))
    with pytest.raises(InsufficientPrivilege):
        with connection(user['id']) as db:db.execute('ALTER TABLE tasks DISABLE TRIGGER desktop_app_task_insert_provenance')
    with pytest.raises(InsufficientPrivilege):
        with connection(user['id']) as db:db.execute('SELECT lumen_record_desktop_task_insert()')
    with connection(user['id']) as db:
        db.execute('UPDATE tasks SET created=transaction_timestamp() WHERE id=%s', (task['id'],))
        assert bound.lock(db, task['id']) is False
    with connection() as db:
        assert db.execute('SELECT * FROM desktop_app_task_inserts WHERE task_id=%s', (task['id'],)).fetchone() == original


def test_fresh_insert_in_a_savepoint_uses_the_same_actual_producer_transaction(environment):
    owner, user, device, native, client, actor = environment
    from server import desktop_app_tasks as bound
    with connection(user['id']) as db:
        db.execute('SAVEPOINT fresh_producer')
        task = submit(TaskRequest(prompt='Fresh nested input', kind='text_transform', idempotency_key=str(uuid4())), actor, transaction=db)
        db.execute('RELEASE SAVEPOINT fresh_producer')
        assert bound.bind(db, task['id'], actor) is True
    assert binding(task['id']) is not None


def test_origin_changes_and_wrong_apps_do_not_reuse_the_bound_job(environment, monkeypatch):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    for app in ('notes', 'projects', 'code'):
        with pytest.raises(HTTPException):
            with connection(user['id']) as db:bound.access(db, task['id'], {**actor, 'desktop_app': app})
    monkeypatch.setenv('LUMEN_ORIGIN', 'https://other.test.invalid')
    with pytest.raises(HTTPException):
        with connection(user['id']) as db:bound.lock(db, task['id'])


@pytest.mark.parametrize('mode', ['logout', 'grant'])
def test_acquired_job_fence_orders_publication_before_concurrent_revocation(environment, mode):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound
    reached, release = Event(), Event()
    writers = []

    def publish():
        with connection(user['id']) as db:
            assert bound.lock(db, task['id']) is True
            writers.append(db.info.backend_pid)
            db.execute("UPDATE tasks SET result='Synthetic output',state='completed' WHERE id=%s", (task['id'],))
            reached.set()
            assert release.wait(5)

    path = '/api/devices/' + device['id'] + '/data-access'
    revision = owner.get(path).json()['revision']
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(publish)
        try:
            assert reached.wait(5)
            revoke = pool.submit(client.post, '/api/auth/logout') if mode == 'logout' else pool.submit(owner.put, path, json={'areas': [], 'revision': revision})
            deadline = monotonic() + 3
            blocked = False
            while monotonic() < deadline:
                with connection() as db:
                    blocked = db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (writers[0],)).fetchone()
                if blocked:break
                release.wait(0.01)
            assert blocked and not revoke.done()
            with connection() as db:
                assert not db.execute('SELECT result FROM tasks WHERE id=%s', (task['id'],)).fetchone()['result']
        finally:release.set()
        pending.result(timeout=5)
        assert revoke.result(timeout=5).status_code == 200
    with pytest.raises(HTTPException):
        with connection(user['id']) as db:bound.lock(db, task['id'])


def test_expiry_is_rechecked_after_waiting_for_the_actual_task_lock(environment):
    owner, user, device, native, client, actor = environment
    task, body = queued(environment)
    from server import desktop_app_tasks as bound

    def attempted_publish():
        try:
            with connection(user['id']) as db:
                bound.lock(db, task['id'])
                db.execute("UPDATE tasks SET result='Must not publish' WHERE id=%s", (task['id'],))
        except HTTPException as error:
            return error.status_code
        return 200

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            holder.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (task['id'],))
            with connection() as db:
                db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '500 milliseconds' WHERE csrf=%s", (actor['csrf'],))
            pending = pool.submit(attempted_publish)
            deadline = monotonic() + 3
            blocked = False
            while monotonic() < deadline:
                with connection() as db:
                    blocked = db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (holder.info.backend_pid,)).fetchone()
                if blocked:break
                sleep(0.01)
            assert blocked and not pending.done()
            sleep(0.6)
        assert pending.result(timeout=5) == 403
    with connection() as db:
        assert not db.execute('SELECT result FROM tasks WHERE id=%s', (task['id'],)).fetchone()['result']
