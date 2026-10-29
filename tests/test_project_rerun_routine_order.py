from server.data_ownership import DataOwner
"""Real routine/actor waits; no fake task bindings, reader identities or locks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from psycopg.errors import LockNotAvailable
from server import project_automation, projects, task_control
from server.db import connection
from server.routines import tick
from server.worker import execute
from test_auth import account
from test_project_automation import schedule
from test_project_watch import setup_watch, output as watch_output
from test_projects import collection, create, save
from test_task_context import task_publication_snapshot


@pytest.fixture(autouse=True)
def isolated(isolated_database, monkeypatch, tmp_path, record_property):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    monkeypatch.setattr('server.worker.respond', lambda *args: '{"action":"answer","text":"Completed"}')
    with connection() as db:
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version='128_task_result_reader_nowait.sql'").fetchone()
        definition = db.execute("SELECT pg_get_functiondef('lumen_lock_task_result_reader(text,text,uuid,text,text)'::regprocedure) AS body").fetchone()['body']
        assert 'FOR SHARE NOWAIT' in definition
    record_property('shared_reader_128', True)


def item(owner, title, minutes=60):
    project = collection(owner, title)['id']
    parent = create(owner, project, project, title+' initiative')
    entry = create(owner, project, parent['id'], title+' analysis', 'analysis')
    response = save(owner, project, entry, goal='Inspect explicit material', interval_minutes=minutes)
    response.raise_for_status()
    return project, response.json()



def configured(owner, project, entry, enabled=True, version=0):
    state = schedule(owner, project, entry, enabled, version)
    with connection() as db:
        row = db.execute('SELECT id FROM routines WHERE project_item_id=%s', (entry['id'],)).fetchone()
    assert row
    return {**state, 'id': str(row['id'])}


def start(owner, project, entry):
    response = owner.post(f"/api/projects/{project}/items/{entry['id']}/runs", json=dict(revision=entry['revision'], request_id=str(uuid4())))
    response.raise_for_status()
    execute(response.json()['id'])
    old = owner.get('/api/tasks/'+response.json()['id']).json()
    assert old['state'] == 'completed', old
    return old


def restart(owner, old, key=None):
    return owner.post('/api/tasks/'+old['id']+'/rerun', json=dict(revision=old['revision'], request_id=key or str(uuid4())))


def until_blocked(waiter, holder):
    deadline = monotonic()+6
    while monotonic() < deadline:
        with connection() as db:
            if db.execute('SELECT %s=ANY(pg_blocking_pids(%s)) AS yes', (holder, waiter)).fetchone()['yes']:
                return
        sleep(.02)
    pytest.fail('Expected genuine PG backend wait was not observed')


def try_quota(db, user):
    return db.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok', ('task-user:'+str(user['id']),)).fetchone()['ok']


def test_project_waits_for_batch_routine_before_actor_quota(monkeypatch, record_property):
    owner, user = account()
    x, ix = item(owner, 'X', 120)
    y, iy = item(owner, 'Y', 60)
    old = start(owner, x, ix)
    assert old['routine_id'] is None  # The item routine is lawfully created later.
    ry = configured(owner, y, iy)
    rx = configured(owner, x, ix)
    batch_ready, release_tick, rerun_ready = Event(), Event(), Event()
    pids = {}
    dispatch = project_automation.dispatch
    check = task_control._check_rerun

    def held_dispatch(db, routine, now):
        if str(routine['id']) == ry['id']:
            pids['tick'] = db.info.backend_pid
            with connection() as probe:
                for routine_id in (rx['id'], ry['id']):
                    with pytest.raises(LockNotAvailable):
                        with probe.transaction():
                            probe.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE NOWAIT', (routine_id,))
            batch_ready.set()
            assert release_tick.wait(12), 'Tick barrier timed out'
        return dispatch(db, routine, now)

    def checked(db, *args):
        value = check(db, *args)
        pids['rerun'] = db.info.backend_pid
        assert db.execute('SELECT current_user AS role').fetchone()['role'] == 'lumen_app'
        rerun_ready.set()
        return value

    monkeypatch.setattr(project_automation, 'dispatch', held_dispatch)
    monkeypatch.setattr(task_control, '_check_rerun', checked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        clock = pool.submit(tick, datetime.now(timezone.utc)+timedelta(minutes=121))
        assert batch_ready.wait(6)
        result = pool.submit(restart, owner, old)
        try:
            assert rerun_ready.wait(6)
            until_blocked(pids['rerun'], pids['tick'])
            with connection() as probe:
                quota_free = try_quota(probe, user)
                record_property('quota_free_during_routine_wait', quota_free)
            # Release a genuine wrong-order baseline without allowing an unbounded deadlock.
            if not quota_free:
                with connection() as cancel:
                    assert cancel.execute('SELECT pg_cancel_backend(%s) AS ok', (pids['rerun'],)).fetchone()['ok']
                result.result(6)
        finally:
            release_tick.set()
        clock.result(8)
        response = result.result(8)
    record_property('tick_backend', pids['tick'])
    record_property('rerun_backend', pids['rerun'])
    assert quota_free, 'Project rerun holds actor quota while waiting for the batched item routine'
    response.raise_for_status()
    fresh = response.json()
    assert fresh['routine_id'] == rx['id'] and fresh['routine_revision'] == rx['revision']
    assert fresh['manual_run'] and fresh['rerun_of'] == old['id']
    with connection() as db:
        for identity in (fresh['id'],):
            assert db.execute('SELECT count(*) AS n FROM outbox WHERE task_id=%s', (identity,)).fetchone()['n'] == 1
        assert db.execute('SELECT count(*) AS n FROM project_runs WHERE project_id=%s', (y,)).fetchone()['n'] == 1
    assert owner.get('/api/tasks/'+old['id']).json()['result'] == old['result']


def watch_task(monkeypatch):
    owner, user, project, root, note, routine = setup_watch()
    monkeypatch.setattr('server.worker.respond', lambda *args: watch_output(note))
    tick(datetime.now(timezone.utc)+timedelta(seconds=1))
    with connection() as db:
        task = db.execute('SELECT id FROM tasks WHERE routine_id=%s', (routine['id'],)).fetchone()
    assert task
    execute(task['id'])
    old = owner.get('/api/tasks/'+str(task['id'])).json()
    assert old['state'] == 'completed' and old['project_item_id'] is None
    return owner, user, routine, old


def test_watch_busy_rolls_back_outer_transaction_then_preserves_original409(monkeypatch, record_property):
    owner, user, routine, old = watch_task(monkeypatch)
    before = task_publication_snapshot(user)
    check = task_control._check_rerun
    actor = {}
    def checked(db, *args):
        value = check(db, *args)
        actor['pid'] = db.info.backend_pid
        return value
    monkeypatch.setattr(task_control, '_check_rerun', checked)
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            holder.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE', (routine['id'],))
            result = pool.submit(restart, owner, old, key)
            deadline = monotonic()+6
            while not result.done() and monotonic() < deadline:
                if actor:
                    with connection() as probe:
                        blocked = probe.execute('SELECT %s=ANY(pg_blocking_pids(%s)) AS yes', (holder.info.backend_pid, actor['pid'])).fetchone()['yes']
                    if blocked:  # Calibrate the genuine old blocking branch, then clean it up.
                        with connection() as cancel:
                            cancel.execute('SELECT pg_cancel_backend(%s)', (actor['pid'],))
                        break
                sleep(.02)
            response = result.result(6)
            assert response.status_code == 503, response.text
            assert response.headers.get('Retry-After') == '1'
            assert response.json()['detail'] == 'Die Automation wird gerade bearbeitet. Bitte gleich erneut versuchen.'
            record_property('routine_holder_backend', holder.info.backend_pid)
            record_property('rerun_backend', actor['pid'])
            with connection() as probe:
                assert try_quota(probe, user)
                for name, value in [('task-space', DataOwner(user['id'])), ('desktop-task', old['id'])]:
                    assert probe.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok', (name+':'+str(value),)).fetchone()['ok']
                probe.execute('SELECT id FROM users WHERE id=%s FOR UPDATE NOWAIT', (user['id'],))
                probe.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE NOWAIT', (old['id'],))
    assert task_publication_snapshot(user) == before
    real_validate = task_control.validate
    held = []
    def retained_share(db, refs, **kwargs):
        with connection() as probe:
            with pytest.raises(LockNotAvailable):
                with probe.transaction():
                    probe.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE NOWAIT', (routine['id'],))
        held.append(1)
        return real_validate(db, refs, **kwargs)
    monkeypatch.setattr(task_control, 'validate', retained_share)
    retry = restart(owner, old, key)
    assert retry.status_code == 409
    assert retry.json()['detail'] == 'Bitte Mitdenken im Projekt erneut aktivieren. Dabei werden die aktuellen Quellen geprüft.'
    assert held == [1]  # Successful normal savepoint retains its real SHARE lock.
    assert task_publication_snapshot(user) == before


def test_project_replay_precedes_routine_wait_and_deleted_copy(monkeypatch):
    owner, user = account()
    project, entry = item(owner, 'Replay')
    note = owner.post('/api/documents', json=dict(title='Copy', body='Confirmed old text', ai_allowed=True)).json()
    entry = save(owner, project, entry, attachments=[dict(id=note['id'], kind='note', revision=1, mode='copy')]).json()
    old = start(owner, project, entry)
    routine = configured(owner, project, entry)
    key = str(uuid4())
    first = restart(owner, old, key)
    first.raise_for_status()
    owner.delete('/api/documents/'+note['id'], params={'revision': 1}).raise_for_status()
    before = task_publication_snapshot(user)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            holder.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE', (routine['id'],))
            response = pool.submit(restart, owner, old, key).result(5)
    response.raise_for_status()
    assert response.json()['id'] == first.json()['id']
    assert response.json()['attachments'] == first.json()['attachments']
    assert response.json()['attachments'][0]['text'] == 'Confirmed old text'
    assert task_publication_snapshot(user) == before


def test_missing_item_routine_stays_missing_until_publication(monkeypatch, record_property):
    owner, user = account()
    project, entry = item(owner, 'No routine')
    old = start(owner, project, entry)
    ready, release = Event(), Event()
    pids = {}
    prepare = projects._prepare_run
    real_connection = project_automation.connection
    def held_prepare(db, *args):
        value = prepare(db, *args)
        pids['rerun'] = db.info.backend_pid
        ready.set()
        assert release.wait(10)
        return value
    @contextmanager
    def configured_connection(*args, **kwargs):
        with real_connection(*args, **kwargs) as db:
            pids['configure'] = db.info.backend_pid
            yield db
    monkeypatch.setattr(projects, '_prepare_run', held_prepare)
    monkeypatch.setattr(project_automation, 'connection', configured_connection)
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = pool.submit(restart, owner, old)
        assert ready.wait(6)
        configured = pool.submit(owner.put, f"/api/projects/{project}/items/{entry['id']}/automation",
                                 json=dict(revision=entry['revision'], routine_revision=0, enabled=True))
        try:
            deadline = monotonic()+6
            while 'configure' not in pids and monotonic()<deadline: sleep(.02)
            assert 'configure' in pids
            until_blocked(pids['configure'], pids['rerun'])
            with connection() as db:
                assert db.execute('SELECT id FROM routines WHERE project_item_id=%s', (entry['id'],)).fetchone() is None
        finally:
            release.set()
        response = result.result(6)
        deferred = configured.result(6)
    response.raise_for_status()
    assert response.json()['routine_id'] is None and not response.json()['manual_run']
    assert deferred.status_code == 409  # The newly published run is now active.
    record_property('configure_backend', pids['configure'])
    record_property('rerun_backend', pids['rerun'])


def test_disabled_item_routine_metadata_is_reused_without_enabling():
    owner, user = account()
    project, entry = item(owner, 'Disabled')
    old = start(owner, project, entry)
    routine = configured(owner, project, entry)
    disabled = configured(owner, project, entry, False, routine['revision'])
    response = restart(owner, old)
    response.raise_for_status()
    row = response.json()
    assert row['routine_id'] == routine['id'] and row['routine_revision'] == disabled['revision']
    assert row['manual_run'] and not row['routine_enabled']
    assert owner.get('/api/tasks/'+old['id']).json()['result'] == old['result']


def test_plain_and_real_standard_routine_reruns_remain_supported():
    owner, user = account()
    plain = owner.post('/api/tasks', json=dict(prompt='Plain', idempotency_key=str(uuid4()))).json()
    plain = owner.post('/api/tasks/'+plain['id']+'/cancel').json()
    restart(owner, plain).raise_for_status()
    routine = owner.post('/api/routines', json=dict(name='Ordinary routine', kind='summary', trigger='interval', interval_minutes=60, quiet_start=0, quiet_end=0)).json()
    owner.patch('/api/routines/'+routine['id'], json=dict(revision=routine['revision'], enabled=True)).raise_for_status()
    tick(datetime.now(timezone.utc)+timedelta(minutes=61))
    with connection() as db:
        row = db.execute('SELECT id FROM tasks WHERE routine_id=%s', (routine['id'],)).fetchone()
    execute(row['id'])
    old = owner.get('/api/tasks/'+str(row['id'])).json()
    assert old['state'] == 'completed'
    response = restart(owner, old)
    response.raise_for_status()
    assert response.json()['routine_id'] == routine['id'] and response.json()['manual_run']
