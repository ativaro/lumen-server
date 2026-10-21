"""Internal Compose pipeline on real PG/queue; model output is a deterministic fixture."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from threading import Event
from time import monotonic
from uuid import uuid4, uuid5, NAMESPACE_URL

import pytest
from fastapi import HTTPException
from server import desktop_app_tasks as bound, worker
from server.db import connection
from server.jobs import TaskRequest, submit
from server.translate import TextRequest, transform
from test_desktop_app_tasks import environment as environment, binding
from test_desktop_app_scopes import app_client
from test_desktop_app_session import paired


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
        db.execute(worker.queue.schema_manager.get_schema())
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


def test_real_queue_receipt_and_ack_roll_back_and_retry_once(pipeline, monkeypatch):
    from test_worker_enqueue_db import dispatch_once
    *_, actor = pipeline
    task = transform(request(), actor)
    row = dict(task_id=str(task['id']), generation=1)
    with pytest.raises(RuntimeError, match='before commit'):
        with connection() as db:
            worker._enqueue(db, row)
            assert db.execute('SELECT count(*) n FROM procrastinate_jobs').fetchone()['n'] == 1
            raise RuntimeError('before commit')
    with connection() as db:
        assert not db.execute('SELECT queued FROM outbox WHERE task_id=%s', (task['id'],)).fetchone()['queued']
        assert db.execute('SELECT count(*) n FROM procrastinate_jobs').fetchone()['n'] == 0
    dispatch_once(monkeypatch)
    with connection() as db:
        worker._enqueue(db, row)
        worker._enqueue(db, row)
        assert db.execute('SELECT queued FROM outbox WHERE task_id=%s', (task['id'],)).fetchone()['queued']
        jobs = db.execute('SELECT queueing_lock,args FROM procrastinate_jobs').fetchall()
        assert jobs == [dict(queueing_lock=str(task['id'])+':1', args=row)]


def test_denied_enqueue_restores_actor_and_does_not_block_another_user(pipeline):
    first = seeded(pipeline)
    original = binding(first['id'])
    owner, user, device, native = paired()
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    actor = app_client(native, user, device, 'compose').get('/api/me').json()['user']
    second = transform(request(), actor)
    revoke(pipeline)
    sentinel = str(uuid4())
    with connection() as db:
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (sentinel,))
        for task in (first, second):
            worker._enqueue(db, dict(task_id=str(task['id']), generation=1))
            assert db.execute('SELECT lumen_uid()::text actor').fetchone()['actor'] == sentinel
        assert db.execute('SELECT count(*) n FROM procrastinate_jobs').fetchone()['n'] == 1
        assert db.execute('SELECT args FROM procrastinate_jobs').fetchone()['args']['task_id'] == str(second['id'])
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (first['id'],)).fetchone()['state'] == 'cancelled'
        assert not db.execute('SELECT queued FROM outbox WHERE task_id=%s', (first['id'],)).fetchone()['queued']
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


def test_authorized_final_publication_holds_revoke_until_commit(pipeline, monkeypatch):
    from server import files
    task = seeded(pipeline)
    reached, release = Event(), Event()
    publishers = []
    original = files.result_artifact

    def artifact(db, *args, **kwargs):
        result = original(db, *args, **kwargs)
        publishers.append(db.info.backend_pid)
        reached.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(files, 'result_artifact', artifact)
    monkeypatch.setattr(worker, 'respond', lambda *args: 'Authorized final')
    with ThreadPoolExecutor(max_workers=2) as pool:
        execution = pool.submit(worker.execute, str(task['id']))
        try:
            assert reached.wait(5)
            removal = pool.submit(revoke, pipeline)
            wait_blocked(publishers[0], removal)
        finally:
            release.set()
        execution.result(timeout=5)
        removal.result(timeout=5)
    with connection() as db:
        result = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert result['state'] == 'completed' and result['result'] == 'Authorized final' and result['artifact_id']
    with pytest.raises(HTTPException):
        with connection(task['actor_id']) as db:
            bound.lock(db, task['id'])


@pytest.mark.parametrize('stage', ['progress', 'final'])
def test_revoke_between_check_and_writing_transaction_prevents_publication(pipeline, monkeypatch, stage):
    import inspect
    task = seeded(pipeline)
    reached, release = Event(), Event()
    armed = []
    original = bound.lock

    def fence(db, identity):
        caller = inspect.currentframe().f_back.f_code.co_name
        if armed and caller == ('progress' if stage == 'progress' else 'execute'):
            reached.set()
            assert release.wait(5)
        return original(db, identity)

    def model(row, context, check, progress):
        check()
        armed.append(True)
        if stage == 'progress':
            progress('REVOKED-PROGRESS')
        return 'REVOKED-FINAL'

    monkeypatch.setattr(bound, 'lock', fence)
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
        result = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert result['state'] == 'cancelled' and result['result'] == '' and result['artifact_id'] is None


def test_expiry_while_queue_fence_waits_cancels_without_ack_or_retry(pipeline):
    task = seeded(pipeline)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (pipeline[-1]['csrf'],))

    def enqueue():
        with connection() as db:
            worker._enqueue(db, dict(task_id=str(task['id']), generation=1))
            assert db.execute('SELECT lumen_uid() actor').fetchone()['actor'] is None

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as writer:
            writer.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (task['id'],))
            attempt = pool.submit(enqueue)
            wait_blocked(writer.info.backend_pid, attempt)
            Event().wait(1.05)
        attempt.result(timeout=5)
    worker.execute(str(task['id']))
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (task['id'],)).fetchone()['state'] == 'cancelled'
        assert not db.execute('SELECT queued FROM outbox WHERE task_id=%s', (task['id'],)).fetchone()['queued']
        assert db.execute('SELECT count(*) n FROM procrastinate_jobs').fetchone()['n'] == 0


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
        assert db.execute('SELECT token_hash FROM sessions WHERE csrf=%s',
                          (pipeline[-1]['csrf'],)).fetchone()['token_hash'] == receipt['session_hash']
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (pipeline[-1]['csrf'],))
    original, waited = worker.event, []
    observed, pending_events = [], []

    def publication():
        with connection() as observer:
            marker = observer.execute('SELECT target_id,key FROM storage_gc WHERE target_id=%s AND key=%s',
                                      (destination['id'], key)).fetchone()
            item = observer.execute('SELECT target_id,key,size,sha256,header FROM storage_objects WHERE target_id=%s AND key=%s',
                                    (destination['id'], key)).fetchone()
        return marker, item

    def event(db, workspace, kind, payload):
        original(db, workspace, kind, payload)
        content = db.execute('SELECT result FROM tasks WHERE id=%s', (task['id'],)).fetchone()['result']
        if content and (kind == 'task.completed' if stage == 'final' else kind == 'task.changed' and payload.get('state') == 'running'):
            assert db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone() == dict(role='lumen_app', actor=str(task['actor_id']))
            assert bool(db.execute('SELECT id FROM files WHERE id=%s', (identity,)).fetchone()) == (stage == 'final')
            pending_events.append(db.execute("SELECT id FROM events WHERE kind=%s AND payload->>'id'=%s ORDER BY id DESC LIMIT 1",
                                             (kind, str(task['id']))).fetchone()['id'])
            marker, item = publication()
            physical = None
            if stage == 'final':
                with storage.RawObjects(destination).open(key) as source:
                    physical = source.read()
                with storage.Objects(destination).open(key) as source:
                    assert source.read() == content.encode()
            observed.append((marker, item, physical, storage.capacity(destination)['used']))
            waited.append(True)
            Event().wait(1.05)
            with connection() as observer:
                assert observer.execute('SELECT expires<clock_timestamp() expired FROM sessions WHERE token_hash=%s',
                                        (receipt['session_hash'],)).fetchone()['expired']

    def model(row, context, check, progress):
        if stage == 'progress':
            progress('EXPIRED-PROGRESS')
        return 'EXPIRED-FINAL'

    monkeypatch.setattr(worker, 'event', event)
    monkeypatch.setattr(worker, 'respond', model)
    worker.execute(str(task['id']))
    assert waited == [True]
    with connection() as db:
        row = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['state'] == 'cancelled' and row['result'] == '' and row['artifact_id'] is None
        assert not db.execute("SELECT id FROM files WHERE purpose='task_result'").fetchone()
        assert not db.execute("SELECT id FROM events WHERE kind='task.completed'").fetchone()
        assert db.execute('SELECT actor_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()['actor_id'] == task['actor_id']
        assert len(pending_events) == 1
        assert not db.execute('SELECT id FROM events WHERE id=%s', (pending_events[0],)).fetchone()
    assert pipeline[-2].get('/api/me').status_code == 401
    assert binding(task['id']) == receipt
    marker, item = publication()
    if stage == 'progress':
        assert observed == [(None, None, None, budget_before)]
        assert marker is None and item is None
        assert storage.capacity(destination)['used'] == budget_before
    else:
        assert marker == dict(target_id=destination['id'], key=key), 'Expired final Put must retain its exact committed cleanup journal'
        assert observed[0][0] == marker and observed[0][1] == item
        assert item['size'] == len(content) and item['sha256'] == hashlib.sha256(content).hexdigest()
        assert (item['header'] is not None) == encrypted
        with storage.RawObjects(destination).open(key) as source:
            physical = source.read()
        assert physical == observed[0][2]
        assert len(physical) == (encoded_size(len(content)) if encrypted else len(content))
        assert (physical == content) == (not encrypted)
        assert storage.capacity(destination)['used'] == observed[0][3] == budget_before + len(physical)
        with storage.Objects(destination).open(key) as source:
            assert source.read() == content
    storage.collect_deleted()
    assert publication() == (None, None)
    assert storage.capacity(destination)['used'] == budget_before
    with pytest.raises(HTTPException) as error:
        storage.RawObjects(destination).open(key)
    assert error.value.status_code == 404


@pytest.mark.parametrize('wait_on', ['existing_receipt', 'fresh_ack'])
def test_queue_expiry_after_initial_guard_rolls_back_receipt_and_ack(pipeline, monkeypatch, wait_on):
    task = seeded(pipeline)
    original = binding(task['id'])
    row = dict(task_id=str(task['id']), generation=1)
    with connection() as db:
        if wait_on == 'existing_receipt':
            worker._dispatch_queue.configure_task('lumen.execute', connection=db,
                                                 queueing_lock=row['task_id']+':1').defer(**row)
        historical = db.execute('SELECT id,args,queueing_lock,status FROM procrastinate_jobs').fetchall()
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (pipeline[-1]['csrf'],))
    sentinel = str(uuid4())

    def enqueue():
        with connection() as db:
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (sentinel,))
            worker._enqueue(db, row)
            assert db.execute('SELECT lumen_uid()::text actor').fetchone()['actor'] == sentinel
            assert db.execute('SELECT 1 healthy').fetchone()['healthy'] == 1

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as writer:
            if wait_on == 'existing_receipt':
                writer.execute('SELECT id FROM procrastinate_jobs WHERE id=%s FOR UPDATE', (historical[0]['id'],))
            else:
                writer.execute('SELECT task_id FROM outbox WHERE task_id=%s FOR UPDATE', (task['id'],))
            attempt = pool.submit(enqueue)
            wait_blocked(writer.info.backend_pid, attempt)
            waiting = writer.execute('SELECT query FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))',
                                     (writer.info.backend_pid,)).fetchone()['query']
            assert ('FROM procrastinate_jobs' if wait_on == 'existing_receipt' else 'UPDATE outbox SET queued=true') in waiting
            Event().wait(1.05)
            assert writer.execute('SELECT expires<clock_timestamp() expired FROM sessions WHERE csrf=%s',
                                  (pipeline[-1]['csrf'],)).fetchone()['expired']
        attempt.result(timeout=5)
    with connection() as db:
        assert not db.execute('SELECT queued FROM outbox WHERE task_id=%s', (task['id'],)).fetchone()['queued']
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (task['id'],)).fetchone()['state'] == 'cancelled'
        assert db.execute('SELECT id,args,queueing_lock,status FROM procrastinate_jobs').fetchall() == historical
        events = db.execute("SELECT count(*) n FROM events WHERE kind='task.changed'").fetchone()['n']
        assert events == 1

    model_calls = []

    def no_model(*args):
        model_calls.append(True)
        raise AssertionError('A terminal rejected task must not call the model')

    monkeypatch.setattr(worker, 'respond', no_model)
    with connection() as db:
        worker._enqueue(db, row)
    worker.execute(str(task['id']))
    assert not model_calls
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='task.changed'").fetchone()['n'] == events
        assert db.execute('SELECT id,args,queueing_lock,status FROM procrastinate_jobs').fetchall() == historical
    assert binding(task['id']) == original


@pytest.mark.parametrize('stage', ['claim', 'lease'])
def test_share_reader_cannot_let_expired_claim_or_lease_commit(pipeline, monkeypatch, stage):
    from contextlib import contextmanager
    import inspect
    task = seeded(pipeline)
    original_connection, original_guard = worker.connection, bound.worker_lock
    reached, release = Event(), Event()
    running_commits, model_calls = [], []

    @contextmanager
    def observe_connection(user_id=None):
        with original_connection(user_id) as db:
            yield db
        if user_id is None:
            with original_connection() as probe:
                row = probe.execute('SELECT state,lease_until FROM tasks WHERE id=%s', (task['id'],)).fetchone()
                if row['state'] == 'running':
                    running_commits.append(row['lease_until'])

    def guard(db, identity):
        if stage == 'lease' and inspect.currentframe().f_back.f_code.co_name == 'check' and not reached.is_set():
            reached.set()
            assert release.wait(5)
        return original_guard(db, identity)

    def no_model(*args):
        model_calls.append(True)
        return 'Unexpected model call'

    monkeypatch.setattr(worker, 'connection', observe_connection)
    monkeypatch.setattr(bound, 'worker_lock', guard)
    monkeypatch.setattr(worker, 'respond', no_model)
    with ThreadPoolExecutor(max_workers=1) as pool:
        if stage == 'lease':
            execution = pool.submit(worker.execute, str(task['id']))
            assert reached.wait(5)
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (pipeline[-1]['csrf'],))
        try:
            with connection(task['actor_id']) as reader:
                assert bound.access(reader, task['id'], pipeline[-1])
                if stage == 'claim':
                    execution = pool.submit(worker.execute, str(task['id']))
                else:
                    release.set()
                wait_blocked(reader.info.backend_pid, execution)
                with connection() as observer:
                    waiting = observer.execute('SELECT query FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))',
                                               (reader.info.backend_pid,)).fetchone()['query']
                assert ("SET state='running'" if stage == 'claim' else "SET lease_until=") in waiting
                Event().wait(1.05)
                with connection() as observer:
                    assert observer.execute('SELECT expires<clock_timestamp() expired FROM sessions WHERE csrf=%s',
                                            (pipeline[-1]['csrf'],)).fetchone()['expired']
        finally:
            release.set()
        execution.result(timeout=5)
    assert len(running_commits) == (0 if stage == 'claim' else 1), 'No expired claim/lease mutation may commit'
    assert not model_calls
    with connection() as db:
        row = db.execute('SELECT state,result,artifact_id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['state'] == 'cancelled' and row['result'] == '' and row['artifact_id'] is None
