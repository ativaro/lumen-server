"""Internal Compose pipeline on real PG/queue; model output is a deterministic fixture."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from threading import Event
from time import monotonic
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest
from fastapi import HTTPException
import native_worker as worker
from database import connection, origin
from task_oracle import TaskRequest
from task_oracle import submit
from test_desktop_app_tasks import environment as environment, binding
from test_desktop_app_scopes import app_client
from test_desktop_app_session import paired
import native_worker


@pytest.fixture
def pipeline(environment, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, device, native, *_ = environment
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate', 'tasks'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = app_client(native, user, device, 'compose')
    actor = client.get('/api/me').json()['user']
    assert actor['capabilities'] == ['translate']
    with connection() as db:
        native_worker.apply_schema(db)
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE kind='local'")
    return owner, user, device, native, client, actor




def seeded(pipeline):
    *_, actor = pipeline
    with connection(actor['id']) as db:
        task = submit(TaskRequest(prompt='Synthetic original', kind='text_transform', idempotency_key=str(uuid4())), actor, transaction=db)
        assert db.execute('SELECT lumen_bind_desktop_task(%s,%s,%s,%s) AS bound', (task['id'], actor['device_id'], actor['csrf'], origin())).fetchone()['bound']
    return task


def revoke(pipeline):
    owner, user, device, *_ = pipeline
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['tasks'], 'revision': owner.get(path).json()['revision']}).raise_for_status()




















def wait_blocked(blocker, future):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as db:
            if db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker,)).fetchone():
                return
        if future.done():
            break
        Event().wait(0.01)
    raise AssertionError('No actual database blocker observed')


@contextmanager
def gate(table, condition, body):
    """A database gate inside the native body's own transaction: `body` runs before a matching insert."""
    with connection() as db:
        db.execute('CREATE SEQUENCE IF NOT EXISTS test_compose_gate_hits')
        db.execute('GRANT USAGE ON SEQUENCE test_compose_gate_hits TO PUBLIC')
        db.execute(f"CREATE OR REPLACE FUNCTION test_compose_gate() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF {condition} THEN PERFORM nextval('test_compose_gate_hits');{body} END IF; RETURN NEW; END $$")
        db.execute(f'CREATE TRIGGER test_compose_gate BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION test_compose_gate()')
    try:
        yield lambda: hits()
    finally:
        with connection() as db:
            db.execute(f'DROP TRIGGER test_compose_gate ON {table}')
            db.execute('DROP FUNCTION test_compose_gate()')
            db.execute('DROP SEQUENCE test_compose_gate_hits')


def hits():
    with connection() as db:
        row = db.execute('SELECT last_value,is_called FROM test_compose_gate_hits').fetchone()
    return row['last_value'] if row['is_called'] else 0


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_worker_cannot_publish_after_real_grant_revocation(pipeline, monkeypatch):
    task = seeded(pipeline)
    original = binding(task['id'])
    reached, release = Event(), Event()

    def model(row, context, check, progress):
        check()
        reached.set()
        assert release.wait(5)
        progress('REVOKED-PROGRESS-MARKER')
        return 'REVOKED-FINAL-MARKER'

    monkeypatch.setattr(worker, 'respond', model)
    with ThreadPoolExecutor(max_workers=1) as pool:
        execution = pool.submit(worker.execute, str(task['id']))
        try:
            assert reached.wait(5)
            revoke(pipeline)
        finally:
            release.set()
        execution.result(timeout=5)
    with connection() as db:
        row = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert 'REVOKED' not in row['result'], 'Revoked app progress must never commit'
        assert row['state'] in ('cancelled', 'failed') and row['artifact_id'] is None
        assert db.execute('SELECT count(*) n FROM procrastinate_jobs').fetchone()['n'] == 0
        assert not db.execute("SELECT id FROM files WHERE purpose='task_result'").fetchone()
    assert binding(task['id']) == original



def test_concurrent_deliveries_claim_once_without_locks_across_model(pipeline, monkeypatch):
    task = seeded(pipeline)
    reached, release = Event(), Event()
    calls = []

    def model(row, context, check, progress):
        check()
        calls.append(row['id'])
        reached.set()
        assert release.wait(5)
        return 'One execution'

    monkeypatch.setattr(worker, 'respond', model)
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(worker.execute, str(task['id'])) for _ in range(2)]
        try:
            assert reached.wait(5)
            deadline = monotonic() + 3
            while not any(run.done() for run in runs) and monotonic() < deadline:
                Event().wait(0.01)
            assert sum(run.done() for run in runs) == 1
            with connection() as db:
                db.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE NOWAIT', (pipeline[2]['id'],))
                db.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE NOWAIT', (task['id'],))
        finally:
            release.set()
        for run in runs:
            run.result(timeout=5)
    assert len(calls) == 1
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (task['id'],)).fetchone()['state'] == 'completed'



@pytest.mark.parametrize('stage', ['progress', 'final'])
def test_revoke_between_check_and_writing_transaction_prevents_publication(pipeline, monkeypatch, stage):
    task = seeded(pipeline)

    def model(row, context, check, progress):
        check()
        revoke(pipeline)
        if stage == 'progress':
            progress('REVOKED-PROGRESS')
        return 'REVOKED-FINAL'

    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(str(task['id']))
    with connection() as db:
        result = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert result['state'] == 'cancelled' and result['result'] == '' and result['artifact_id'] is None



def test_expired_app_session_cancels_at_claim_without_model_or_artifact(pipeline, monkeypatch):
    task = seeded(pipeline)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (pipeline[-1]['csrf'],))
    native_worker.dispatch()
    monkeypatch.setattr(worker, 'respond', lambda *args: pytest.fail('An expired app session reached the model'))
    worker.execute(str(task['id']))
    worker.execute(str(task['id']))
    with connection() as db:
        row = db.execute('SELECT state,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row == {'state': 'cancelled', 'artifact_id': None}
        assert db.execute("SELECT count(*) n FROM events WHERE kind='task.changed'").fetchone()['n'] == 1
