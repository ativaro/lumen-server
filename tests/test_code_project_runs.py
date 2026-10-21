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
    _, user, _, _, entry, repo = case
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
        assert db.execute('SELECT tools_enabled FROM tasks WHERE id=%s', (first['task_id'],)).fetchone()['tools_enabled'] is False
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


def test_complete_persists_real_files_and_rejects_stale_completion(case):
    _, user, _, _, entry, _ = case; run = start(case); running(run)
    with connection(user['id']) as db:
        result = runs.complete(db, run['task_id'], run['generation'], {'main.py': 'value=2\n', 'tests/test_value.py': 'assert 2 == 2\n'})
    assert snapshots.load(result['snapshot'])['main.py'] == 'value=2\n'
    with connection(user['id']) as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()['revision'] == 2
        with pytest.raises(HTTPException): runs.complete(db, run['task_id'], run['generation'], {'main.py': 'stale'})
    with connection() as db:
        row = db.execute('SELECT header FROM storage_objects WHERE key=%s', (result['snapshot']['object_key'],)).fetchone()
        assert row['header'] is not None


def test_entry_change_or_revoked_owner_prevents_writes(case):
    _, user, _, _, entry, _ = case; run = start(case); running(run)
    with connection() as db: db.execute('UPDATE code_library SET revision=revision+1 WHERE id=%s', (entry['id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.complete(db, run['task_id'], run['generation'], {'main.py': 'not published'})
    with connection() as db: db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
    with connection(user['id']) as db:
        assert db.execute('SELECT * FROM code_project_runs').fetchall() == []


@pytest.mark.parametrize('change', ["generation=generation+1", "lease_until=now()-interval '1 second'"])
def test_expired_or_replaced_worker_cannot_publish(case, change):
    _, user, _, _, _, _ = case; run = start(case); running(run)
    with connection() as db: db.execute('UPDATE tasks SET '+change+' WHERE id=%s', (run['task_id'],))
    with connection(user['id']) as db:
        with pytest.raises(HTTPException): runs.complete(db, run['task_id'], run['generation'], {'main.py': 'not published'})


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
