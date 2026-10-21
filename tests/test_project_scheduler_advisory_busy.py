"""Real Configure C/A -> Routine-U versus the scheduler's second next_run update."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import inspect
import json
import os
from pathlib import Path
import resource
from threading import Event
from time import monotonic, sleep

import psycopg
from psycopg.rows import dict_row
import pytest
from server import routines
from server.db import connection
from test_auth import account
from test_project_automation import setup, schedule
from test_projects import collection


def test_real_configure_does_not_deadlock_project_advisory_postponement(isolated_database, monkeypatch):
    assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
    owner, owner_user = account()
    editor, editor_user = account()
    project = collection(owner, 'Synthetic scheduler FK boundary')['id']
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project, editor_user['id']))
    _, item = setup(owner, project)
    schedule(editor, project, item)
    now = datetime.now(timezone.utc)
    with connection() as db:
        original = db.execute("UPDATE routines SET next_run=%s,project_error='Earlier finding' "
                              "WHERE project_item_id=%s RETURNING *",
                              (now - timedelta(seconds=1), item['id'])).fetchone()
    trace, samples, pids, connections = [], [], {}, {}
    batch_ready, release_tick, configure_requested, configure_acquired = [Event() for _ in range(4)]
    release_configure = Event()
    real_execute = psycopg.Connection.execute
    real_next = routines.next_time
    update = 'UPDATE routines SET next_run=%s WHERE id=%s'
    configure_query = 'SELECT * FROM routines WHERE project_item_id=%s FOR UPDATE'

    def local_state(db):
        state = real_execute(db, "SELECT current_user AS role,current_setting('lumen.user_id',true) AS actor,"
                             "pg_current_xact_id_if_assigned()::text AS xid").fetchone()
        state['pid'] = db.info.backend_pid
        state['routine'] = real_execute(db, 'SELECT to_jsonb(r) AS value,ctid::text,xmin::text,xmax::text '
                                       'FROM routines r WHERE id=%s', (original['id'],)).fetchone()
        return state

    def callers():
        frame = inspect.currentframe().f_back
        result = []
        while frame:
            name = frame.f_code.co_filename
            if '/server/' in name:
                result.append(dict(file=name, line=frame.f_lineno, function=frame.f_code.co_name))
            frame = frame.f_back
        return result

    def executing(db, statement, *args, **kwargs):
        params = args[0] if args else kwargs.get('params')
        is_update = statement == update
        is_configure = statement == configure_query
        if isinstance(statement, str) and statement.startswith('SELECT r.* FROM routines r JOIN users'):
            pids['tick'] = db.info.backend_pid
            connections['tick'] = db
        if is_update or is_configure:
            trace.append(dict(at=monotonic(), kind='before', query=statement, params=params,
                              callers=callers(), state=local_state(db)))
        if is_configure:
            pids['configure'] = db.info.backend_pid
            configure_requested.set()
        try:
            cursor = real_execute(db, statement, *args, **kwargs)
        except psycopg.Error as error:
            if is_update or is_configure:
                trace.append(dict(at=monotonic(), kind='error', query=statement,
                                  sqlstate=error.sqlstate, pid=db.info.backend_pid))
            raise
        if is_update or is_configure:
            trace.append(dict(at=monotonic(), kind='after', query=statement, params=params,
                              state=local_state(db)))
        if is_configure:
            # This is after the real row lock succeeds, before Configure changes actor/revision/time.
            configure_acquired.set()
            assert release_configure.wait(6), 'Configure post-lock gate was not released'
        return cursor

    def next_time(row, moment):
        result = real_next(row, moment)
        if row['id'] == original['id']:
            trace.append(dict(at=monotonic(), kind='batch_locked', routine=row,
                              state=local_state(connections['tick'])))
            batch_ready.set()
            assert release_tick.wait(6), 'Real tick batch gate was not released'
        return result

    def observed(db):
        identities = list(pids.values())
        return dict(
            at=monotonic(),
            activity=db.execute('SELECT pid,backend_xid::text,query,wait_event_type,wait_event,'
                                'pg_blocking_pids(pid) AS blockers FROM pg_stat_activity '
                                'WHERE pid=ANY(%s) ORDER BY pid', (identities,)).fetchall(),
            locks=db.execute("SELECT pid,locktype,relation::regclass::text AS relation,page,tuple,"
                             "transactionid::text,mode,granted FROM pg_locks WHERE pid=ANY(%s) AND "
                             "(locktype IN ('tuple','transactionid','advisory') OR relation IN "
                             "('project_collections'::regclass,'routines'::regclass,'project_items'::regclass)) "
                             "ORDER BY pid,locktype,relation,page,tuple", (identities,)).fetchall(),
            collection=db.execute('SELECT id,ctid::text,xmin::text,xmax::text FROM project_collections '
                                  'WHERE id=%s', (project,)).fetchone(),
        )

    def outcome(future):
        try:
            value = future.result(timeout=8)
            return {'status': value.status_code} if hasattr(value, 'status_code') else {'returned': value}
        except psycopg.Error as error:
            return dict(sqlstate=error.sqlstate, type=type(error).__name__)

    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    monkeypatch.setattr(routines, 'next_time', next_time)
    body = dict(revision=item['revision'], routine_revision=original['revision'], enabled=True)
    endpoint = f'/api/projects/{project}/items/{item["id"]}/automation'
    cycle = None
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'], autocommit=True, row_factory=dict_row) as observer:
        constraints = observer.execute("SELECT conname,conrelid::regclass::text AS source,"
            "confrelid::regclass::text AS target,pg_get_constraintdef(oid) AS definition "
            "FROM pg_constraint WHERE contype='f' AND conrelid='routines'::regclass ORDER BY conname").fetchall()
        version = observer.execute('SELECT version() AS version').fetchone()
        with ThreadPoolExecutor(max_workers=2) as pool:
            clock = pool.submit(routines.tick, now)
            try:
                assert batch_ready.wait(5), 'Tick did not acquire its actual due routine'
                configure = pool.submit(owner.put, endpoint, json=body)
                assert configure_requested.wait(5), 'Real Configure did not reach Routine-U'
                deadline = monotonic() + 3
                while monotonic() < deadline:
                    sample = observed(observer)
                    samples.append(sample)
                    if any(r['pid'] == pids['configure'] and pids['tick'] in r['blockers']
                           for r in sample['activity']):
                        break
                    sleep(0.01)
                else:
                    pytest.fail('Configure was not actually waiting for Tick Routine-U')
                release_tick.set()
                deadline = monotonic() + 3
                while not clock.done() and monotonic() < deadline:
                    sample = observed(observer)
                    samples.append(sample)
                    if all(any(r['pid'] == pids[a] and pids[b] in r['blockers']
                               for r in sample['activity'])
                           for a, b in [('tick', 'configure'), ('configure', 'tick')]):
                        cycle = sample
                    sleep(0.01)
                tick_outcome = outcome(clock)
                deadline = monotonic() + 2
                while not configure_acquired.is_set() and not configure.done() and monotonic() < deadline:
                    sleep(0.01)
            finally:
                release_tick.set()
                release_configure.set()
            configure_outcome = outcome(configure)
    updates_before = [r for r in trace if r['kind'] == 'before' and r['query'] == update]
    updates_after = [r for r in trace if r['kind'] == 'after' and r['query'] == update]
    with connection() as db:
        final = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        queue = db.execute('SELECT (SELECT count(*) FROM tasks) AS tasks,'
                           '(SELECT count(*) FROM outbox) AS outbox,'
                           '(SELECT count(*) FROM project_runs) AS runs').fetchone()
    report = dict(version=version, endpoint=endpoint, body=body, original=original, tick_now=now,
        configured_actor_before=editor_user['id'], requested_configure_actor=owner_user['id'],
        pids=pids, constraints=constraints, trace=trace, samples=samples, cycle=cycle,
        tick=tick_outcome, configure=configure_outcome, final_routine=final, queue=queue)
    if directory := os.getenv('SCHEDULER_EVIDENCE'):
        (Path(directory) / 'configure-advisory-fk.json').write_text(json.dumps(report,indent=2,default=str)+'\n')
    assert cycle is None, 'Actual Configure and second scheduler next_run formed a PostgreSQL wait cycle'
    assert tick_outcome == {'returned': None} and configure_outcome == {'status': 200}
    assert len(updates_before) == len(updates_after) == 2
    assert updates_before[1]['params'][0] == now + timedelta(seconds=15)
    for key in ('value', 'ctid', 'xmin'):
        assert updates_before[1]['state']['routine'][key] == updates_before[0]['state']['routine'][key]
    assert updates_before[1]['state']['routine']['value']['user_id'] == str(editor_user['id'])
    assert queue == {'tasks': 0, 'outbox': 0, 'runs': 0}


def _observed_routine(db, identity, execute):
    state = execute(db, "SELECT current_user AS role,current_setting('lumen.user_id',true) AS actor,"
                    "1 AS usable_cursor").fetchone()
    state['transaction_status'] = db.info.transaction_status.name
    state['routine'] = execute(db, 'SELECT to_jsonb(r) AS value,ctid::text,xmin::text,xmax::text '
                              'FROM routines r WHERE id=%s', (identity,)).fetchone()
    return state


def _write_evidence(name, value):
    if directory := os.getenv('SCHEDULER_EVIDENCE'):
        (Path(directory) / name).write_text(json.dumps(value, indent=2, default=str) + '\n')


def test_advisory_defer_preserves_outer_locks_actor_and_cursor(monkeypatch, isolated_database):
    from contextlib import contextmanager
    from test_project_scheduler_borrower import scheduled

    _, project, _, original, now = scheduled()
    real_connection = routines.connection
    real_execute = psycopg.Connection.execute
    captured = {'updates': []}

    def executing(db, statement, *args, **kwargs):
        if statement == 'UPDATE routines SET next_run=%s WHERE id=%s':
            captured['updates'].append(dict(params=args[0],
                state=_observed_routine(db, original['id'], real_execute)))
        return real_execute(db, statement, *args, **kwargs)

    @contextmanager
    def watching():
        with real_connection() as db:
            captured['before'] = _observed_routine(db, original['id'], real_execute)
            yield db
            captured['after'] = _observed_routine(db, original['id'], real_execute)
            with connection() as probe:
                with pytest.raises(psycopg.errors.LockNotAvailable) as locked:
                    with probe.transaction():
                        probe.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE NOWAIT', (original['id'],))
                captured['election_available'] = probe.execute(
                    'SELECT pg_try_advisory_xact_lock(86249003) AS ok').fetchone()['ok']
                captured['probe_usable'] = probe.execute('SELECT 1 AS ok').fetchone()['ok']
                captured['routine_lock_sqlstate'] = locked.value.sqlstate
    monkeypatch.setattr(routines, 'connection', watching)
    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    with connection() as blocker:
        blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('project:' + project,))
        routines.tick(now)
    updates = captured['updates']
    assert len(updates) == 2
    assert updates[0]['params'] == (now + timedelta(minutes=60), original['id'])
    assert updates[1]['params'] == (now + timedelta(seconds=15), original['id'])
    for key in ('value', 'ctid', 'xmin'):
        assert updates[1]['state']['routine'][key] == updates[0]['state']['routine'][key]
    before, after = captured['before'], captured['after']
    assert after['role'] == before['role']
    assert (after['actor'] or '') == (before['actor'] or '')
    assert after['usable_cursor'] == 1 and after['transaction_status'] == 'INTRANS'
    assert captured['election_available'] is False and captured['probe_usable'] == 1
    assert after['routine']['value']['user_id'] == str(original['user_id'])
    assert after['routine']['value']['revision'] == original['revision']
    assert after['routine']['value']['project_error'] == original['project_error']
    with connection() as db:
        current = db.execute('SELECT * FROM routines WHERE id=%s', (original['id'],)).fetchone()
        assert current['next_run'] == now + timedelta(seconds=15)
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n'] == 0
    _write_evidence('advisory-defer-borrower.json', captured)


@pytest.mark.parametrize('fault', ['division', 'unrelated_nowait'])
def test_error_in_outer_defer_rolls_back_prior_batch_publication(monkeypatch, isolated_database, fault):
    from test_project_scheduler_borrower import scheduled, payload

    client, _, _, first, now = scheduled()
    _, busy_project, _, second, later = scheduled(client)
    now = later + timedelta(seconds=1)
    with connection() as db:
        first = db.execute('UPDATE routines SET next_run=%s WHERE id=%s RETURNING *',
                           (second['next_run'] - timedelta(seconds=1), first['id'])).fetchone()
    foreign_project = collection(client, 'Unrelated real NOWAIT failure')['id']
    before = payload()
    real_execute = psycopg.Connection.execute
    observed = []
    error = psycopg.errors.DivisionByZero if fault == 'division' else psycopg.errors.LockNotAvailable

    def executing(db, statement, *args, **kwargs):
        cursor = real_execute(db, statement, *args, **kwargs)
        if (statement == 'UPDATE routines SET next_run=%s WHERE id=%s'
            and args[0] == (now + timedelta(seconds=15), second['id'])):
            observed.append(real_execute(db, 'SELECT (SELECT count(*) FROM tasks) AS tasks,'
                '(SELECT count(*) FROM outbox) AS outbox,(SELECT count(*) FROM project_runs) AS runs,'
                "(SELECT count(*) FROM events WHERE kind='task.created') AS created_events").fetchone())
            if fault == 'division':
                real_execute(db, 'SELECT 1/0')
            else:
                real_execute(db, 'SELECT id FROM project_collections WHERE id=%s FOR UPDATE NOWAIT',
                             (foreign_project,))
        return cursor

    with connection() as blocker:
        blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('project:' + busy_project,))
        blocker.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE', (foreign_project,))
        with monkeypatch.context() as patch:
            patch.setattr(psycopg.Connection, 'execute', executing)
            with pytest.raises(error):
                routines.tick(now)
    after = payload()
    assert observed == [{'tasks': 1, 'outbox': 1, 'runs': 1, 'created_events': 1}]
    assert after == before
    routines.tick(now + timedelta(seconds=1))
    routines.tick(now + timedelta(seconds=2))
    with connection() as db:
        counts = db.execute('SELECT (SELECT count(*) FROM tasks) AS tasks,'
            '(SELECT count(*) FROM outbox) AS outbox,(SELECT count(*) FROM project_runs) AS runs,'
            "(SELECT count(*) FROM events WHERE kind='task.created') AS created_events").fetchone()
        assert counts == {'tasks': 2, 'outbox': 2, 'runs': 2, 'created_events': 2}
    _write_evidence('outer-defer-error-' + fault + '.json', dict(
        actual_before_failure=observed, payload_before=before, payload_after_rollback=after,
        counts_after_retry=counts, expected_sqlstate=error.sqlstate))
