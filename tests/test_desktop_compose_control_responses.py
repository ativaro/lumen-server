"""Successful controls publish their response under the actual owning transaction."""
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server import handoffs, jobs, task_control
from server.db import connection
from server.devices import token_user
from test_desktop_app_tasks import environment as environment, queued
from test_desktop_compose_pause import principal, revoke, wait_blocked
from test_desktop_compose_readers import grant


def snapshot():
    with connection() as db:
        result = {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                  for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts')}
        result['events'] = db.execute("SELECT id,kind,payload FROM events WHERE kind LIKE 'task.%%' ORDER BY id").fetchall()
        return result


def task(environment, operation, channel):
    if channel == 'original':
        value, _ = queued(environment)
        actor = principal(environment[4])
    else:
        if channel == 'native':
            grant(environment, ['tasks'])
            actor = token_user(environment[2]['token'])
        else:
            actor = principal(environment[0])
        value = jobs.submit(jobs.TaskRequest(prompt='Genuine unbound control', kind='summary', idempotency_key=str(uuid4())), actor)
    if operation == 'rerun':
        with connection() as db:
            value = db.execute("UPDATE tasks SET state='completed',result='Existing result' WHERE id=%s RETURNING *", (value['id'],)).fetchone()
    return value, actor


def control(value, operation, actor, request_id=None):
    if operation == 'pause':
        return handoffs.pause(value['id'], actor)
    if operation == 'cancel':
        return jobs.cancel_task(value['id'], actor)
    return task_control.rerun(value['id'], task_control.Rerun(revision=value['revision'], request_id=request_id or uuid4()), actor)


@pytest.mark.parametrize('operation', ['pause', 'cancel', 'rerun'])
@pytest.mark.parametrize('channel', ['original', 'native', 'browser'])
def test_authorized_commit_response_survives_waiting_revoker(environment, operation, channel):
    value, actor = task(environment, operation, channel)
    before = snapshot()
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (str(value['workspace_id']),))
            attempt = pool.submit(control, value, operation, actor)
            wait_blocked(blocker.info.backend_pid, attempt)
            with connection() as db:
                publisher = db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker.info.backend_pid,)).fetchone()['pid']
            removal = pool.submit(environment[0].post, '/api/auth/logout') if channel == 'browser' else pool.submit(revoke, environment)
            wait_blocked(publisher, removal)
            assert not removal.done() and snapshot() == before
        result = attempt.result(timeout=5)
        removal.result(timeout=5)
    expected = dict(pause='paused', cancel='cancelled', rerun='queued')[operation]
    assert result['state'] == expected
    after = snapshot()
    assert len(after['tasks']) == len(before['tasks']) + (operation == 'rerun')
    assert len(after['outbox']) == len(before['outbox']) + (operation == 'rerun')
    assert len(after['desktop_app_tasks']) == len(before['desktop_app_tasks']) + (operation == 'rerun' and channel == 'original')
    assert len(after['events']) == len(before['events']) + (2 if operation == 'rerun' else 1)
    assert all(row in after['desktop_app_tasks'] for row in before['desktop_app_tasks'])
    with pytest.raises(HTTPException) as error:
        jobs.get_task(result['id'], actor)
    assert error.value.status_code == 403
    if channel != 'browser':
        assert environment[0].get('/api/tasks/' + str(result['id'])).json()['state'] == expected


@pytest.mark.parametrize('operation', ['pause', 'cancel', 'rerun'])
@pytest.mark.parametrize('channel', ['original', 'browser'])
def test_expiry_during_actual_control_payload_rolls_back_mutation(environment, monkeypatch, operation, channel):
    value, actor = task(environment, operation, channel)
    module = dict(pause=handoffs, cancel=jobs, rerun=task_control)[operation]
    original = module.public_task
    built = []

    def slow_payload(row):
        result = original(row)
        built.append(True)
        Event().wait(1.05)
        return result

    monkeypatch.setattr(module, 'public_task', slow_payload)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        control(value, operation, actor)
    assert error.value.status_code == 403 and built == [True] and snapshot() == before


@pytest.mark.parametrize('operation', ['replay', 'disable'])
def test_unbound_response_materialization_holds_current_browser_session(environment, monkeypatch, operation):
    owner = environment[0]
    actor = principal(owner)
    value = jobs.submit(jobs.TaskRequest(prompt='Genuine unbound control', kind='summary', idempotency_key=str(uuid4())), actor)
    request_id = uuid4()
    if operation == 'replay':
        with connection() as db:
            value = db.execute("UPDATE tasks SET state='completed' WHERE id=%s RETURNING *", (value['id'],)).fetchone()
        first = control(value, 'rerun', actor, request_id)
        run = partial(control, value, 'rerun', actor, request_id)
    else:
        routine = owner.post('/api/routines', json=dict(name='Synthetic routine', kind='summary', quiet_start=0, quiet_end=0)).json()
        with connection() as db:
            db.execute('UPDATE tasks SET routine_id=%s,routine_revision=%s WHERE id=%s', (routine['id'], routine['revision'], value['id']))
        run = partial(task_control.disable_automation, value['id'], task_control.AutomationRevision(revision=routine['revision']), actor)
    original = task_control.public_task
    ready, release = Event(), Event()

    def materialize(row):
        result = original(row)
        ready.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(task_control, 'public_task', materialize)
    before = snapshot()
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempt = pool.submit(run)
        try:
            assert ready.wait(5)
            removal = pool.submit(owner.post, '/api/auth/logout')
            with connection() as db:
                reader = db.execute("SELECT l.pid FROM pg_locks l JOIN pg_class c ON c.oid=l.relation WHERE c.relname='sessions' AND l.mode='RowShareLock' AND l.granted AND l.pid<>pg_backend_pid() ORDER BY l.pid DESC LIMIT 1").fetchone()
            assert reader, 'The real response transaction must still hold its current session'
            wait_blocked(reader['pid'], removal)
            assert not removal.done()
        finally:
            release.set()
        response = attempt.result(timeout=5)
        assert removal.result(timeout=5).status_code == 200
    assert response['id'] == (first['id'] if operation == 'replay' else value['id'])
    after = snapshot()
    assert len(after['tasks']) == len(before['tasks']) and len(after['outbox']) == len(before['outbox'])
    if operation == 'replay':
        assert after == before
    else:
        with connection() as db:
            assert not db.execute('SELECT enabled FROM routines WHERE id=%s', (routine['id'],)).fetchone()['enabled']
    with pytest.raises(HTTPException) as error:
        jobs.get_task(response['id'], actor)
    assert error.value.status_code == 403
