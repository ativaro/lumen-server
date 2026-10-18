"""Small synthetic upload failure/GC regressions on an owned test target."""
from uuid import uuid4

import pytest
from fastapi import HTTPException

from server import storage
from server.db import connection
from test_auth import account

CONTENT = bytes.fromhex('03d9a29a67fb4bb501000400') + b'small-publication-fixture'


def route(client, kind, identity=None):
    identity = identity or uuid4()
    if kind == 'personal':
        return '/api/vault/personal/versions/' + str(identity)
    vault = client.post('/api/vault/shared', json={'title': 'Synthetic publication'}).json()
    return '/api/vault/shared/' + vault['id'] + '/versions/' + str(identity) + '?epoch=1'


def keys(target):
    with connection() as db:
        return {r['key'] for r in db.execute('SELECT key FROM storage_objects WHERE target_id=%s', (target,)).fetchall()}


def journal(target):
    with connection() as db:
        return {r['key'] for r in db.execute('SELECT key FROM storage_gc WHERE target_id=%s', (target,)).fetchall()}


@pytest.mark.parametrize('kind', ['personal', 'shared'])
def test_rejected_version_collision_is_journaled_and_collected(vault_storage, kind):
    owner, _ = account()
    other, _ = account()
    identity = uuid4()
    original = route(owner, kind, identity)
    rejected = route(other, kind, identity)
    owner.post(original, content=CONTENT).raise_for_status()
    before = keys(vault_storage)
    assert len(before) == 1
    for _ in range(2):
        assert other.post(rejected, content=CONTENT).status_code == 409
    pending = keys(vault_storage) - before
    assert len(pending) == 2 and journal(vault_storage) == pending
    storage.collect_deleted()
    assert keys(vault_storage) == before and journal(vault_storage) == set()
    assert owner.get(original.split('?')[0] + '/content').content == CONTENT


@pytest.mark.parametrize('kind', ['personal', 'shared'])
@pytest.mark.parametrize('encrypted', [False, True])
def test_object_write_failure_keeps_durable_gc_marker(vault_storage, monkeypatch, kind, encrypted):
    client, _ = account()
    endpoint = route(client, kind)
    with connection() as db:
        db.execute('UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s', (encrypted, vault_storage))
    original = storage.RawObjects.put

    def fail_after_raw_write(store, key, source):
        original(store, key, source)
        raise HTTPException(507, 'Synthetic post-write failure')

    with monkeypatch.context() as failure:
        failure.setattr(storage.RawObjects, 'put', fail_after_raw_write)
        response = client.post(endpoint, content=CONTENT)
    assert response.status_code == 507
    pending = keys(vault_storage)
    assert len(pending) == 1 and journal(vault_storage) == pending
    with connection() as db:
        row = db.execute('SELECT header,size FROM storage_objects WHERE target_id=%s', (vault_storage,)).fetchone()
        assert (row['header'] is not None) == encrypted and row['size'] == len(CONTENT)
    storage.collect_deleted()
    assert keys(vault_storage) == journal(vault_storage) == set()
    assert client.get(endpoint.split('?')[0] + '/content').status_code == 404


@pytest.mark.parametrize('kind', ['personal', 'shared'])
def test_collector_skips_inflight_and_preserves_published_vault(vault_storage, monkeypatch, kind):
    client, _ = account()
    endpoint = route(client, kind)
    original = storage.RawObjects.put
    observed = []

    def collect_during_write(store, key, source):
        original(store, key, source)
        storage.collect_deleted()
        assert journal(vault_storage) == {key}
        observed.append(key)

    with monkeypatch.context() as inflight:
        inflight.setattr(storage.RawObjects, 'put', collect_during_write)
        response = client.post(endpoint, content=CONTENT)
    assert response.status_code == 200
    assert len(observed) == 1 and keys(vault_storage) == set(observed) and journal(vault_storage) == set()
    assert client.get(endpoint.split('?')[0] + '/content').content == CONTENT
    # A stale cleanup marker must never delete a successfully published Vault object.
    with connection() as db:
        db.execute('INSERT INTO storage_gc(target_id,key) VALUES(%s,%s)', (vault_storage, observed[0]))
    storage.collect_deleted()
    assert keys(vault_storage) == set(observed) and journal(vault_storage) == set()
    assert client.get(endpoint.split('?')[0] + '/content').content == CONTENT
