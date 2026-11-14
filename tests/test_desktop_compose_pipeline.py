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












