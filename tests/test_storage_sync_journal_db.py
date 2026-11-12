"""Run only against the harness's disposable PostgreSQL database."""

import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import pytest
from fastapi import HTTPException
from server import files, storage
from server.db import connection
from server.data_ownership import DataOwner, register_owner
from test_auth import account
from uuid import uuid4, uuid5, NAMESPACE_URL
from types import SimpleNamespace
import native_worker


@pytest.fixture
def result_env(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    _, user = account()
    _, other = account()
    project=uuid4()
    other['data_owner']=DataOwner(other['id'],project)
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Collision fixture')",(project,other['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(project,user['id']))
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE kind='local'")
    task = dict(id=uuid4(), data_owner=user["data_owner"], actor_id=user["id"], generation=1)
    identity = uuid5(NAMESPACE_URL, "lumen-result:" + str(task["id"]))
    return SimpleNamespace(
        user=user,
        other=other,
        task=task,
        identity=identity,
        target=storage.target(category="app_data"),
        raw=b"small synthetic result",
        root=tmp_path,
    )


def actor_state(db):
    return db.execute("SELECT current_role AS role,current_setting('lumen.user_id',true) AS actor").fetchone()


def object_state(env):
    with connection() as db:
        item = db.execute(
            "SELECT * FROM storage_objects WHERE target_id=%s AND key=%s",
            (env.target["id"], str(env.identity)),
        ).fetchone()
        marker = db.execute(
            "SELECT * FROM storage_gc WHERE target_id=%s AND key=%s", (env.target["id"], str(env.identity))
        ).fetchone()
        return item, marker


def assert_orphan(env, encrypted):
    item, marker = object_state(env)
    assert marker is not None, "Result reservation must have a committed publication journal"
    assert item["sha256"] == hashlib.sha256(env.raw).hexdigest() and item["size"] == len(env.raw)
    assert (item["header"] is not None) == encrypted
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE id=%s", (env.identity,)).fetchone()
    assert storage.capacity(env.target)["used"] > 0
    native_worker.collect_deleted()
    assert object_state(env) == (None, None)
    assert storage.capacity(env.target)["used"] == 0


def encrypted_result(env, encrypted):
    with connection() as db:
        db.execute(
            "UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s", (encrypted, env.target["id"])
        )
    env.target = storage.target(env.target["id"])


@pytest.mark.parametrize("encrypted", [False, True])
def test_result_failed_put_keeps_journal_and_crypto_reservation(result_env, monkeypatch, encrypted):
    env = result_env
    encrypted_result(env, encrypted)

    def fail(*args):
        raise HTTPException(507, "synthetic target failure after reservation")

    with connection(env.user["id"]) as db:
        before = actor_state(db)
        with monkeypatch.context() as fault:
            fault.setattr(storage.RawObjects, "put", fail)
            with pytest.raises(HTTPException) as error:
                files.result_artifact(db, env.task, env.raw.decode())
        assert error.value.status_code == 507 and actor_state(db) == before
        item, marker = object_state(env)
        assert marker is not None and item is not None
    assert_orphan(env, encrypted)


@pytest.mark.parametrize("encrypted", [False, True])
def test_result_retry_retains_reserved_header_and_budget_after_target_setting_change(
    result_env, monkeypatch, encrypted
):
    env = result_env
    encrypted_result(env, encrypted)

    def fail(*args):
        raise HTTPException(507, "synthetic initial raw failure")

    with connection(env.user["id"]) as db:
        with monkeypatch.context() as first:
            first.setattr(storage.RawObjects, "put", fail)
            with pytest.raises(HTTPException):
                files.result_artifact(db, env.task, env.raw.decode())
    reserved, marker = object_state(env)
    assert marker is not None and reserved is not None
    budget = storage.capacity(env.target)["used"]
    with connection() as db:
        db.execute(
            "UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s", (not encrypted, env.target["id"])
        )
    with connection(env.user["id"]) as db:
        assert files.result_artifact(db, env.task, env.raw.decode()) == env.identity
    assert object_state(env) == (reserved, None)
    assert storage.capacity(env.target)["used"] == budget
    with storage.Objects(env.target).open(str(env.identity)) as source:
        assert source.read() == env.raw


@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize("failure", ["python", "sql", "final_guard"])
def test_result_outer_rollback_keeps_collectable_publication(result_env, encrypted, failure):
    from psycopg.errors import DivisionByZero
    from server.desktop_app_tasks import Denied

    env = result_env
    encrypted_result(env, encrypted)
    expected = {"python": RuntimeError, "sql": DivisionByZero, "final_guard": Denied}[failure]
    with pytest.raises(expected):
        with connection(env.user["id"]) as db:
            before = actor_state(db)
            assert files.result_artifact(db, env.task, env.raw.decode()) == env.identity
            assert actor_state(db) == before
            if failure == "sql":
                db.execute("SELECT 1/0")
            if failure == "final_guard":
                raise Denied()  # Caller boundary injection, not a real revoke proof.
            raise RuntimeError("synthetic outer caller rollback")
    assert_orphan(env, encrypted)


@pytest.mark.parametrize("caller", ["actor", "owner", "owner_unset"])
def test_result_marker_locked_through_io_and_outer_commit(result_env, monkeypatch, caller):
    env = result_env
    original = storage.RawObjects.put
    observed = []

    def verify_locked():
        assert actor_state(db) == before, "Business IO must run under the actual original caller role/GUC"
        with connection() as observer:
            assert observer.execute(
                "SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s",
                (env.target["id"], str(env.identity)),
            ).fetchone()
            assert not observer.execute(
                "SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s FOR UPDATE SKIP LOCKED",
                (env.target["id"], str(env.identity)),
            ).fetchone()
            assert not observer.execute("SELECT 1 FROM files WHERE id=%s", (env.identity,)).fetchone()
        native_worker.collect_deleted()
        assert object_state(env)[0] is not None
        observed.append(True)

    def put(*args):
        original(*args)
        verify_locked()

    with connection(env.user["id"] if caller == "actor" else None) as db:
        if caller == "owner":
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(env.user["id"]),))
        before = actor_state(db)
        with monkeypatch.context() as inflight:
            inflight.setattr(storage.RawObjects, "put", put)
            files.result_artifact(db, env.task, env.raw.decode())
        assert actor_state(db) == before
        verify_locked()  # Helper returned; only the caller may make the file visible.
    assert observed == [True, True] and object_state(env)[1] is None
    with storage.Objects(env.target).open(str(env.identity)) as source:
        assert source.read() == env.raw


def test_result_refuses_idle_autocommit_publication_without_changing_role_or_actor(result_env):
    import psycopg
    from psycopg.rows import dict_row

    env = result_env
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True, row_factory=dict_row) as db:
        register_owner(db)
        db.execute("SET ROLE lumen_app")
        db.execute("SELECT set_config('lumen.user_id',%s,false)", (str(env.user["id"]),))
        before = actor_state(db)
        with pytest.raises(RuntimeError):
            files.result_artifact(db, env.task, env.raw.decode())
        assert actor_state(db) == before
    assert object_state(env) == (None, None)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE id=%s", (env.identity,)).fetchone()


@pytest.mark.parametrize("field", ["purpose", "data_owner", "author_id", "family"])
def test_result_replay_rejects_wrong_provenance_before_object_io(result_env, monkeypatch, field):
    env = result_env
    with connection(env.user["id"]) as db:
        files.result_artifact(db, env.task, env.raw.decode())
    value = {
        "purpose": "user",
        "data_owner": env.other["data_owner"],
        "author_id": env.other["id"],
        "family": uuid4(),
    }[field]
    from psycopg import sql

    with connection() as db:
        db.execute(
            sql.SQL("UPDATE files SET {}=%s WHERE id=%s").format(sql.Identifier(field)), (value, env.identity)
        )
        before = db.execute("SELECT * FROM files WHERE id=%s", (env.identity,)).fetchone()
    opened = []
    original = storage.Objects.open

    def open_object(*args):
        opened.append(True)
        return original(*args)

    with connection(env.user["id"]) as db:
        assert db.execute("SELECT 1 FROM files WHERE id=%s", (env.identity,)).fetchone(), (
            "Collision must be RLS-visible"
        )
        role = actor_state(db)
        with monkeypatch.context() as observation:
            observation.setattr(storage.Objects, "open", open_object)
            with pytest.raises((RuntimeError, HTTPException)):
                files.result_artifact(db, env.task, env.raw.decode())
        assert actor_state(db) == role
    assert opened == [] and object_state(env)[1] is None
    with connection() as db:
        assert db.execute("SELECT * FROM files WHERE id=%s", (env.identity,)).fetchone() == before


@pytest.mark.parametrize("changed", ["hash", "bytes"])
def test_result_replay_retains_hash_and_actual_content_checks(result_env, monkeypatch, changed):
    env = result_env
    with connection(env.user["id"]) as db:
        files.result_artifact(db, env.task, env.raw.decode())
    store = storage.Objects(env.target)
    if changed == "hash":
        with connection() as db:
            db.execute("UPDATE files SET sha256=%s WHERE id=%s", ("0" * 64, env.identity))
    else:
        with store.directory() as directory:
            descriptor = os.open(
                store.key(str(env.identity)), os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, dir_fd=directory
            )
            with os.fdopen(descriptor, "wb") as raw:
                raw.write(b"corrupted synthetic bytes")
    with connection() as db:
        before = db.execute("SELECT * FROM files WHERE id=%s", (env.identity,)).fetchone()
    with connection(env.user["id"]) as db, pytest.raises(RuntimeError):
        files.result_artifact(db, env.task, env.raw.decode())
    assert object_state(env)[1] is None
    with connection() as db:
        assert db.execute("SELECT * FROM files WHERE id=%s", (env.identity,)).fetchone() == before


def other_target(env, monkeypatch):
    from server.engine import cipher

    folder = env.root / "separate-target"
    folder.mkdir()
    (folder / ".lumen-storage").write_text("own-fixture")
    monkeypatch.setenv(
        "LUMEN_STORAGE_ROOTS", json.dumps({"journal-fixture": dict(path=str(folder), marker="own-fixture")})
    )
    identity = str(uuid4())
    with connection() as db:
        db.execute(
            "INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'Own target','filesystem',%s,now(),0,0)",
            (identity, cipher().encrypt(b'{"root":"journal-fixture"}').decode()),
        )
    return storage.target(identity)


@pytest.mark.parametrize("when", ["before", "during_io"])
@pytest.mark.parametrize("placement", ["other_key", "other_target"])
def test_result_id_collision_preserves_foreign_row_and_journal(result_env, monkeypatch, when, placement):
    env = result_env
    target = env.target if placement == "other_key" else other_target(env, monkeypatch)
    key = "foreign-" + uuid4().hex if placement == "other_key" else str(env.identity)
    foreign = b"other accounts original object"
    storage.Objects(target).put(key, io.BytesIO(foreign))
    snapshots = []

    def occupy():
        with connection() as writer:
            snapshots.append(
                writer.execute(
                    """INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,storage_key,purpose)
                VALUES(%s,%s,%s,'foreign.bin','application/octet-stream',%s,%s,%s,%s,%s,'user') RETURNING *""",
                    (
                        env.identity,
                        env.other["data_owner"],
                        env.other["id"],
                        len(foreign),
                        hashlib.sha256(foreign).hexdigest(),
                        uuid4(),
                        target["id"],
                        key,
                    ),
                ).fetchone()
            )

    original = storage.RawObjects.put

    def put(*args):
        original(*args)
        occupy()  # Independent writer while the real IO transaction is active.

    if when == "before":
        occupy()
    with connection(env.user["id"]) as db:
        before = actor_state(db)
        with monkeypatch.context() as concurrent:
            if when == "during_io":
                concurrent.setattr(storage.RawObjects, "put", put)
            with pytest.raises((RuntimeError, HTTPException)):
                files.result_artifact(db, env.task, env.raw.decode())
        assert actor_state(db) == before
    assert len(snapshots) == 1
    if when == "during_io":
        assert object_state(env)[1] is not None
    else:
        assert object_state(env) == (None, None)
    native_worker.collect_deleted()
    with connection() as db:
        assert db.execute("SELECT * FROM files WHERE id=%s", (env.identity,)).fetchone() == snapshots[0]
    with storage.Objects(target).open(key) as source:
        assert source.read() == foreign
    assert object_state(env) == (None, None)


def test_result_gc_wins_before_marker_lock_without_put(result_env):
    env = result_env
    intercepted = []

    class BeforeLock:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        def execute(self, query, *args, **kwargs):
            if isinstance(query, str) and "FROM storage_gc" in query and "FOR UPDATE" in query:
                native_worker.collect_deleted()
                intercepted.append(True)
            return self.db.execute(query, *args, **kwargs)

    with connection(env.user["id"]) as db:
        before = actor_state(db)
        with pytest.raises(HTTPException) as error:
            files.result_artifact(BeforeLock(db), env.task, env.raw.decode())
        assert error.value.status_code == 503 and actor_state(db) == before
    assert intercepted == [True] and object_state(env) == (None, None)


@pytest.mark.parametrize("caller", ["actor", "owner"])
def test_result_sql_failure_preserves_original_error_role_and_outer_savepoint(result_env, caller):
    from psycopg.errors import DivisionByZero

    env = result_env

    class BrokenInsert:
        def __init__(self, db):
            self.db = db

        def __getattr__(self, name):
            return getattr(self.db, name)

        def execute(self, query, *args, **kwargs):
            if isinstance(query, str) and query.lstrip().startswith("INSERT INTO files"):
                return self.db.execute("SELECT 1/0")
            return self.db.execute(query, *args, **kwargs)

    with connection(env.user["id"] if caller == "actor" else None) as db:
        if caller == "owner":
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(env.user["id"]),))
        before = actor_state(db)
        with pytest.raises(DivisionByZero):
            files.result_artifact(BrokenInsert(db), env.task, env.raw.decode())
        assert actor_state(db) == before, (
            "Borrowed outer transaction must remain usable after helper SQL rollback"
        )
    assert_orphan(env, False)


@pytest.mark.parametrize("encrypted", [False, True])
def test_result_published_replay_uses_saved_target_key_and_late_gc_binding(
    result_env, monkeypatch, encrypted
):
    env = result_env
    encrypted_result(env, encrypted)
    with connection(env.user["id"]) as db:
        files.result_artifact(db, env.task, env.raw.decode())
    alias = "verified-" + uuid4().hex
    storage.Objects(env.target).put(alias, io.BytesIO(env.raw))
    target = other_target(env, monkeypatch)
    storage.Objects(target).put(alias, io.BytesIO(b"unlinked other target"))
    with connection() as db:
        db.execute("UPDATE files SET storage_key=%s WHERE id=%s", (alias, env.identity))
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (target["id"],))
        for destination, key in [
            (env.target["id"], str(env.identity)),
            (env.target["id"], alias),
            (target["id"], alias),
        ]:
            db.execute("INSERT INTO storage_gc(target_id,key) VALUES(%s,%s)", (destination, key))
        header = db.execute(
            "SELECT header FROM storage_objects WHERE target_id=%s AND key=%s", (env.target["id"], alias)
        ).fetchone()
    opened = []
    original = storage.Objects.open

    def read(store, key):
        opened.append((store.row["id"], key))
        return original(store, key)

    def no_put(*args):
        raise AssertionError("Published replay must not create another object")

    with monkeypatch.context() as replay:
        replay.setattr(storage.Objects, "put", no_put)
        replay.setattr(storage.Objects, "open", read)
        with connection(env.user["id"]) as db:
            assert files.result_artifact(db, env.task, env.raw.decode()) == env.identity
    assert opened == [(env.target["id"], alias)]
    native_worker.collect_deleted()
    with connection() as db:
        assert not db.execute("SELECT 1 FROM storage_gc").fetchone()
        assert (
            db.execute(
                "SELECT header FROM storage_objects WHERE target_id=%s AND key=%s", (env.target["id"], alias)
            ).fetchone()
            == header
        )
        assert not db.execute("SELECT 1 FROM storage_objects WHERE target_id=%s", (target["id"],)).fetchone()
    with storage.Objects(env.target).open(alias) as source:
        assert source.read() == env.raw


@pytest.mark.parametrize("point", ["reserved", "verified"])
@pytest.mark.parametrize("encrypted", [False, True])
def test_result_sigkill_leaves_collectable_journal(result_env, encrypted, point):
    env = result_env
    encrypted_result(env, encrypted)
    task = {key: str(value) if key != "generation" else value for key, value in env.task.items()}
    script = """import json,os,signal,sys
from server import files,storage
from server.db import connection
from server.data_ownership import parse_owner
task=json.loads(sys.argv[1]);task['data_owner']=parse_owner(task['data_owner']);point=sys.argv[2]
original=storage.RawObjects.put if point=='reserved' else storage.Objects.put
def stop(*args,**kwargs):
 if point=='verified':original(*args,**kwargs)
 os.kill(os.getpid(),signal.SIGKILL)
if point=='reserved':storage.RawObjects.put=stop
else:storage.Objects.put=stop
with connection(task['actor_id']) as db:files.result_artifact(db,task,'small synthetic result')
"""
    child = subprocess.run(
        [sys.executable, "-c", script, json.dumps(task), point], capture_output=True, timeout=20
    )
    assert child.returncode == -signal.SIGKILL, child.stderr.decode()[-1000:]
    assert_orphan(env, encrypted)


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
    native_worker.collect_deleted()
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
    native_worker.collect_deleted()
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
        native_worker.collect_deleted()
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
    native_worker.collect_deleted()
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
