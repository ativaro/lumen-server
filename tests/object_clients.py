"""Bounded S3 connections; active streams survive cache eviction."""
import atexit
import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock

MAX_CLIENTS = 8
_lock = Lock()
_clients = OrderedDict()


@dataclass
class _Entry:
    client: object
    readers: int = 0
    cached: bool = True


class _Lease:
    def __init__(self, entry):
        self._entry = entry

    def __getattr__(self, name):
        if self._entry is None:
            raise ValueError('S3 connection is closed')
        return getattr(self._entry.client, name)

    def close(self):
        with _lock:
            entry, self._entry = self._entry, None
            if entry is not None:
                entry.readers -= 1
                if not entry.cached and not entry.readers:
                    entry.client.close()


def _create(config):
    import boto3.session
    from botocore.config import Config

    return boto3.session.Session().client(
        's3', endpoint_url=config['endpoint'], region_name=config['region'],
        aws_access_key_id=config['access_key'], aws_secret_access_key=config['secret_key'],
        config=Config(connect_timeout=5, read_timeout=30, retries={'max_attempts': 2},
                      s3={'addressing_style': 'path'}, request_checksum_calculation='when_required'),
    )


def client(config):
    key = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).digest()
    with _lock:
        entry = _clients.pop(key, None)
        if entry is None:
            # Boto3 sessions are not thread-safe; construct once under the lock.
            entry = _Entry(_create(config))
        entry.readers += 1
        _clients[key] = entry
        while len(_clients) > MAX_CLIENTS:
            _, retired = _clients.popitem(last=False)
            retired.cached = False
            if not retired.readers:
                retired.client.close()
        return _Lease(entry)


def close_clients():
    with _lock:
        for entry in _clients.values():
            entry.cached = False
            if not entry.readers:
                entry.client.close()
        _clients.clear()


atexit.register(close_clients)
