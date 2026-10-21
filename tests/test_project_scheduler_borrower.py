"""Actual scheduler/writer lock order and atomic queue rollback on private PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid5

import psycopg
import pytest
from server import routines
from server.db import connection
from test_auth import account
from test_project_automation import setup, schedule
from test_projects import collection

pytestmark = pytest.mark.usefixtures('isolated_database')


def scheduled(client=None):
    if client is None:
        client, _ = account()
    project = collection(client)['id']
    _, item = setup(client, project)
    schedule(client, project, item)
    now = datetime.now(timezone.utc)
    with connection() as db:
        row = db.execute("UPDATE routines SET next_run=%s,project_error='Previous finding' "
                         "WHERE project_item_id=%s RETURNING *",
                         (now - timedelta(seconds=1), item['id'])).fetchone()
    return client, project, item, row, now


def payload():
    with connection() as db:
        rows = {name: db.execute('SELECT to_jsonb(r) value FROM ' + name +
                                ' r ORDER BY to_jsonb(r)::text').fetchall()
                for name in ('routines', 'tasks', 'outbox', 'project_runs', 'events')}
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def evidence(name, value):
    if directory := os.getenv('SCHEDULER_EVIDENCE'):
        with (Path(directory) / name).open('x') as file:
            file.write(json.dumps(value, indent=2, default=str) + '\n')


def observed(pids):
    with connection() as db:
        return db.execute('SELECT pid,pg_blocking_pids(pid) blockers,wait_event_type,wait_event '
                          'FROM pg_stat_activity WHERE pid=ANY(%s) ORDER BY pid', (list(pids.values()),)).fetchall()


def outcome(future):
    try:
        value = future.result(timeout=10)
        return {'status': value.status_code} if hasattr(value, 'status_code') else {'returned': value}
    except psycopg.Error as error:
        return {'sqlstate': error.sqlstate, 'type': type(error).__name__}


def observe_borrower(monkeypatch, project, routine, pids):
    result = {}
    real_connection = routines.connection

    def state(db):
        return db.execute("SELECT current_user AS role,current_setting('lumen.user_id',true) AS uid,"
                          "1 AS usable_cursor").fetchone()

    @contextmanager
    def watching():
        with real_connection() as db:
            pids['tick'] = db.info.backend_pid
            result['before'] = state(db)
            yield db
            result['after'] = state(db)
            result['transaction_status'] = db.info.transaction_status.name
            result['routine'] = db.execute('SELECT * FROM routines WHERE id=%s', (routine['id'],)).fetchone()
            with real_connection() as other:
                result['project_available_before_outer_commit'] = other.execute(
                    'SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok',
                    ('project:' + project,)).fetchone()['ok']
                result['election_available_before_outer_commit'] = other.execute(
                    'SELECT pg_try_advisory_xact_lock(86249003) AS ok').fetchone()['ok']
                try:
                    with other.transaction():
                        other.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE NOWAIT', (routine['id'],))
                except psycopg.errors.LockNotAvailable as error:
                    result['routine_lock'] = error.sqlstate
    monkeypatch.setattr(routines, 'connection', watching)
    return result


def test_actual_configure_collection_before_project_never_blocks_tick(monkeypatch):
    client, project, item, routine, now = scheduled()
    before = payload()
    ready, release = Event(), Event()
    pids = {}
    borrower = observe_borrower(monkeypatch, project, routine, pids)
    real_execute = psycopg.Connection.execute
    collection_query = ('SELECT *,lumen_collection_role(id) AS role FROM project_collections WHERE id=%s'
                        ' FOR UPDATE')

    def executing(db, statement, *args, **kwargs):
        cursor = real_execute(db, statement, *args, **kwargs)
        if statement == collection_query and not ready.is_set():
            pids['writer'] = db.info.backend_pid
            ready.set()
            assert release.wait(8), 'Actual Configure Collection-U gate was not released'
        return cursor
    monkeypatch.setattr(psycopg.Connection, 'execute', executing)

    def writer():
        return client.put(f'/api/projects/{project}/items/{item["id"]}/automation',
                          json={'revision': item['revision'], 'routine_revision': routine['revision'],
                                'enabled': True})

    initial, cycle, before_release_payload = [], [], None
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(writer)
        try:
            assert ready.wait(5), 'Real Configure did not acquire Collection-U'
            second = pool.submit(routines.tick, now)
            deadline = monotonic() + 2
            while not second.done() and monotonic() < deadline:
                initial = observed(pids)
                if any(r['pid'] == pids.get('tick') and pids['writer'] in r['blockers'] for r in initial):
                    break
                sleep(0.01)
            finished_before_release = second.done()
            if finished_before_release:
                before_release_payload = payload()
        finally:
            release.set()
        deadline = monotonic() + 1
        while not first.done() and not second.done() and monotonic() < deadline:
            cycle = observed(pids)
            if all(any(r['pid'] == pids[a] and pids[b] in r['blockers'] for r in cycle)
                   for a, b in [('tick', 'writer'), ('writer', 'tick')]):
                break
            sleep(0.01)
        tick_outcome, writer_outcome = outcome(second), outcome(first)
    evidence('configure-c-before-a.json', dict(pids=pids, initial=initial, cycle=cycle,
        completed_before_writer_release=finished_before_release, borrower=borrower,
        tick=tick_outcome, writer=writer_outcome, payload_before=before,
        payload_before_writer_release=before_release_payload))
    assert finished_before_release, 'Tick waited on the real Configure Collection-U'
    assert before_release_payload == before
    assert tick_outcome == {'returned': None}
    assert writer_outcome == {'status': 200}
    assert borrower['after']['role'] == borrower['before']['role']
    assert (borrower['after']['uid'] or '') == (borrower['before']['uid'] or '')
    assert borrower['after']['usable_cursor'] == 1 and borrower['transaction_status'] == 'INTRANS'
    assert borrower['routine'] == routine
    assert borrower['project_available_before_outer_commit'] is True
    assert borrower['election_available_before_outer_commit'] is False
    assert borrower['routine_lock'] == '55P03'


@pytest.mark.parametrize('fault', ['division', 'unrelated_nowait'])
def test_unhandled_sql_after_real_queue_rolls_back_entire_batch(monkeypatch, fault):
    client, project, item, first, now = scheduled()
    _, _, _, second, _ = scheduled(client)
    now += timedelta(seconds=2)
    with connection() as db:
        db.execute('UPDATE routines SET next_run=%s WHERE id=%s', (first['next_run'] - timedelta(seconds=1), first['id']))
        first = db.execute('SELECT * FROM routines WHERE id=%s', (first['id'],)).fetchone()
    other_project = collection(client)['id']
    before = payload()
    inserted = []
    real_execute = psycopg.Connection.execute
    failure = psycopg.errors.DivisionByZero if fault == 'division' else psycopg.errors.LockNotAvailable
    with connection() as blocker:
        blocker.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE', (other_project,))

        def executing(db, statement, *args, **kwargs):
            cursor = real_execute(db, statement, *args, **kwargs)
            if isinstance(statement, str) and statement.startswith('INSERT INTO project_runs('):
                inserted.append(real_execute(db, 'SELECT '
                    '(SELECT count(*) FROM tasks) tasks,(SELECT count(*) FROM outbox) outbox,'
                    '(SELECT count(*) FROM project_runs) runs').fetchone())
                if len(inserted) == 2:
                    if fault == 'division':
                        real_execute(db, 'SELECT 1/0')
                    else:
                        real_execute(db, 'SELECT id FROM project_collections WHERE id=%s FOR UPDATE NOWAIT',
                                     (other_project,))
            return cursor
        with monkeypatch.context() as patch:
            patch.setattr(psycopg.Connection, 'execute', executing)
            with pytest.raises(failure):
                routines.tick(now)
    assert inserted == [{'tasks': 1, 'outbox': 1, 'runs': 1}, {'tasks': 2, 'outbox': 2, 'runs': 2}]
    assert payload() == before
    routines.tick(now + timedelta(seconds=1))
    routines.tick(now + timedelta(seconds=2))
    with connection() as db:
        runs = db.execute('SELECT r.request_id,t.actor_id,t.idempotency_key,t.routine_id '
                          'FROM project_runs r JOIN tasks t ON t.id=r.task_id').fetchall()
        assert len(runs) == 2
        for original in (first, second):
            expected = uuid5(original['id'], original['next_run'].isoformat())
            row = next(r for r in runs if r['routine_id'] == original['id'])
            assert row['request_id'] == expected and row['actor_id'] == original['user_id']
            assert row['idempotency_key'] == 'project:' + str(expected)
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 2
    evidence('atomic-' + fault + '.json', dict(actual_pre_failure_inserts=inserted,
        rollback_payload_unchanged=True, runs=runs, expected_sqlstate=failure.sqlstate))


def test_successful_occurrence_replays_same_task_without_second_outbox():
    from server.project_automation import dispatch
    client, project, item, routine, now = scheduled()
    routines.tick(now)
    with connection() as db:
        task = db.execute('SELECT * FROM tasks WHERE routine_id=%s', (routine['id'],)).fetchone()
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task['id'],))
    before = payload()
    with connection() as db:
        db.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE', (routine['id'],))
        dispatch(db, routine, now)
        assert db.execute('SELECT 1 n').fetchone()['n'] == 1
    assert payload() == before
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
        row = db.execute('SELECT request_id FROM project_runs WHERE task_id=%s', (task['id'],)).fetchone()
        assert row['request_id'] == uuid5(routine['id'], routine['next_run'].isoformat())


def test_busy_project_does_not_drop_following_due_routine():
    client, project, _, first, now = scheduled()
    _, _, _, second, later = scheduled(client)
    now = later + timedelta(seconds=1)
    with connection() as db:
        first = db.execute('UPDATE routines SET next_run=%s WHERE id=%s RETURNING *',
                           (second['next_run'] - timedelta(seconds=1), first['id'])).fetchone()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE', (project,))
            pool.submit(routines.tick, now).result(timeout=3)
            with connection() as db:
                assert db.execute('SELECT * FROM routines WHERE id=%s', (first['id'],)).fetchone() == first
                rows = db.execute('SELECT routine_id FROM tasks').fetchall()
                assert rows == [{'routine_id': second['id']}]
                assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
    routines.tick(now + timedelta(seconds=1))
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM project_runs').fetchone()['n'] == 2
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 2


@pytest.mark.parametrize('role', ['reader', None])
def test_collection_prefix_does_not_grant_revoked_or_read_only_actor(role):
    owner, _ = account()
    editor, actor = account()
    project = collection(owner)['id']
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project, actor['id']))
    _, item = setup(owner, project)
    schedule(editor, project, item)
    now = datetime.now(timezone.utc)
    with connection() as db:
        original = db.execute('UPDATE routines SET next_run=%s WHERE project_item_id=%s RETURNING *',
                              (now - timedelta(seconds=1), item['id'])).fetchone()
        if role is None:
            db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',
                       (project, actor['id']))
        else:
            db.execute('UPDATE project_collection_members SET role=%s WHERE project_id=%s AND user_id=%s',
                       (role, project, actor['id']))
    routines.tick(now)
    with connection() as db:
        current = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        assert not current['enabled'] and current['revision'] == original['revision'] + 1
        assert current['project_error'] and current['user_id'] == actor['id']
        for table in ('tasks', 'outbox', 'project_runs'):
            assert db.execute('SELECT count(*) n FROM ' + table).fetchone()['n'] == 0
