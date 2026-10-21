"""Real Code writers use the same journal/transaction contract as file publication."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest

from server import code_project_runs as runs, code_project_storage as snapshots, storage
from server.db import connection
from test_code_project_api import source
from test_code_project_publication import actor, state


def fresh(source):
    response = source.owner.post('/api/code-library', json={
        'kind': 'code', 'title': 'Lumen neuer Code', 'definition': {'prompt': 'Bearbeite diese Quellen.'},
    })
    response.raise_for_status()
    return response.json()


def test_normal_initialize_commits_marker_before_bytes_and_holds_it_through_outer_commit(source, monkeypatch):
    entry = fresh(source)
    actual = storage.Objects.put
    observed = []
    def put(objects, key, data, **kwargs):
        with connection() as other:
            assert other.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s',
                                 (objects.row['id'], key)).fetchone(), 'Normal writer has no committed publication marker'
        value = actual(objects, key, data, **kwargs)
        storage.collect_deleted()
        with connection() as other:
            assert other.execute('SELECT 1 FROM storage_objects WHERE target_id=%s AND key=%s',
                                 (objects.row['id'], key)).fetchone(), 'Collector removed uncommitted publication'
        observed.append(key)
        return value
    monkeypatch.setattr(storage.Objects, 'put', put)
    with connection(source.user['id']) as db:
        before = actor(db)
        repo = runs.initialize(db, entry['id'], source.user, {'main.py': 'value=2\n'}, entry_revision=entry['revision'])
        assert actor(db) == before
        storage.collect_deleted()
        with connection() as other:
            assert not other.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()
    assert observed == [repo['snapshot']['object_key']]
    assert state(repo['snapshot'])[0] and state(repo['snapshot'])[1] is None
    assert snapshots.load(repo['snapshot']) == {'main.py': 'value=2\n'}


def test_rolled_back_initialize_leaves_collectable_bytes_and_original_head_unchanged(source):
    entry = fresh(source)
    original = state(source.repo['snapshot'])
    with connection(source.user['id']) as db:
        repo = runs.initialize(db, entry['id'], source.user, {'rollback.py': 'uncommitted\n'}, entry_revision=entry['revision'])
        db.rollback()
    assert state(repo['snapshot'])[0] and state(repo['snapshot'])[1], 'Rollback must preserve its independently committed marker'
    storage.collect_deleted()
    assert state(repo['snapshot']) == (None, None, None)
    assert state(source.repo['snapshot']) == original
    with connection(source.user['id']) as db:
        assert not db.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()


def test_collected_registration_never_writes_unmarked_bytes(source, monkeypatch):
    from fastapi import HTTPException
    entry = fresh(source)
    actual = storage._publication_lock
    called = []
    @contextmanager
    def removed(db, target, key):
        storage.collect_deleted()
        with actual(db, target, key):
            yield
    monkeypatch.setattr(storage, '_publication_lock', removed)
    monkeypatch.setattr(storage.Objects, 'put', lambda *args, **kwargs: called.append(True))
    with pytest.raises(HTTPException) as error:
        with connection(source.user['id']) as db:
            runs.initialize(db, entry['id'], source.user, {'never.py': 'unmarked\n'}, entry_revision=entry['revision'])
    assert error.value.status_code == 503 and not called


def test_same_key_race_refuses_lost_marker_then_retries_identical_object(source, monkeypatch):
    from fastapi import HTTPException
    before = state(source.repo['snapshot'])
    ready = threading.Event()
    worker = {}
    actual = storage._register_publication
    def registered(db, target, key):
        result = actual(db, target, key)
        if threading.current_thread() is not threading.main_thread():
            ready.set()
        return result
    monkeypatch.setattr(storage, '_register_publication', registered)
    def second():
        with connection(source.user['id']) as db:
            worker['pid'] = db.execute('SELECT pg_backend_pid() pid').fetchone()['pid']
            with snapshots.store(db, source.entry['id'], source.files) as snapshot:
                return snapshot
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(source.user['id']) as db:
            db.execute('SELECT 1')
            with snapshots.store(db, source.entry['id'], source.files) as snapshot:
                pending = pool.submit(second)
                assert ready.wait(2)
                until = time.monotonic() + 2
                while True:
                    with connection() as observer:
                        wait = observer.execute('SELECT wait_event_type FROM pg_stat_activity WHERE pid=%s',
                                                (worker['pid'],)).fetchone()
                    if wait and wait['wait_event_type'] == 'Lock':
                        break
                    assert not pending.done() and time.monotonic() < until
                    time.sleep(.01)
                storage.collect_deleted()
                assert state(snapshot)[0] == before[0] and state(snapshot)[2] == before[2]
        with pytest.raises(HTTPException) as error:
            pending.result(timeout=3)
        assert error.value.status_code == 503
    with connection(source.user['id']) as db:
        db.execute('SELECT 1')
        with snapshots.store(db, source.entry['id'], source.files) as retry:
            assert retry == source.repo['snapshot']
    assert state(source.repo['snapshot']) == before


def test_expired_completion_rolls_back_head_but_preserves_new_object_cleanup_marker(source, monkeypatch):
    from fastapi import HTTPException
    from test_code_project_runs import start, running
    run = start(source.case)
    running(run)
    actual = storage.Objects.put
    written = []
    def delayed(objects, key, data, **kwargs):
        value = actual(objects, key, data, **kwargs)
        written.append((objects.row['id'], key))
        time.sleep(.6)
        return value
    monkeypatch.setattr(storage.Objects, 'put', delayed)
    with connection() as setup:
        setup.execute("UPDATE tasks SET lease_until=clock_timestamp()+interval '500 milliseconds' WHERE id=%s", (run['task_id'],))
    with pytest.raises(HTTPException) as error:
        with connection(source.user['id']) as db:
            runs.complete(db, run['task_id'], run['generation'], {'late.py': 'Must not publish'})
    assert error.value.status_code == 409 and len(written) == 1
    with connection() as db:
        assert db.execute('SELECT snapshot FROM code_project_repos WHERE entry_id=%s', (source.entry['id'],)).fetchone()['snapshot'] == source.repo['snapshot']
        assert db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s', written[0]).fetchone()
    storage.collect_deleted()
    with connection() as db:
        assert not db.execute('SELECT 1 FROM storage_objects WHERE target_id=%s AND key=%s', written[0]).fetchone()
    assert snapshots.load(source.repo['snapshot']) == source.files


def test_store_requires_live_borrowed_transaction_and_an_actual_reference(source):
    with connection(source.user['id']) as db:
        db.rollback()
        with pytest.raises(RuntimeError, match='aktive Code'):
            with snapshots.store(db, source.entry['id'], {'idle.py': 'No transaction'}):
                pytest.fail('An idle transaction must never publish')
        db.execute('SELECT 1')
        original = actor(db)
        with pytest.raises(RuntimeError, match='nicht veröffentlicht'):
            with snapshots.store(db, source.entry['id'], {'orphan.py': 'No metadata reference'}) as snapshot:
                pass
        assert actor(db) == original
    assert state(snapshot)[0] and state(snapshot)[1]
    storage.collect_deleted()
    assert state(snapshot) == (None, None, None)
