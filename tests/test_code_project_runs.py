import json
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from server import code_project_runs as runs
from server import code_project_storage as snapshots
from test_auth import account


@pytest.fixture
def case(isolated_database, monkeypatch, tmp_path):
    from server import storage
    from server.engine import cipher
    a, user = account(); b, foreign = account()
    root = tmp_path / 'objects'; root.mkdir(); (root / '.lumen-storage').write_text('coding-fixture')
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps({'coding-fixture': {'path': str(root), 'marker': 'coding-fixture'}}))
    monkeypatch.setattr(storage, 'dedicated', lambda row: row)
    destination = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'Coding fixture','filesystem',%s,now(),0,0)", (destination, cipher().encrypt(json.dumps({'root': 'coding-fixture'}).encode()).decode()))
        db.execute("INSERT INTO storage_classes VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (destination,))
    entry = a.post('/api/code-library', json=dict(kind='code', title='Synthetic coding', definition={'prompt': 'Fix the synthetic test.'})).json()
    with connection(user['id']) as db:
        repo = runs.initialize(db, entry['id'], user, {'main.py': 'value=1\n'}, entry_revision=entry['revision'])
    return a, user, b, foreign, entry, repo


def start(case, key=None, prompt='Set value to 2.'):
    client, user, _, _, entry, repo = case
    if not user.get('device_id'):
        user = {**user, 'csrf': client.headers['X-Lumen-CSRF']}
    with connection(user['id']) as db:
        return runs.start(db, entry['id'], user, prompt=prompt, entry_revision=entry['revision'], repo_revision=repo['revision'], idempotency_key=key or uuid4().hex)


def running(run):
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s", (run['task_id'],))


def test_registry_creates_one_outbox_task_and_rejects_changed_retry(case):
    key = uuid4().hex; first = start(case, key); assert start(case, key)['id'] == first['id']
    with pytest.raises(HTTPException) as error: start(case, key, 'Different intent')
    assert error.value.status_code == 409
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s', (first['task_id'],)).fetchone()['n'] == 1
        assert db.execute('SELECT tools_enabled FROM tasks WHERE id=%s', (first['task_id'],)).fetchone()['tools_enabled'] is True
    with pytest.raises(HTTPException): start(case)


def test_scope_is_rls_private_and_fenced_by_generation_revision_and_cancel(case):
    a, user, _, other, entry, _ = case; run = start(case); running(run)
    with connection(other['id']) as db:
        assert db.execute('SELECT * FROM code_project_runs').fetchall() == []
        assert db.execute('SELECT * FROM code_project_repos').fetchall() == []
        with pytest.raises(HTTPException): runs.guard(db, run['task_id'], run['generation'])
    with connection(user['id']) as db:
        assert str(runs.guard(db, run['task_id'], run['generation'])['entry_id']) == entry['id']
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.guard(db, run['task_id'], run['generation'] + 1)
    assert a.post('/api/tasks/'+str(run['task_id'])+'/cancel').status_code == 200
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.guard(db, run['task_id'], run['generation'])
    assert start(case)['id'] != run['id']


def test_prepare_persists_real_candidate_without_changing_head_and_rejects_stale_completion(case):
    _, user, _, _, entry, _ = case; run = start(case); running(run)
    with connection(user['id']) as db:
        result = runs.prepare(db, run['task_id'], run['generation'], {'main.py': 'value=2\n', 'tests/test_value.py': 'assert 2 == 2\n'})
    assert snapshots.load(result['snapshot'])['main.py'] == 'value=2\n'
    with connection(user['id']) as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()['revision'] == 1
        with pytest.raises(HTTPException): runs.prepare(db, run['task_id'], run['generation'], {'main.py': 'stale'})
    with connection() as db:
        row = db.execute('SELECT header FROM storage_objects WHERE key=%s', (result['snapshot']['object_key'],)).fetchone()
        assert row['header'] is not None


def test_entry_change_or_revoked_owner_prevents_writes(case):
    _, user, _, _, entry, _ = case; run = start(case); running(run)
    with connection() as db: db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s', (entry['id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.prepare(db, run['task_id'], run['generation'], {'main.py': 'not published'})
    with connection() as db: db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
    with connection(user['id']) as db:
        assert db.execute('SELECT * FROM code_project_runs').fetchall() == []


@pytest.mark.parametrize('change', ["generation=generation+1", "lease_until=now()-interval '1 second'"])
def test_expired_or_replaced_worker_cannot_publish(case, change):
    _, user, _, _, _, _ = case; run = start(case); running(run)
    with connection() as db: db.execute('UPDATE tasks SET '+change+' WHERE id=%s', (run['task_id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.prepare(db, run['task_id'], run['generation'], {'main.py': 'not published'})


def test_rls_and_column_grants_reject_forged_binding(case):
    import psycopg
    _, user, _, other, entry, repo = case; run = start(case)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(other['id']) as db:
            db.execute('INSERT INTO code_project_repos(entry_id,owner_id,snapshot) VALUES(%s,%s,%s)', (entry['id'],other['id'],json.dumps(repo['snapshot'])))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('UPDATE code_project_runs SET generation=generation+1 WHERE id=%s', (run['id'],))


def test_generation_handoff_releases_old_slot_without_rebinding_and_replays_new_start(case):
    import psycopg
    _, user, _, _, entry, _ = case
    old = start(case); running(old)
    with connection(user['id']) as db:
        assert runs.guard(db, old['task_id'], old['generation'])['id'] == old['id']
    with connection() as db:
        db.execute('UPDATE tasks SET generation=generation+1 WHERE id=%s', (old['task_id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.guard(db, old['task_id'], old['generation'])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('''INSERT INTO code_project_runs(id,entry_id,owner_id,task_id,generation,entry_revision,repo_revision,idempotency_key,request_hash,base_snapshot)
                SELECT %s,entry_id,owner_id,task_id,generation,entry_revision,repo_revision,%s,request_hash,base_snapshot FROM code_project_runs WHERE id=%s''',
                (uuid4(),uuid4().hex,old['id']))
    key = uuid4().hex
    new = start(case, key)
    assert start(case, key)['id'] == new['id'] and new['task_id'] != old['task_id']
    with connection(user['id']) as db:
        previous = db.execute('SELECT * FROM code_project_runs WHERE id=%s', (old['id'],)).fetchone()
        assert previous['state'] == 'interrupted'
        for field in ('id','entry_id','owner_id','task_id','generation','entry_revision','repo_revision','base_snapshot'):
            assert previous[field] == old[field]
        assert db.execute('SELECT count(*) n FROM code_project_runs WHERE entry_id=%s', (entry['id'],)).fetchone()['n'] == 2
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox o JOIN tasks t ON t.id=o.task_id WHERE t.actor_id=%s', (user['id'],)).fetchone()['n'] == 2
        assert db.execute('SELECT count(*) n FROM tasks WHERE actor_id=%s', (user['id'],)).fetchone()['n'] == 2
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('UPDATE code_project_runs SET task_id=%s WHERE id=%s', (new['task_id'],old['id']))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute("UPDATE code_project_runs SET state='running' WHERE id=%s", (old['id'],))


@pytest.mark.parametrize('name', ['a'*300+'.py', 'ä'*130+'.py'], ids=['ascii-bytes','utf8-bytes'])
def test_invalid_component_is_rejected_before_repo_or_object_persistence(case, name):
    a,user,_,_,_,_=case
    item=a.post('/api/code-library',json=dict(kind='code',title='Invalid filename',definition={})).json()
    with connection() as db: before=db.execute('SELECT count(*) n FROM storage_objects').fetchone()['n']
    with pytest.raises(HTTPException) as error:
        with connection(user['id']) as db:
            runs.initialize(db,item['id'],user,{name:'synthetic'},entry_revision=item['revision'])
    assert error.value.status_code==422
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM storage_objects').fetchone()['n']==before
        assert db.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s',(item['id'],)).fetchone() is None


def _guard_after_task_lock_expiry(case, field):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time

    _, user, _, _, entry, _ = case
    run = start(case); running(run)
    with connection() as db:
        if field == 'lease':
            deadline = db.execute("UPDATE tasks SET lease_until=clock_timestamp()+interval '2 seconds' WHERE id=%s RETURNING lease_until AS deadline", (run['task_id'],)).fetchone()['deadline']
        else:
            deadline = db.execute("UPDATE code_project_runs SET created=clock_timestamp()-interval '9 minutes 58 seconds' WHERE id=%s RETURNING created+interval '10 minutes' AS deadline", (run['id'],)).fetchone()['deadline']
    with connection(user['id']) as db:
        assert runs.guard(db, run['task_id'], run['generation'])['id'] == run['id']

    ready = threading.Event()
    worker = {}

    def attempt():
        try:
            with connection(user['id']) as db:
                db.execute("SET LOCAL statement_timeout='8s'")
                worker.update(db.execute('SELECT pg_backend_pid() AS pid,transaction_timestamp() AS started').fetchone())
                ready.set()
                accepted = runs.guard(db, run['task_id'], run['generation'])
                return {'accepted': str(accepted['id'])}
        except HTTPException as error:
            return {'denied': error.status_code}

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            holder_pid = holder.execute('SELECT pg_backend_pid() AS pid').fetchone()['pid']
            holder.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (run['task_id'],)).fetchone()
            future = pool.submit(attempt)
            try:
                assert ready.wait(3), 'Guard worker did not begin its transaction'
                assert worker['started'] < deadline
                with connection() as observer:
                    observer.autocommit = True
                    until = time.monotonic() + 3
                    while True:
                        wait = observer.execute('SELECT clock_timestamp() AS current,wait_event_type,pg_blocking_pids(pid) AS blockers FROM pg_stat_activity WHERE pid=%s', (worker['pid'],)).fetchone()
                        if wait and wait['wait_event_type'] == 'Lock' and holder_pid in wait['blockers']:
                            break
                        assert not future.done(), 'Guard did not wait on the held task row'
                        assert time.monotonic() < until, 'Real PostgreSQL rowlock wait was not observed'
                        time.sleep(.01)
                    assert wait['current'] < deadline, 'Authority expired before the rowlock wait was observed'
                    while True:
                        current = observer.execute('SELECT clock_timestamp() AS current').fetchone()['current']
                        assert not future.done(), 'Held task row stopped blocking before expiry'
                        if current >= deadline:
                            break
                        time.sleep(.01)
                    blocked = observer.execute('SELECT wait_event_type,pg_blocking_pids(pid) AS blockers FROM pg_stat_activity WHERE pid=%s', (worker['pid'],)).fetchone()
                    assert blocked['wait_event_type'] == 'Lock' and holder_pid in blocked['blockers']
            finally:
                holder.rollback()
        outcome = future.result(timeout=5)

    print({'authority': field, 'transaction_started': worker['started'].isoformat(),
           'deadline': deadline.isoformat(), 'observed_wait': wait['current'].isoformat(),
           'expired_while_blocked': current.isoformat(), 'outcome': outcome})
    with connection() as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()['revision'] == 1
        assert db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (run['id'],)).fetchone()['result_snapshot'] is None
    assert outcome == {'denied': 409}, 'Expired authority passed guard after a real task-row lock wait'


def test_guard_rechecks_lease_after_real_task_row_wait(case):
    _guard_after_task_lock_expiry(case, 'lease')


def test_guard_rechecks_run_deadline_after_real_task_row_wait(case):
    _guard_after_task_lock_expiry(case, 'run_deadline')


def native_device(client, areas):
    result = client.post('/api/devices', json={'name': 'Synthetic original coding device', 'capabilities': ['tasks', 'artifacts']})
    assert result.status_code == 200, result.text
    device = result.json()
    grant_native(client, device['id'], areas)
    return device


def grant_native(client, identity, areas):
    path = '/api/devices/' + str(identity) + '/data-access'
    result = client.put(path, json={'areas': areas, 'revision': client.get(path).json()['revision']})
    assert result.status_code == 200, result.text


@pytest.fixture
def native_run(case):
    from server.devices import token_user

    owner, user, other, foreign, entry, repo = case
    device = native_device(owner, ['code', 'tasks', 'artifacts'])
    original = token_user(device['token'])
    assert 'device_kind' not in original and 'csrf' not in original
    local = owner, original, other, foreign, entry, repo
    run = start(local); running(run)
    with connection() as db:
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()
    assert str(task['tool_device_id']) == device['id'] and task['actor_id'] == user['id']
    return local, device, run


def wait_origin_lock(blocker, future):
    import time

    until = time.monotonic() + 4
    while time.monotonic() < until:
        with connection() as observer:
            wait = observer.execute('SELECT pid,wait_event_type,pg_blocking_pids(pid) AS blockers FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker,)).fetchone()
        if wait and wait['wait_event_type'] == 'Lock':
            return wait
        if future.done():
            break
        time.sleep(.01)
    raise AssertionError('No actual originating-authority PostgreSQL wait observed')


def test_lock_observer_retries_incomplete_samples_without_accepting_them(monkeypatch):
    from concurrent.futures import Future
    from contextlib import contextmanager
    from types import SimpleNamespace

    partial = dict(pid=7, wait_event_type=None, blockers=[42])
    complete = dict(pid=7, wait_event_type='Lock', blockers=[42])
    rows = iter([partial, complete])
    def execute(query, params):
        assert params == (42,)
        row = next(rows)
        return SimpleNamespace(fetchone=lambda: row)
    @contextmanager
    def observer():
        yield SimpleNamespace(execute=execute)
    monkeypatch.setitem(globals(), 'connection', observer)
    assert wait_origin_lock(42, Future()) == complete
    rows = iter([partial])
    finished = Future(); finished.set_result(None)
    with pytest.raises(AssertionError, match='No actual originating-authority'):
        wait_origin_lock(42, finished)


def test_native_original_without_copied_kind_guards_with_code_and_tasks(native_run):
    local, device, run = native_run
    grant_native(local[0], device['id'], ['code', 'tasks'])
    # Any change advances the original permission revision, even when Code remains.
    with pytest.raises(HTTPException) as denied:
        with connection(local[1]['id']) as db:
            runs.guard(db, run['task_id'], run['generation'])
    assert denied.value.status_code == 403


@pytest.mark.parametrize('loss', ['code', 'tasks', 'revoked', 'foreign'])
def test_native_original_missing_grant_revoked_or_foreign_never_becomes_browser(native_run, loss):
    local, device, run = native_run
    if loss in ('code', 'tasks'):
        grant_native(local[0], device['id'], [area for area in ['code', 'tasks', 'artifacts'] if area != loss])
    else:
        with connection() as db:
            if loss == 'revoked':
                db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
            else:
                foreign_device = native_device(local[2], ['code', 'tasks', 'artifacts'])
                db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s', (foreign_device['id'], run['task_id']))
    with pytest.raises(HTTPException) as denied:
        with connection(local[1]['id']) as db:
            runs.guard(db, run['task_id'], run['generation'])
    assert denied.value.status_code == 403


def test_native_missing_device_is_rejected_by_real_sql_and_task_fk(native_run):
    from psycopg.errors import ForeignKeyViolation

    local, device, run = native_run
    missing = uuid4()
    with pytest.raises(ForeignKeyViolation):
        with connection() as db:
            db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s', (missing, run['task_id']))
    # The FK prevents persisting this orphan; still check the guard's real SQL predicate.
    with connection(local[1]['id']) as db:
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (run['task_id'],)).fetchone()
    with pytest.raises(HTTPException) as denied:
        with connection(local[1]['id']) as db:
            runs.execution_origin(db, dict(task, tool_device_id=missing))
    assert denied.value.status_code == 403


@pytest.mark.parametrize('resource', ['device', 'user'])
def test_native_original_authority_locks_survive_until_actor_commit(native_run, resource):
    from concurrent.futures import ThreadPoolExecutor

    local, device, run = native_run

    def revoke():
        with connection() as db:
            if resource == 'device':
                db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
            else:
                db.execute('UPDATE users SET active=false WHERE id=%s', (local[1]['id'],))

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(local[1]['id']) as db:
            assert runs.guard(db, run['task_id'], run['generation'])['id'] == run['id']
            change = pool.submit(revoke)
            wait_origin_lock(db.info.backend_pid, change)
            assert not change.done()
        change.result(timeout=5)
    with pytest.raises(HTTPException) as denied:
        with connection(local[1]['id']) as db:
            runs.guard(db, run['task_id'], run['generation'])
    assert denied.value.status_code in (403, 404)


@pytest.mark.parametrize('change', ['device', 'browser', 'generation'])
def test_native_origin_tuple_is_rechecked_after_actual_task_wait(native_run, change):
    from concurrent.futures import ThreadPoolExecutor

    local, device, run = native_run
    replacement = native_device(local[0], ['code', 'tasks', 'artifacts'])

    def attempt():
        try:
            with connection(local[1]['id']) as db:
                db.execute("SET LOCAL statement_timeout='6s'")
                runs.guard(db, run['task_id'], run['generation'])
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (run['task_id'],))
            future = pool.submit(attempt)
            wait_origin_lock(blocker.info.backend_pid, future)
            if change == 'generation':
                blocker.execute('UPDATE tasks SET generation=generation+1 WHERE id=%s', (run['task_id'],))
            else:
                blocker.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s',
                                (replacement['id'] if change == 'device' else None, run['task_id']))
        result = future.result(timeout=8)
    assert result == 403  # A replaced original authority is forbidden, not a resumable revision conflict.


def test_native_origin_denies_before_waiting_on_entry(native_run):
    from concurrent.futures import ThreadPoolExecutor

    local, device, run = native_run
    grant_native(local[0], device['id'], ['tasks'])

    def attempt():
        try:
            with connection(local[1]['id']) as db:
                runs.guard(db, run['task_id'], run['generation'])
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE', (local[4]['id'],))
            future = pool.submit(attempt)
            try:
                result = future.result(timeout=2)
            finally:
                blocker.rollback()
    assert result == 403
