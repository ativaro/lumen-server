"""Bound Save A keeps real reader authority through a nonblocking publication fence."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import hashlib
import io
import os
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4, uuid5, NAMESPACE_URL

import psycopg
import pytest
from server import files  # MANUAL
from database import connection
from database import DataOwner
from test_auth import account
from test_desktop_app_tasks import environment as environment, queued
from test_desktop_app_scopes import app_client
from test_desktop_compose_pause import principal, wait_blocked


def native_environment(rust_server):
    """The app exchange starts the native owner early; restart it with settings chosen later."""
    import os
    fixed = ('LUMEN_DATABASE_URL', 'LUMEN_RUST_LISTEN', 'LUMEN_ORIGIN')
    current = {k: v for k, v in os.environ.items() if k.startswith('LUMEN_') and k not in fixed}
    stale = [k for k in rust_server.rust_env if k.startswith('LUMEN_') and k not in fixed and k not in current]
    if stale or any(rust_server.rust_env.get(k) != v for k, v in current.items()):
        for k in stale:
            rust_server.rust_env.pop(k)
        rust_server.rust_env.update(current)
        rust_server.rust_restart()
    return rust_server


@pytest.fixture
def source(environment, monkeypatch, tmp_path, rust_server):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    native_environment(rust_server)
    owner, user, device, native, *_ = environment
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate', 'tasks'],
                         'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = app_client(native, user, device, 'compose')
    actor = principal(client)
    env = owner, user, device, native, client, actor
    data = ('Actual bound result: Grüezi 世界\n' * 1000).encode()

    def publish(content=None):
        content = data if content is None else content
        task, _ = queued(env)
        with connection(user['id']) as db:
            task = db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *",
                              (content.decode(), task['id'])).fetchone()
            identity = files.result_artifact(db, task, content.decode())
            task = db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s RETURNING *',
                              (identity, task['id'])).fetchone()
        return task, identity

    task, identity = publish()
    with connection(user['id']) as db:
        row, bound = files._read_file(db, identity, principal(owner))
        assert bound is True
    copy = uuid5(NAMESPACE_URL, 'lumen-file-copy:' + str(user['id']) + ':' + str(identity))
    return SimpleNamespace(owner=owner, user=user, actor=actor, env=env, task=task, identity=identity,
                           row=row, data=data, copy=copy, path='/api/files/' + str(identity) + '/save',
                           publish=publish)


def wait_expired(expiry):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as db:
            if db.execute('SELECT %s::timestamptz<=clock_timestamp() expired', (expiry,)).fetchone()['expired']:
                return
        Event().wait(0.01)
    raise AssertionError('Actual PostgreSQL session expiry did not elapse')


def copy_row(source):
    with connection() as db:
        return db.execute('SELECT * FROM files WHERE id=%s', (source.copy,)).fetchone()














def flip_last_byte(store, key):
    with store.directory() as directory:
        fd = os.open(store.key(key), os.O_RDWR | os.O_NOFOLLOW, dir_fd=directory)
        try:
            os.lseek(fd, -1, os.SEEK_END)
            byte = os.read(fd, 1)
            os.lseek(fd, -1, os.SEEK_END)
            os.write(fd, bytes([byte[0] ^ 1]))
            os.fsync(fd)
        finally:
            os.close(fd)














