"""Run only against the harness's disposable PostgreSQL database."""

import hashlib
import pytest
from fastapi import HTTPException
from server import files, storage
from server.db import connection
from test_auth import account
from uuid import uuid4
from types import SimpleNamespace


@pytest.fixture(autouse=True)
def data_storage(isolated_database, vault_storage):
    # Explicit tiny destination: production's 10GiB reserve cannot fit the test tmpfs.
    with connection() as db:
        db.execute('UPDATE storage_targets SET budget_bytes=%s WHERE id=%s', (16 * 1024**2, vault_storage))
        db.execute("INSERT INTO storage_classes VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (vault_storage,))


@pytest.mark.parametrize('encrypted', [False, True])
def test_failed_new_put_is_collectable_without_losing_crypto_reservation(isolated_database, tmp_path, monkeypatch, encrypted):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _ = account()
    destination = storage.target(category='data')
    with connection() as db:
        db.execute('UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s', (encrypted, destination['id']))

    def fail(*args):
        raise HTTPException(507, 'synthetic target failure')

    with monkeypatch.context() as failed:
        failed.setattr(storage.RawObjects, 'put', fail)
        response = owner.post('/api/files', files={'file': ('failed.txt', b'synthetic failed upload', 'text/plain')})
    assert response.status_code == 507, response.text
    with connection() as db:
        orphan = db.execute('SELECT o.* FROM storage_objects o JOIN storage_gc g USING(target_id,key)').fetchall()
        assert len(orphan) == 1
        item = orphan[0]
        assert item['size'] == len(b'synthetic failed upload')
        assert item['sha256'] == hashlib.sha256(b'synthetic failed upload').hexdigest()
        assert (item['header'] is not None) == encrypted
        assert not db.execute('SELECT 1 FROM files WHERE id::text=%s', (item['key'],)).fetchone()
    storage.collect_deleted()
    with connection() as db:
        assert not db.execute('SELECT 1 FROM storage_objects WHERE target_id=%s AND key=%s', (item['target_id'], item['key'])).fetchone()
        assert not db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s', (item['target_id'], item['key'])).fetchone()


def test_metadata_failure_keeps_orphan_journal_until_collected(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _ = account()

    def fail(*args):
        raise HTTPException(409, 'synthetic publication failure')

    with monkeypatch.context() as failed:
        failed.setattr(files, 'event', fail)
        response = owner.post('/api/files', files={'file': ('failed.txt', b'raw write succeeded', 'text/plain')})
    assert response.status_code == 409, response.text
    with connection() as db:
        item = db.execute('SELECT target_id,key FROM storage_gc').fetchone()
        assert item is not None
    store = storage.Objects(storage.target(item['target_id']))
    with store.open(item['key']) as source:
        assert source.read() == b'raw write succeeded'
    storage.collect_deleted()
    with pytest.raises(HTTPException) as raised:
        store.open(item['key'])
    assert raised.value.status_code == 404


def test_collector_skips_inflight_and_preserves_published_file(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _ = account()
    original = storage.RawObjects.put
    observed = []

    def write(store, key, source):
        original(store, key, source)
        storage.collect_deleted()
        with connection() as db:
            assert db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s', (store.row['id'], key)).fetchone()
        observed.append(key)

    with monkeypatch.context() as inflight:
        inflight.setattr(storage.RawObjects, 'put', write)
        response = owner.post('/api/files', files={'file': ('safe.txt', b'published content', 'text/plain')})
    assert response.status_code == 200, response.text
    key = response.json()['id']
    assert observed == [key]
    with connection() as db:
        row = db.execute('SELECT storage_target FROM files WHERE id=%s', (key,)).fetchone()
        assert not db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (key,)).fetchone()

        db.execute('INSERT INTO storage_gc(target_id,key) VALUES(%s,%s)', (row['storage_target'], key))
    storage.collect_deleted()
    assert owner.get('/api/files/' + key + '/content').content == b'published content'
    with connection() as db:
        assert db.execute('SELECT 1 FROM storage_objects WHERE target_id=%s AND key=%s', (row['storage_target'], key)).fetchone()
        assert not db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (key,)).fetchone()


def test_staging_budget_is_shared_and_low_space_keeps_resumable_data(isolated_database, tmp_path, monkeypatch):
    from server import drive_uploads

    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_BUDGET_BYTES', '6')
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_BYTES', '0')
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_PERCENT', '0')
    stats = SimpleNamespace(free=10000, total=10000)
    monkeypatch.setattr(drive_uploads.shutil, 'disk_usage', lambda path: stats)
    owner, _ = account()
    other, _ = account()
    payload = b'abcd'
    body = {'name': 'resume.txt', 'size': 4, 'sha256': hashlib.sha256(payload).hexdigest()}
    first = owner.post('/api/drive/uploads/' + str(uuid4()), json=body)
    assert first.status_code == 200, first.text
    path = '/api/drive/uploads/' + first.json()['id']
    assert other.post('/api/drive/uploads/' + str(uuid4()), json=body).status_code == 507
    assert owner.put(path, params={'offset': 0}, content=b'ab', headers={'content-type': 'text/plain'}).status_code == 200
    stats.free = 1
    assert owner.put(path, params={'offset': 2}, content=b'cd').status_code == 507
    assert owner.get(path).json()['offset'] == 2
    assert drive_uploads.stage(first.json()['id']).read_bytes() == b'ab'
    stats.free = 10000
    assert owner.put(path, params={'offset': 2}, content=b'cd').status_code == 200
    complete = owner.post(path + '/finish')
    assert complete.status_code == 200, complete.text
    assert owner.get('/api/files/' + complete.json()['id'] + '/content').content == payload
    next_upload = other.post('/api/drive/uploads/' + str(uuid4()), json=body)
    assert next_upload.status_code == 200, next_upload.text
    assert other.delete('/api/drive/uploads/' + next_upload.json()['id']).status_code == 200
    assert owner.post('/api/drive/uploads/' + str(uuid4()), json={**body, 'name': 'after-cancel.txt'}).status_code == 200
