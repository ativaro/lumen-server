"""Internal Compose pipeline on real PG/queue; model output is a deterministic fixture."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from threading import Event
from time import monotonic
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest
from fastapi import HTTPException
from server import desktop_app_tasks as bound
import native_worker as worker
from server.db import connection
from server.jobs import TaskRequest, submit
from server.translate import TextRequest, transform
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


def request():
    return TextRequest(text='Synthetic Grüezi 世界', mode='correct', idempotency_key=str(uuid4()))


def seeded(pipeline):
    *_, actor = pipeline
    with connection(actor['id']) as db:
        task = submit(TaskRequest(prompt='Synthetic original', kind='text_transform', idempotency_key=str(uuid4())), actor, transaction=db)
        assert bound.bind(db, task['id'], actor)
    return task


def revoke(pipeline):
    owner, user, device, *_ = pipeline
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['tasks'], 'revision': owner.get(path).json()['revision']}).raise_for_status()


def test_actual_transform_binds_in_the_insert_outbox_transaction(pipeline):
    *_, client, actor = pipeline
    body = request()
    response = client.post('/api/translate', json=body.model_dump())
    assert response.status_code == 200, response.text
    task = transform(body, actor)
    assert str(task['id']) == response.json()['id']
    original = binding(task['id'])
    assert transform(body, actor)['id'] == task['id']
    assert original is not None, 'The actual Compose producer must bind before its INSERT transaction commits'
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM desktop_app_task_inserts').fetchone()['n'] == 1
    assert transform(body, actor)['id'] == task['id'] and binding(task['id']) == original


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


@pytest.mark.parametrize('boundary', ['bind', 'event'])
def test_failed_producer_rolls_back_binding_outbox_and_event(pipeline, monkeypatch, boundary):
    from server import jobs
    *_, actor = pipeline
    original = bound.bind if boundary == 'bind' else jobs.event

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('synthetic producer rollback')

    monkeypatch.setattr(bound if boundary == 'bind' else jobs, boundary, fail)
    with pytest.raises(RuntimeError, match='synthetic producer rollback'):
        transform(request(), actor)
    with connection() as db:
        for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts'):
            assert db.execute('SELECT count(*) n FROM ' + table).fetchone()['n'] == 0
        assert db.execute("SELECT count(*) n FROM events WHERE kind='task.created'").fetchone()['n'] == 0


def test_binding_receipt_matches_the_real_producer_transaction(pipeline, monkeypatch):
    *_, actor = pipeline
    original, seen = bound.bind, []

    def observe(db, identity, user):
        seen.append(db.execute('SELECT pg_current_xact_id()::text xid').fetchone()['xid'])
        return original(db, identity, user)

    monkeypatch.setattr(bound, 'bind', observe)
    task = transform(request(), actor)
    with connection() as db:
        receipt = db.execute('SELECT created_xact::text xid FROM desktop_app_task_inserts WHERE task_id=%s', (task['id'],)).fetchone()
    assert seen == [receipt['xid']]


def test_replay_requires_original_app_session_and_preserves_one_operation(pipeline):
    owner, user, device, native, client, actor = pipeline
    body = request()
    task = transform(body, actor)
    original = binding(task['id'])
    assert transform(body, actor)['id'] == task['id']
    replacement = app_client(native, user, device, 'compose').get('/api/me').json()['user']
    for principal in (actor, replacement, dict(id=user['id']), dict(id=user['id'], device_id=device['id'], device_kind='desktop')):
        with pytest.raises(HTTPException) as error:
            transform(body, principal)
        assert error.value.status_code == 403
    with pytest.raises(HTTPException) as error:
        transform(body.model_copy(update={'text': 'Changed request'}), actor)
    assert error.value.status_code == 409
    assert binding(task['id']) == original
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 1
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1


def test_real_queue_receipt_and_ack_are_written_once(pipeline):
    *_, actor = pipeline
    task = transform(request(), actor)
    row = dict(task_id=str(task['id']), generation=1)
    assert native_worker.dispatch() == 1
    native_worker.dispatch()
    with connection() as db:
        assert db.execute('SELECT queued FROM outbox WHERE task_id=%s', (task['id'],)).fetchone()['queued']
        jobs = db.execute('SELECT queueing_lock,args FROM procrastinate_jobs').fetchall()
        assert jobs == [dict(queueing_lock=str(task['id'])+':1', args=row)]


def test_denied_task_is_cancelled_at_claim_and_does_not_block_another_user(pipeline, monkeypatch):
    # worker: the native dispatcher only enqueues; the app guard runs when the body claims the task.
    first = seeded(pipeline)
    original = binding(first['id'])
    owner, user, device, native = paired()
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    actor = app_client(native, user, device, 'compose').get('/api/me').json()['user']
    second = transform(request(), actor)
    revoke(pipeline)
    native_worker.dispatch()
    monkeypatch.setattr(worker, 'respond', lambda *args: pytest.fail('A revoked app task reached the model'))
    worker.execute(str(first['id']))
    with connection() as db:
        cancelled = db.execute('SELECT state,error FROM tasks WHERE id=%s', (first['id'],)).fetchone()
        assert cancelled == {'state': 'cancelled', 'error': 'Die App-Sitzung oder Auftragsfreigabe wurde entzogen.'}
        assert db.execute('SELECT queued FROM outbox WHERE task_id=%s', (second['id'],)).fetchone()['queued']
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (second['id'],)).fetchone()['state'] == 'queued'
    assert binding(first['id']) == original


def test_translate_only_app_completes_without_assistant_task_capability(pipeline, monkeypatch):
    owner, user, device, native, *_ = pipeline
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    actor = app_client(native, user, device, 'compose').get('/api/me').json()['user']
    task = transform(request(), actor)
    calls = []

    def model(row, context, check, progress):
        calls.append(row['id'])
        assert not row['tools_enabled'] and context == ''
        check()
        progress('Allowed progress')
        return 'Allowed result'

    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(task['id'])
    with connection() as db:
        result = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert result['state'] == 'completed' and result['result'] == 'Allowed result' and result['artifact_id']
        assert len(calls) == 1
        assert not db.execute('SELECT 1 FROM assistant_tool_calls WHERE task_id=%s', (task['id'],)).fetchone()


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


def test_authorized_final_publication_holds_revoke_until_commit(pipeline, monkeypatch):
    task = seeded(pipeline)
    monkeypatch.setattr(worker, 'respond', lambda *args: 'Authorized final')
    # The publishing transaction marks itself and then waits on the test before its completion event.
    waiting = 'PERFORM pg_advisory_xact_lock_shared(86249901);PERFORM pg_advisory_lock(86249902);PERFORM pg_advisory_unlock(86249902);'
    with gate('events', "NEW.kind='task.completed'", waiting), connection() as holder:
        holder.execute('SELECT pg_advisory_lock(86249902)')
        with ThreadPoolExecutor(max_workers=2) as pool:
            execution = pool.submit(worker.execute, str(task['id']))
            try:
                deadline, publisher = monotonic() + 30, None
                while publisher is None and monotonic() < deadline and not execution.done():
                    with connection() as db:
                        row = db.execute("SELECT pid FROM pg_locks WHERE locktype='advisory' AND objid=86249901 AND granted").fetchone()
                    publisher = row and row['pid']
                    Event().wait(0.02)
                assert publisher, 'The publication never reached its completion event'
                removal = pool.submit(revoke, pipeline)
                wait_blocked(publisher, removal)
            finally:
                holder.execute('SELECT pg_advisory_unlock(86249902)')
            execution.result(timeout=30)
            removal.result(timeout=30)
    with connection() as db:
        result = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert result['state'] == 'completed' and result['result'] == 'Authorized final' and result['artifact_id']
    with pytest.raises(HTTPException):
        with connection(task['actor_id']) as db:
            bound.lock(db, task['id'])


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


def test_old_native_text_task_stays_unbound_and_runs_its_legacy_path(pipeline, monkeypatch):
    owner, user, device, native, client, actor = pipeline
    body = request()
    principal = dict(id=user['id'], device_id=device['id'], device_kind='desktop')
    task = transform(body, principal)
    assert binding(task['id']) is None
    with pytest.raises(HTTPException) as error:
        transform(body, actor)
    assert error.value.status_code == 403 and binding(task['id']) is None
    monkeypatch.setattr(worker, 'respond', lambda *args: 'Existing native result')
    worker.execute(str(task['id']))
    with connection() as db:
        row = db.execute('SELECT state,result FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['state'] == 'completed' and row['result'] == 'Existing native result'
        assert db.execute('SELECT count(*) n FROM tasks').fetchone()['n'] == 1


@pytest.mark.parametrize('stage', ['progress', 'final'])
@pytest.mark.parametrize('encrypted', [False, True])
def test_expiry_during_event_publication_rolls_back_content(pipeline, monkeypatch, stage, encrypted):
    from server import storage
    from server.auth import digest
    from server.storage_crypto import encoded_size

    task = seeded(pipeline)
    receipt = binding(task['id'])
    identity = uuid5(NAMESPACE_URL, 'lumen-result:' + str(task['id']))
    key, content = str(identity), b'EXPIRED-FINAL'
    destination = storage.target(category='app_data')
    budget_before = storage.capacity(destination)['used']
    assert pipeline[-2].get('/api/me').status_code == 200
    assert receipt['session_hash'] == digest(pipeline[-2].cookies['lumen_session'])
    with connection() as db:
        db.execute('UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s', (encrypted, destination['id']))

    def publication():
        with connection() as observer:
            marker = observer.execute('SELECT target_id,key FROM storage_gc WHERE target_id=%s AND key=%s',
                                      (destination['id'], key)).fetchone()
            item = observer.execute('SELECT target_id,key,size,sha256,header FROM storage_objects WHERE target_id=%s AND key=%s',
                                    (destination['id'], key)).fetchone()
        return marker, item

    def expire():
        # The session ends while the body's next event is being written.
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE token_hash=%s", (receipt['session_hash'],))

    def model(row, context, check, progress):
        expire()
        if stage == 'progress':
            progress('EXPIRED-PROGRESS')
        return 'EXPIRED-FINAL'

    kind = "NEW.kind='task.completed'" if stage == 'final' else "NEW.kind='task.changed' AND NEW.payload->>'state'='running'"
    written = f"{kind} AND (SELECT result<>'' FROM tasks WHERE id=(NEW.payload->>'id')::uuid)"
    monkeypatch.setattr(worker, 'respond', model)
    with gate('events', written, 'PERFORM pg_sleep(1.05);') as waited:
        worker.execute(str(task['id']))
        assert waited() == 1
    with connection() as db:
        row = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['state'] == 'cancelled' and row['result'] == '' and row['artifact_id'] is None
        assert not db.execute("SELECT id FROM files WHERE purpose='task_result'").fetchone()
        assert not db.execute("SELECT id FROM events WHERE kind='task.completed'").fetchone()
        assert not db.execute("SELECT id FROM events WHERE kind='task.changed' AND payload->>'state'='running' AND payload ? 'result'").fetchone()
        assert db.execute('SELECT actor_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()['actor_id'] == task['actor_id']
    assert pipeline[-2].get('/api/me').status_code == 401
    assert binding(task['id']) == receipt
    marker, item = publication()
    if stage == 'progress':
        assert marker is None and item is None
        assert storage.capacity(destination)['used'] == budget_before
    else:
        assert marker == dict(target_id=destination['id'], key=key), 'Expired final Put must retain its exact committed cleanup journal'
        assert item['size'] == len(content) and item['sha256'] == hashlib.sha256(content).hexdigest()
        assert (item['header'] is not None) == encrypted
        with storage.RawObjects(destination).open(key) as source:
            physical = source.read()
        assert len(physical) == (encoded_size(len(content)) if encrypted else len(content))
        assert (physical == content) == (not encrypted)
        assert storage.capacity(destination)['used'] == budget_before + len(physical)
        with storage.Objects(destination).open(key) as source:
            assert source.read() == content
    native_worker.collect_deleted()
    assert publication() == (None, None)
    assert storage.capacity(destination)['used'] == budget_before
    with pytest.raises(HTTPException) as error:
        storage.RawObjects(destination).open(key)
    assert error.value.status_code == 404


def test_share_reader_cannot_let_expired_claim_commit(pipeline, monkeypatch):
    task = seeded(pipeline)
    monkeypatch.setattr(worker, 'respond', lambda *args: pytest.fail('An expired claim reached the model'))
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '2 seconds' WHERE csrf=%s", (pipeline[-1]['csrf'],))
    with connection(task['actor_id']) as reader:
        assert bound.access(reader, task['id'], pipeline[-1])
        # A reader holding the session and the task must not let a claim commit past the expiry.
        before = reader.execute('SELECT state,revision FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        with pytest.raises(AssertionError, match='55P03'):
            worker.step(f"execute:{task['id']}:1")
        with connection() as observer:
            assert observer.execute('SELECT state,revision FROM tasks WHERE id=%s', (task['id'],)).fetchone() == before
        deadline = monotonic() + 6
        while monotonic() < deadline:
            with connection() as observer:
                if observer.execute('SELECT expires<clock_timestamp() expired FROM sessions WHERE csrf=%s',
                                    (pipeline[-1]['csrf'],)).fetchone()['expired']:
                    break
            Event().wait(0.05)
        else:
            raise AssertionError('The session never expired')
    worker.step(f"execute:{task['id']}:1")
    with connection() as db:
        row = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['state'] == 'cancelled' and row['result'] == '' and row['artifact_id'] is None
