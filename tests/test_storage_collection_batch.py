"""Bounded GC references; private markers do not enable the unjournalled Code writer."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import threading
import time

from fastapi import HTTPException
from psycopg.types.json import Jsonb
import pytest

from server import code_project_storage as snapshots, storage
from server.db import connection
from test_code_project_api import source as source
from test_code_project_publication import marker, state


def candidates(source, count):
    result = []
    for i in range(count):
        with pytest.raises(RuntimeError, match='Own orphan fixture'), connection(source.user['id']) as db:
            db.execute('SELECT 1')
            with snapshots.store(db, source.entry['id'], {'own-orphan.txt': 'Own candidate ' + str(i)}) as snapshot:
                result.append(snapshot)
                raise RuntimeError('Own orphan fixture')
    return result


def test_code_reference_helper_keeps_single_pair_contract_and_bounded_input(source):
    pair = source.repo['snapshot']
    with connection() as db:
        assert storage._code_reference(db, pair['storage_target'], pair['object_key']) is True
        assert storage._code_reference(db, pair['storage_target'], 'own-missing') is False
        assert storage._code_references(db, []) == {}
        with pytest.raises(ValueError):
            storage._code_references(db, [('own', str(i)) for i in range(11)])
        assert db.execute('SELECT 42 ok').fetchone()['ok'] == 42


def test_ten_locked_candidates_share_one_complete_descriptor_scan(source, monkeypatch):
    orphan = candidates(source, 9)
    live = source.repo['snapshot']
    for snapshot in [live, *orphan]:
        marker(snapshot)
    scans = []

    class Observed:
        def __init__(self, db): self.db = db
        def __getattr__(self, name): return getattr(self.db, name)
        def execute(self, query, params=None, *args, **kwargs):
            if isinstance(query, str) and 'WITH descriptors AS (' in query:
                scans.append(params)
            return self.db.execute(query, params, *args, **kwargs)

    @contextmanager
    def observed():
        with connection() as db:
            yield Observed(db)

    with monkeypatch.context() as patch:
        patch.setattr(storage, 'connection', observed)
        storage.collect_deleted()
    assert len(scans) == 1 and len(scans[0][0].obj) == 10
    assert state(live)[0] and state(live)[1] is None
    assert snapshots.load(live) == source.files
    assert all(state(snapshot) == (None, None, None) for snapshot in orphan)


def test_one_unrelated_unknown_descriptor_retains_all_ten_candidates(source):
    orphan = candidates(source, 10)
    for snapshot in orphan:
        marker(snapshot)
    before = [state(snapshot) for snapshot in orphan]
    with connection() as db:
        db.execute("UPDATE code_project_repos SET snapshot='{}'::jsonb WHERE entry_id=%s", (source.entry['id'],))
    storage.collect_deleted()
    assert [state(snapshot) for snapshot in orphan] == before


def test_publisher_waiting_after_batch_scan_cannot_commit_reference_to_deleted_object(source, monkeypatch):
    snapshot = candidates(source, 1)[0]
    marker(snapshot)
    scanned, writer_ready = threading.Event(), threading.Event()
    writer = {}
    blocked = []
    original = storage._code_references

    def after_scan(db, keys):
        result = original(db, keys)
        assert result[(snapshot['storage_target'], snapshot['object_key'])] is False
        collector_pid = db.execute('SELECT pg_backend_pid() pid').fetchone()['pid']
        scanned.set()
        assert writer_ready.wait(4), 'Writer never reached the real publication marker lock'
        until = time.monotonic() + 4
        while time.monotonic() < until:
            if db.execute('SELECT %s=ANY(pg_blocking_pids(%s)) blocked',
                          (collector_pid, writer['pid'])).fetchone()['blocked']:
                blocked.append(True)
                break
            time.sleep(.01)
        assert blocked, 'No real PostgreSQL publication-lock wait was observed'
        return result

    def publish():
        try:
            with connection(source.user['id']) as db:
                writer['pid'] = db.execute('SELECT pg_backend_pid() pid').fetchone()['pid']
                writer_ready.set()
                with storage._publication_lock(db, snapshot['storage_target'], snapshot['object_key']):
                    db.execute('UPDATE code_project_repos SET snapshot=%s WHERE entry_id=%s',
                               (Jsonb(snapshot), source.entry['id']))
        except HTTPException as error:
            return error.status_code
        raise AssertionError('A publisher must not adopt a marker already collected')

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(storage, '_code_references', after_scan)
        collecting = pool.submit(storage.collect_deleted)
        assert scanned.wait(4)
        publishing = pool.submit(publish)
        collecting.result(timeout=6)
        assert publishing.result(timeout=6) == 503
    assert blocked == [True]
    assert state(snapshot) == (None, None, None)
    with connection() as db:
        head = db.execute('SELECT snapshot FROM code_project_repos WHERE entry_id=%s', (source.entry['id'],)).fetchone()['snapshot']
    assert head == source.repo['snapshot'] and snapshots.load(head) == source.files


def test_committed_descriptor_under_prior_publication_lock_wins_over_collection(source):
    snapshot = candidates(source, 1)[0]
    marker(snapshot)
    with connection(source.user['id']) as db:
        with storage._publication_lock(db, snapshot['storage_target'], snapshot['object_key']):
            db.execute('UPDATE code_project_repos SET snapshot=%s WHERE entry_id=%s',
                       (Jsonb(snapshot), source.entry['id']))
            storage.collect_deleted()  # Its second transaction must skip the held marker.
            assert state(snapshot)[0] and state(snapshot)[1]
    storage.collect_deleted()
    assert state(snapshot)[0] and state(snapshot)[1] is None
    assert snapshots.load(snapshot) == {'own-orphan.txt': 'Own candidate 0'}
