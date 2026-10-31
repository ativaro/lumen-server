"""Connections may be reused, but credentials and in-flight ownership stay isolated."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from server import storage, storage_clients


@pytest.fixture(autouse=True)
def clean_clients(monkeypatch):
    storage_clients.close_clients()
    created = []
    def create(config):
        value = Mock()
        value.identity = config['secret_key']
        created.append(value)
        return value
    monkeypatch.setattr(storage_clients, '_create', create)
    yield created
    storage_clients.close_clients()


def config(secret='first'):
    return dict(endpoint='https://objects.invalid', region='test', access_key='fixture', secret_key=secret)


def test_reuses_client_and_release_is_idempotent(clean_clients):
    a, b = storage_clients.client(config()), storage_clients.client(config())
    assert len(clean_clients) == 1
    assert a.identity == b.identity == 'first'
    a.close(); a.close()
    clean_clients[0].close.assert_not_called()
    b.close()
    storage_clients.close_clients()
    clean_clients[0].close.assert_called_once()


def test_eviction_does_not_close_an_active_stream_or_reuse_changed_credentials(clean_clients):
    first = storage_clients.client(config())
    second = storage_clients.client(config('rotated'))
    assert first.identity == 'first' and second.identity == 'rotated'
    second.close()
    for i in range(20):
        storage_clients.client(config(str(i))).close()
    assert len(storage_clients._clients) <= storage_clients.MAX_CLIENTS
    clean_clients[0].close.assert_not_called()
    first.close()
    clean_clients[0].close.assert_called_once()
    assert sum(not x.close.called for x in clean_clients) <= storage_clients.MAX_CLIENTS


def test_shared_client_creation_and_cross_thread_release_are_serialized(clean_clients):
    barrier = Barrier(20)
    def read(_):
        value = storage_clients.client(config())
        barrier.wait(timeout=5)
        return value
    with ThreadPoolExecutor(max_workers=20) as pool:
        leases = list(pool.map(read, range(20)))
        assert len(clean_clients) == 1
        storage_clients.close_clients()
        clean_clients[0].close.assert_not_called()
        list(pool.map(lambda value: value.close(), leases))
    clean_clients[0].close.assert_called_once()


def test_cached_client_never_bypasses_current_endpoint_allowlist(monkeypatch):
    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', config()['endpoint'])
    row = {'kind':'s3','config':config()}
    storage.RawObjects(row).s3().close()
    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', '')
    with pytest.raises(HTTPException) as error:
        storage.RawObjects(row).s3()
    assert error.value.status_code == 503
