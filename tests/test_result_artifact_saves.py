"""Bound Save A keeps real reader authority through a nonblocking publication fence."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import hashlib
import io
import os
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4, uuid5, NAMESPACE_URL

import psycopg
import pytest
from server import files, task_control
from server import storage
from server.db import connection
from server.data_ownership import DataOwner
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


def test_bound_save_creates_one_independent_exact_copy(source):
    saved = source.owner.post(source.path, json={})
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row['id'] == str(source.copy) and row['purpose'] == 'user'
    assert row['saved_from'] == str(source.identity) and row['author_id'] == str(source.user['id'])
    assert row['sha256'] == hashlib.sha256(source.data).hexdigest() and row['size'] == len(source.data)
    assert source.owner.get('/api/files/' + row['id'] + '/content').content == source.data
    assert source.owner.post(source.path, json={}).json()['id'] == row['id']
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s",
                          (str(source.copy),)).fetchone()['n'] == 1


def test_source_io_does_not_hold_reader_and_logout_precedes_publication(source, monkeypatch):
    original = files.Objects.open
    entered, release = Event(), Event()

    class Slow(io.BufferedIOBase):
        def __init__(self, value): self.value = value
        def readable(self): return True
        def seekable(self): return True
        def read(self, count=-1):
            entered.set()
            assert release.wait(4)
            return self.value.read(count)
        def readinto(self, buffer):
            data = self.read(len(buffer))
            buffer[:len(data)] = data
            return len(data)
        def seek(self, *args): return self.value.seek(*args)
        def tell(self): return self.value.tell()
        def close(self):
            self.value.close()
            super().close()

    opened = []

    def opening(store, key):
        result = original(store, key)
        if key == str(source.identity):
            result = Slow(result)
            opened.append(result)
        return result

    monkeypatch.setattr(files.Objects, 'open', opening)
    with ThreadPoolExecutor(max_workers=1) as pool:
        saving = pool.submit(source.owner.post, source.path, json={})
        try:
            assert entered.wait(3)
            source.owner.post('/api/auth/logout').raise_for_status()
        finally:
            release.set()
        response = saving.result(timeout=6)
    assert response.status_code == 403, response.text
    assert copy_row(source) is None and opened and all(value.closed for value in opened)


def test_real_cookie_expiry_after_target_put_rolls_back_file_and_event(source, monkeypatch):
    original = files.Objects.put
    entered, release = Event(), Event()
    with connection() as db:
        expiry = db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' "
                            'WHERE csrf=%s RETURNING expires',
                            (source.owner.headers['X-Lumen-CSRF'],)).fetchone()['expires']

    def putting(store, key, data, **kwargs):
        result = original(store, key, data, **kwargs)
        if key == str(source.copy):
            entered.set()
            assert release.wait(4)
        return result

    monkeypatch.setattr(files.Objects, 'put', putting)
    with ThreadPoolExecutor(max_workers=1) as pool:
        saving = pool.submit(source.owner.post, source.path, json={})
        try:
            assert entered.wait(3)
            wait_expired(expiry)
        finally:
            release.set()
        response = saving.result(timeout=6)
    assert response.status_code == 403, response.text
    assert copy_row(source) is None
    with connection() as db:
        assert db.execute("SELECT 1 FROM events WHERE payload->>'id'=%s", (str(source.copy),)).fetchone() is None
        assert db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (str(source.copy),)).fetchone()


@pytest.mark.parametrize('field', ['purpose', 'author_id', 'saved_from'])
def test_wrong_copy_identity_is_409_without_reput(source, monkeypatch, field):
    source.owner.post(source.path, json={}).raise_for_status()
    if field == 'author_id':
        _, other = account()
        value = other['id']
    else:
        value = 'context' if field == 'purpose' else None
    with connection() as db:
        db.execute(psycopg.sql.SQL('UPDATE files SET {}=%s WHERE id=%s').format(psycopg.sql.Identifier(field)),
                   (value, source.copy))
    before = copy_row(source)
    monkeypatch.setattr(files.Objects, 'put', lambda *a, **kw: pytest.fail('Wrong ID must never be re-published'))
    response = source.owner.post(source.path, json={})
    assert response.status_code == 409, response.text
    assert copy_row(source) == before


def rerun(source, task):
    return task_control.rerun(task['id'], task_control.Rerun(revision=task['revision'], request_id=uuid4()),
                              source.actor)


def test_original_rerun_source_task_precedes_save_quota(source, monkeypatch):
    original_execute, original_open = psycopg.Connection.execute, files.Objects.open
    reading, read_release, controlled, control_release = Event(), Event(), Event(), Event()
    controller = []

    class BufferedSource(io.BufferedIOBase):
        def __init__(self, value): self.value = value
        def readable(self): return True
        def seekable(self): return True
        def seek(self, *args): return self.value.seek(*args)
        def tell(self): return self.value.tell()
        def read(self, count=-1):
            value = self.value.read(count)
            reading.set()
            assert read_release.wait(10)
            return value
        def readinto(self, buffer):
            value = self.read(len(buffer))
            buffer[:len(value)] = value
            return len(value)
        def close(self):
            self.value.close()
            super().close()

    def opening(store, key):
        result = original_open(store, key)
        return BufferedSource(result) if key == str(source.identity) else result

    def executing(db, query, *args, **kwargs):
        result = original_execute(db, query, *args, **kwargs)
        if query == 'SELECT * FROM tasks WHERE id=%s FOR UPDATE' and args[0] == (source.task['id'],):
            controller.append(db.info.backend_pid)
            controlled.set()
            assert control_release.wait(10)
        return result

    monkeypatch.setattr(files.Objects, 'open', opening)
    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    with ThreadPoolExecutor(max_workers=2) as pool:
        saving = pool.submit(source.owner.post, source.path, json={})
        try:
            assert reading.wait(3)
            controlling = pool.submit(rerun, source, source.task)
            assert controlled.wait(3)
            read_release.set()
            wait_blocked(controller[0], saving)
            with connection() as probe:
                free = probe.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok',
                                     (str(DataOwner(source.user['id'])),)).fetchone()['ok']
                if not free:
                    # End a rejected quota-first implementation before releasing the real controller.
                    probe.execute('SELECT pg_cancel_backend(pid) FROM pg_stat_activity '
                                  'WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))',
                                  (controller[0],))
                assert free, 'Save held the event/quota key while waiting for the real rerun SourceTask'
        finally:
            read_release.set()
            control_release.set()
        result = controlling.result(timeout=8)
        response = saving.result(timeout=8)
    assert result['rerun_of'] == source.task['id'] and result['id'] != source.task['id']
    assert response.status_code == 200, response.text
    assert copy_row(source)['sha256'] == hashlib.sha256(source.data).hexdigest()


def test_actual_rerun_event_owner_makes_save_busy_and_rollback_releases_source(source, monkeypatch):
    other, _ = source.publish()
    original = psycopg.Connection.execute
    held, release = Event(), Event()
    controller = []

    def executing(db, query, *args, **kwargs):
        result = original(db, query, *args, **kwargs)
        if query == 'SELECT * FROM tasks WHERE id=%s FOR UPDATE' and args[0] == (other['id'],):
            controller.append(db.info.backend_pid)
        if (controller and db.info.backend_pid == controller[0] and isinstance(query, str)
                and query.startswith('SELECT pg_advisory_xact_lock(hashtextextended(')
                and args[0] == (str(DataOwner(source.user['id'])),)):
            held.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    with ThreadPoolExecutor(max_workers=2) as pool:
        controlling = pool.submit(rerun, source, other)
        try:
            assert held.wait(4), 'The actual rerun→submit→event must own the quota key'
            saving = pool.submit(source.owner.post, source.path, json={})
            blocked = False
            try:
                response = saving.result(timeout=2)
            except FutureTimeout:
                wait_blocked(controller[0], saving)
                blocked = True
            if not blocked:
                assert response.status_code == 503, response.text
                assert copy_row(source) is None
                with connection() as probe:
                    probe.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE NOWAIT', (source.task['id'],))
                    probe.execute('SELECT id FROM files WHERE id=%s FOR UPDATE NOWAIT', (source.identity,))
        finally:
            release.set()
        result = controlling.result(timeout=8)
        saving.result(timeout=8)
    assert result['rerun_of'] == other['id']
    assert not blocked, 'Save waited on the actual rerun event key instead of Busy503+rollback'
    retry = source.owner.post(source.path, json={})
    assert retry.status_code == 200, retry.text
    assert retry.json()['id'] == str(source.copy)


def pause_source(source, monkeypatch):
    original = files.Objects.open
    entered, release = Event(), Event()

    class Paused(io.BufferedIOBase):
        def __init__(self, value): self.value = value
        def readable(self): return True
        def seekable(self): return True
        def seek(self, *args): return self.value.seek(*args)
        def tell(self): return self.value.tell()
        def read(self, count=-1):
            data = self.value.read(count)
            entered.set()
            assert release.wait(5)
            return data
        def readinto(self, buffer):
            data = self.read(len(buffer))
            buffer[:len(data)] = data
            return len(data)
        def close(self):
            self.value.close()
            super().close()

    def opening(store, key):
        value = original(store, key)
        return Paused(value) if key == str(source.identity) else value

    monkeypatch.setattr(files.Objects, 'open', opening)
    return entered, release


@pytest.mark.parametrize('change', ['name', 'storage_key', 'revision', 'proof'])
def test_source_snapshot_and_bound_identity_are_fresh_after_actual_io(source, monkeypatch, change):
    entered, release = pause_source(source, monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        saving = pool.submit(source.owner.post, source.path, json={})
        try:
            assert entered.wait(3)
            with connection() as db:
                if change == 'name':
                    db.execute("UPDATE files SET name='Changed source name.md' WHERE id=%s", (source.identity,))
                elif change == 'revision':
                    db.execute('UPDATE files SET revision=revision+1 WHERE id=%s', (source.identity,))
                elif change == 'proof':
                    db.execute('DELETE FROM desktop_app_tasks WHERE task_id=%s', (source.task['id'],))
                else:
                    key = 'relocated-' + str(source.identity)
                    files.Objects(files.storage_target(source.row['storage_target'])).put(key, io.BytesIO(source.data))
                    db.execute('UPDATE files SET storage_key=%s WHERE id=%s', (key, source.identity))
        finally:
            release.set()
        response = saving.result(timeout=7)
    assert response.status_code == 409, response.text
    assert copy_row(source) is None


@pytest.mark.parametrize('table', ['tasks', 'files'])
def test_actual_source_row_wait_rechecks_cookie_before_any_object_read(source, monkeypatch, table):
    with connection() as db:
        expiry = db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' "
                            'WHERE csrf=%s RETURNING expires',
                            (source.owner.headers['X-Lumen-CSRF'],)).fetchone()['expires']
    monkeypatch.setattr(files.Objects, 'open', lambda *a, **kw: pytest.fail('Expired reader cannot open objects'))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute(psycopg.sql.SQL('SELECT id FROM {} WHERE id=%s FOR UPDATE').format(
                psycopg.sql.Identifier(table)), (source.task['id'] if table == 'tasks' else source.identity,))
            saving = pool.submit(source.owner.post, source.path, json={})
            wait_blocked(blocker.info.backend_pid, saving)
            wait_expired(expiry)
        response = saving.result(timeout=6)
    assert response.status_code == 403, response.text
    assert copy_row(source) is None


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


def test_source_last_byte_is_verified_and_never_replaced_with_task_text(source):
    store = files.Objects(files.storage_target(source.row['storage_target']))
    flip_last_byte(store, source.row['storage_key'] or str(source.identity))
    response = source.owner.post(source.path, json={})
    assert response.status_code in (409, 503), response.text
    assert copy_row(source) is None


def test_actual_target_last_byte_is_verified_before_metadata_commit(source, monkeypatch):
    original = storage.RawObjects.put

    def putting(store, key, data):
        result = original(store, key, data)
        if key == str(source.copy):
            flip_last_byte(store, key)
        return result

    monkeypatch.setattr(storage.RawObjects, 'put', putting)
    response = source.owner.post(source.path, json={})
    assert response.status_code in (409, 503), response.text
    assert copy_row(source) is None
    with connection() as db:
        assert db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (str(source.copy),)).fetchone()


def test_wrong_actual_target_reservation_is_409_not_overwritten(source):
    store = files.Objects(files.storage_target(category='data'))
    store.put(str(source.copy), io.BytesIO(b'Conflicting reserved bytes'))
    response = source.owner.post(source.path, json={})
    assert response.status_code == 409, response.text
    assert copy_row(source) is None
    with store.open(str(source.copy)) as content:
        assert content.read() == b'Conflicting reserved bytes'


def test_bound_save_never_spools_and_borrows_exact_actor_tx(source, monkeypatch):
    original_publish, original_guard, original_execute = files.immutable_file, files._consumer_file, psycopg.Connection.execute
    guards, publications, attempts, reads = [], [], [], []
    original_open = files.Objects.open

    class Bounded(io.BufferedIOBase):
        def __init__(self, value): self.value = value
        def readable(self): return True
        def seekable(self): return True
        def seek(self, *args): return self.value.seek(*args)
        def tell(self): return self.value.tell()
        def read(self, count=-1):
            assert 0 < count <= 2 * 1024**2 + 1, 'Original source reads must be strictly bounded'
            return self.value.read(count)
        def readinto(self, buffer):
            data = self.read(len(buffer))
            buffer[:len(data)] = data
            return len(data)
        def close(self):
            self.value.close()
            super().close()

    def state(db):
        return original_execute(db, "SELECT pg_backend_pid() pid,txid_current() tx,current_role role,"
                                "lumen_uid()::text actor,current_setting('lumen.user_id',true) guc").fetchone()

    def guarding(db, identity, user, **kwargs):
        before = state(db)
        result = original_guard(db, identity, user, **kwargs)
        assert state(db) == before
        guards.append(before)
        return result

    def publishing(*args, **kwargs):
        db = kwargs.get('transaction')
        if db is None:
            publications.append(None)
            return original_publish(*args, **kwargs)
        before = state(db)
        result = original_publish(*args, **kwargs)
        assert state(db) == before
        publications.append(before)
        return result

    def executing(db, query, *args, **kwargs):
        if (isinstance(query, str) and query.startswith('SELECT pg_try_advisory_xact_lock(')
                and args[0] == (str(DataOwner(source.user['id'])),)):
            attempts.append(state(db))
        return original_execute(db, query, *args, **kwargs)

    def opening(store, key):
        value = original_open(store, key)
        if key == str(source.identity):
            reads.append(True)
            assert not guards, 'Original source IO must finish before the final reader fence'
            return Bounded(value)
        return value

    monkeypatch.setattr(files, '_consumer_file', guarding)
    monkeypatch.setattr(files, 'immutable_file', publishing)
    monkeypatch.setattr(psycopg.Connection, 'execute', executing)
    monkeypatch.setattr(files.Objects, 'open', opening)
    monkeypatch.setattr(files.tempfile, 'TemporaryFile', lambda *a, **kw: pytest.fail('Bound Save cannot spool'))
    response = source.owner.post(source.path, json={})
    assert response.status_code == 200, response.text
    assert guards and publications and len(attempts) == 1 and len(reads) == 1
    assert all(publications), 'Publication must borrow the guarded actor transaction'
    assert len({(s['pid'], s['tx']) for s in guards + publications + attempts}) == 1
    assert all(s['role'] == 'lumen_app' and s['actor'] == s['guc'] == str(source.user['id'])
               for s in guards + publications + attempts)


@pytest.mark.parametrize('change', ['edited', 'moved', 'trash', 'versioned'])
def test_saved_user_copy_keeps_its_state_without_source_io_or_reput(source, monkeypatch, change):
    saved = source.owner.post(source.path, json={}).json()
    if change == 'versioned':
        replacement = source.owner.post('/api/files', data={'replaces': saved['id'], 'expected_revision': 1},
                                        files={'file': (saved['name'], b'User authored later version', saved['mime'])})
        assert replacement.status_code == 200, replacement.text
        assert replacement.json()['family'] == saved['id'] and replacement.json()['version'] == 2
    else:
        folder = None
        if change == 'moved':
            created = source.owner.post('/api/file-folders', json={'name': 'User selected folder'})
            assert created.status_code == 200, created.text
            folder = created.json()['id']
        updated = source.owner.patch('/api/files/' + saved['id'], json={
            'name': 'User name.md' if change == 'edited' else saved['name'], 'revision': 1,
            'folder_id': folder, 'trashed': change == 'trash',
        })
        assert updated.status_code == 200, updated.text
    before = copy_row(source)
    monkeypatch.setattr(files.Objects, 'open', lambda *a, **kw: pytest.fail('Existing user copy must not reread source'))
    monkeypatch.setattr(files.Objects, 'put', lambda *a, **kw: pytest.fail('Existing user copy must not be republished'))
    response = source.owner.post(source.path, json={})
    assert response.status_code == 200, response.text
    assert response.json()['id'] == saved['id']
    for key in ('name', 'revision', 'version', 'current', 'trashed', 'folder_id', 'storage_target', 'sha256'):
        expected = str(before[key]) if key == 'folder_id' and before[key] else before[key]
        assert response.json()[key] == expected
    assert copy_row(source) == before


def test_saved_copy_get_is_independent_but_source_post_remains_source_first(source):
    saved = source.owner.post(source.path, json={}).json()
    with connection() as db:
        db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (source.task['id'],))
    assert source.owner.post(source.path, json={}).status_code == 403
    own = source.owner.get('/api/files/' + saved['id'] + '/content')
    assert own.status_code == 200 and own.content == source.data
    assert copy_row(source)['id'] == source.copy


def test_only_actual_name_constraint_uses_saved_suffix_and_rewinds(source, monkeypatch):
    actor = principal(source.owner)
    files.immutable_file(uuid4(), DataOwner(source.user['id']), actor, source.row['name'], b'Keep existing user file')
    original = files.immutable_file
    attempts = []

    def publishing(*args, **kwargs):
        attempts.append(args[3])
        return original(*args, **kwargs)

    monkeypatch.setattr(files, 'immutable_file', publishing)
    response = source.owner.post(source.path, json={})
    assert response.status_code == 200, response.text
    assert len(attempts) == 2 and attempts[0] == source.row['name']
    assert response.json()['name'].endswith(' · ' + str(source.copy)[:8] + Path(source.row['name']).suffix)
    assert source.owner.get('/api/files/' + str(source.copy) + '/content').content == source.data


def test_non_name_unique_violation_is_409_without_suffix_attempt(source, monkeypatch):
    actor = principal(source.owner)
    blocker = files.immutable_file(uuid4(), DataOwner(source.user['id']), actor, 'Other family record', b'Keep record')
    with connection() as db:
        db.execute('UPDATE files SET family=%s WHERE id=%s', (source.copy, blocker['id']))
    original = files.immutable_file
    attempts = []

    def publishing(*args, **kwargs):
        attempts.append(args[3])
        return original(*args, **kwargs)

    monkeypatch.setattr(files, 'immutable_file', publishing)
    response = source.owner.post(source.path, json={})
    assert response.status_code == 409, response.text
    assert attempts == [source.row['name']]
    assert copy_row(source) is None


def test_exact_two_mib_bound_result_uses_the_existing_contract_boundary(source):
    data = b'B' * (2 * 1024**2)
    _, identity = source.publish(data)
    response = source.owner.post('/api/files/' + str(identity) + '/save', json={})
    assert response.status_code == 200, response.text
    assert response.json()['size'] == len(data) and response.json()['sha256'] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize('kind', ['context', 'legacy-audio'])
def test_large_unbound_app_files_keep_previous_save_without_new_size_limit(source, kind):
    data = b'Legacy opaque payload\n' * 110000
    assert len(data) > 2 * 1024**2
    actor = principal(source.owner)
    if kind == 'context':
        identity = files.immutable_file(uuid4(), DataOwner(source.user['id']), actor, 'Large app context', data,
                                        purpose='context')['id']
    else:
        from server.jobs import submit, TaskRequest
        task = submit(TaskRequest(prompt='Legacy audio', idempotency_key=str(uuid4())), actor)
        with connection(source.user['id']) as db:
            identity = files.result_artifact(db, task, 'Legacy audio', audio=data)
            db.execute("UPDATE tasks SET state='completed',result='Legacy audio',artifact_id=%s WHERE id=%s",
                       (identity, task['id']))
    with connection(source.user['id']) as db:
        assert files._read_file(db, identity, actor)[1] is False
    response = source.owner.post('/api/files/' + str(identity) + '/save', json={})
    assert response.status_code == 200, response.text
    assert response.json()['size'] == len(data) and response.json()['sha256'] == hashlib.sha256(data).hexdigest()
    assert response.json()['mime'] == ('audio/wav' if kind == 'legacy-audio' else 'application/octet-stream')


@pytest.mark.parametrize('check', ['existing', 'new_size'])
def test_successful_trylock_keeps_both_real_quota_checks(source, monkeypatch, check):
    with connection() as db:
        current = db.execute('SELECT sum(size) n FROM files WHERE data_owner=%s',
                             (DataOwner(source.user['id']),)).fetchone()['n']
    monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES', str(0 if check == 'existing' else current))
    monkeypatch.setattr(files.Objects, 'put', lambda *a, **kw: pytest.fail('Quota denial precedes any target put'))
    response = source.owner.post(source.path, json={})
    assert response.status_code == 413, response.text
    assert copy_row(source) is None


def test_parallel_public_saves_allow_busy_then_explicit_copy_replay(source, monkeypatch):
    original = files.Objects.put
    entered, release = Event(), Event()
    puts = []

    def putting(store, key, data, **kwargs):
        value = original(store, key, data, **kwargs)
        if key == str(source.copy):
            puts.append(key)
            entered.set()
            assert release.wait(7)
        return value

    monkeypatch.setattr(files.Objects, 'put', putting)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(source.owner.post, source.path, json={})
        try:
            assert entered.wait(3)
            second = pool.submit(source.owner.post, source.path, json={})
            response = second.result(timeout=3)
            assert response.status_code == 503, response.text
        finally:
            release.set()
        saved = first.result(timeout=7)
    assert saved.status_code == 200, saved.text
    assert puts == [str(source.copy)]
    retry = source.owner.post(source.path, json={})
    assert retry.status_code == 200 and retry.json()['id'] == saved.json()['id']
    assert puts == [str(source.copy)]
