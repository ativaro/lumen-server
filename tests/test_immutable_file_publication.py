"""Immutable publication contracts against disposable PostgreSQL and actual local storage."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg.errors import DivisionByZero, UniqueViolation
from psycopg.pq import TransactionStatus
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from server import files, storage
from gateway_app import app
from server.db import connection
from server.data_ownership import DataOwner
from server.engine import cipher
from server.storage_crypto import encoded_size
from test_auth import account
import native_worker


@pytest.fixture
def env(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    _, other = account()
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE kind='local'")
    return SimpleNamespace(client=client, user=user, owner=user['data_owner'], other=other, root=tmp_path, identity=uuid4(),
                           raw=b'small immutable publication', target=storage.target(category='data'))


def publish(env, **kwargs):
    return files.immutable_file(env.identity, env.owner, env.user, 'Immutable.txt', env.raw,
                                'text/plain', **kwargs)


def filesystem_target(env, monkeypatch):
    identity = str(uuid4())
    root = env.root / ('volume-' + identity)
    root.mkdir()
    (root / '.lumen-storage').write_text('immutable-fixture')
    name = 'immutable-' + identity
    roots = json.loads(os.getenv('LUMEN_STORAGE_ROOTS', '{}'))
    roots[name] = dict(path=str(root), marker='immutable-fixture')
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps(roots))
    with connection() as db:
        db.execute("""INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent)
          VALUES(%s,'Dedicated fixture','filesystem',%s,clock_timestamp(),0,0)""",
          (identity, cipher().encrypt(json.dumps(dict(root=name)).encode()).decode()))
    return storage.target(identity)


@pytest.fixture
def dedicated_env(env, monkeypatch):
    local = Path('/tmp') / ('immutable-local-' + str(uuid4()))
    monkeypatch.setenv('LUMEN_DATA', str(local))
    env.target = filesystem_target(env, monkeypatch)
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (env.target['id'],))
    assert storage.dedicated(env.target) == env.target
    with storage.RawObjects(env.target).directory() as fd:
        assert os.fstat(fd).st_dev != local.stat().st_dev
    return env


def encrypt_target(env, encrypted):
    with connection() as db:
        db.execute('UPDATE storage_targets SET encryption_enabled=%s WHERE id=%s', (encrypted, env.target['id']))
    env.target = storage.target(env.target['id'])


def state(env, key=None):
    key = key or str(env.identity)
    with connection() as db:
        marker = db.execute('SELECT target_id,key FROM storage_gc WHERE target_id=%s AND key=%s',
                            (env.target['id'], key)).fetchone()
        reserved = db.execute('SELECT * FROM storage_objects WHERE target_id=%s AND key=%s',
                              (env.target['id'], key)).fetchone()
        row = db.execute('SELECT * FROM files WHERE id=%s', (env.identity,)).fetchone()
    return marker, reserved, row


def principal(db):
    return db.execute("SELECT current_role role,current_setting('lumen.user_id',true) actor,pg_current_xact_id()::text xid").fetchone()


def collect_orphan(env, encrypted):
    marker, item, row = state(env)
    assert marker == dict(target_id=env.target['id'], key=str(env.identity)), 'A failed publication needs its exact committed GC owner'
    assert row is None and item is not None
    assert item['size'] == len(env.raw) and item['sha256'] == hashlib.sha256(env.raw).hexdigest()
    assert (item['header'] is not None) == encrypted
    assert storage.capacity(env.target)['used'] == (encoded_size(len(env.raw)) if encrypted else len(env.raw))
    native_worker.collect_deleted()
    assert state(env) == (None, None, None)
    assert storage.capacity(env.target)['used'] == 0
    with pytest.raises(HTTPException) as error:
        storage.RawObjects(env.target).open(str(env.identity))
    assert error.value.status_code == 404


@pytest.mark.parametrize('encrypted', [False, True])
def test_legacy_contract_event_failure_keeps_collectable_journal(env, monkeypatch, encrypted):
    encrypt_target(env, encrypted)
    original = files.event

    def fail(*args):
        original(*args)
        raise RuntimeError('after actual file.created insert')

    monkeypatch.setattr(files, 'event', fail)
    with pytest.raises(RuntimeError, match='after actual file.created insert'):
        publish(env)
    with connection() as db:
        assert not db.execute("SELECT id FROM events WHERE kind='file.created'").fetchone()
    collect_orphan(env, encrypted)


@pytest.mark.parametrize('encrypted', [False, True])
def test_legacy_contract_raw_failure_keeps_reservation_and_journal(env, monkeypatch, encrypted):
    encrypt_target(env, encrypted)

    def fail(*args):
        raise HTTPException(507, 'synthetic raw failure after real reservation')

    monkeypatch.setattr(storage.RawObjects, 'put', fail)
    with pytest.raises(HTTPException) as error:
        publish(env)
    assert error.value.status_code == 507
    collect_orphan(env, encrypted)


@pytest.mark.parametrize('encrypted', [False, True])
@pytest.mark.parametrize('field', ['purpose', 'author_id', 'family', 'storage_target', 'storage_key', 'mime', 'size', 'sha256', 'actual_bytes'])
def test_legacy_contract_replay_verifies_provenance_reservation_and_bytes(env, monkeypatch, encrypted, field):
    encrypt_target(env, encrypted)
    original = publish(env)
    with connection() as db:
        if field == 'actual_bytes':
            (env.root / 'files' / str(env.identity)).write_bytes(b'corrupt actual bytes')
        elif field == 'storage_target':
            destination = str(uuid4())
            db.execute("INSERT INTO storage_targets(id,name,kind,reserve_bytes,reserve_percent) VALUES(%s,'Foreign target','local',0,0)", (destination,))
            db.execute('UPDATE files SET storage_target=%s WHERE id=%s', (destination, env.identity))
        else:
            values = dict(purpose='context', author_id=env.other['id'], family=uuid4(), storage_key='missing-object',
                          mime='application/x-wrong', size=len(env.raw)+1, sha256='0'*64)
            db.execute('UPDATE files SET ' + field + '=%s WHERE id=%s', (values[field], env.identity))
    before = state(env)
    calls = []

    def no_put(*args, **kwargs):
        calls.append(True)
        raise AssertionError('Invalid replay must be rejected before Put')

    monkeypatch.setattr(storage.Objects, 'put', no_put)
    with pytest.raises(HTTPException) as error:
        publish(env)
    assert error.value.status_code in (409, 503)
    assert not calls and state(env) == before
    assert state(env)[0] is None and original['family'] == env.identity


@pytest.mark.parametrize('encrypted', [False, True])
def test_legacy_contract_gc_cannot_collect_inflight_publication(env, monkeypatch, encrypted):
    encrypt_target(env, encrypted)
    original = storage.RawObjects.put
    observed = []

    def put(store, key, source):
        original(store, key, source)
        before = state(env)
        assert before[0] is not None and before[1] is not None and before[2] is None
        native_worker.collect_deleted()
        assert state(env) == before
        with storage.Objects(env.target).open(key) as existing:
            assert existing.read() == env.raw
        observed.append(True)

    monkeypatch.setattr(storage.RawObjects, 'put', put)
    row = publish(env)
    assert observed == [True] and row['id'] == env.identity
    assert state(env)[0] is None and state(env)[2] == row


def test_actual_legacy_native_context_caller_replays_without_new_options(env):
    device = env.client.post('/api/devices', json=dict(name='Synthetic native', capabilities=['tasks', 'artifacts'])).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    path = '/bridge/context-files/' + str(uuid4())
    body = dict(name='Selected', text='Legacy native context')
    first = native.post(path, json=body)
    assert first.status_code == 200 and first.json()['purpose'] == 'context'
    assert native.post(path, json=body).json()['id'] == first.json()['id']
    assert native.post(path, json={**body, 'text': 'Changed bytes'}).status_code == 409


@pytest.mark.parametrize('encrypted', [False, True])
@pytest.mark.parametrize('ending', ['commit', 'python_rollback', 'sql_rollback'])
def test_borrowed_publication_keeps_principal_xid_and_marker_until_outer_end(dedicated_env, encrypted, ending):
    env = dedicated_env
    encrypt_target(env, encrypted)
    failure = {'python_rollback': RuntimeError, 'sql_rollback': DivisionByZero}.get(ending)
    with (pytest.raises(failure) if failure else nullcontext()):
        with connection(env.user['id']) as db:
            before = principal(db)
            row = publish(env, transaction=db, purpose='task_result')
            assert row['purpose'] == 'task_result'
            assert principal(db) == before and db.info.transaction_status == TransactionStatus.INTRANS
            pending = state(env)
            assert pending[0] is not None and pending[1] is not None and pending[2] is None
            native_worker.collect_deleted()
            assert state(env) == pending
            if ending == 'python_rollback':
                raise RuntimeError('outer caller rollback')
            if ending == 'sql_rollback':
                db.execute('SELECT 1/0')
    if failure:
        collect_orphan(env, encrypted)
    else:
        assert state(env)[0] is None and state(env)[2] == row
        native_worker.collect_deleted()
        assert state(env)[2] == row


@pytest.mark.parametrize('mode', ['owner_unset', 'owner_same', 'owner_foreign', 'app_foreign', 'app_unset'])
def test_borrowed_transaction_refuses_foreign_uid_or_service_authority(env, monkeypatch, mode):
    puts = []
    monkeypatch.setattr(storage.Objects, 'put', lambda *args, **kwargs: puts.append(True))
    with connection() as db:
        db.execute('SELECT 1')
        if mode.startswith('app_'):
            db.execute('SET LOCAL ROLE lumen_app')
        if mode in ('owner_same', 'owner_foreign', 'app_foreign'):
            actor = env.user['id'] if mode == 'owner_same' else env.other['id']
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(actor),))
        before = principal(db)
        with pytest.raises(HTTPException) as error:
            publish(env, transaction=db)
        assert error.value.status_code == 403
        assert principal(db) == before
    assert not puts and state(env) == (None, None, None)


def test_idle_autocommit_borrower_is_not_started_or_committed(env):
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'], autocommit=True) as db:
        assert db.info.transaction_status == TransactionStatus.IDLE
        with pytest.raises(RuntimeError, match='aktive'):
            publish(env, transaction=db)
        assert db.info.transaction_status == TransactionStatus.IDLE
    assert state(env) == (None, None, None)


@pytest.mark.parametrize('target_encrypted,forced', [(False, False), (True, False), (False, True), (True, True)])
def test_encryption_default_and_forced_flag_have_actual_verified_bytes(env, monkeypatch, target_encrypted, forced):
    encrypt_target(env, target_encrypted)
    row = publish(env, encrypt=forced)
    encrypted = target_encrypted or forced
    item = state(env)[1]
    assert (item['header'] is not None) == encrypted
    with storage.RawObjects(env.target).open(str(env.identity)) as source:
        physical = source.read()
    assert len(physical) == (encoded_size(len(env.raw)) if encrypted else len(env.raw))
    assert (physical == env.raw) == (not encrypted)
    with storage.Objects(env.target).open(str(env.identity)) as source:
        assert source.read() == env.raw

    def no_put(*args, **kwargs):
        raise AssertionError('A valid receipt replay cannot Put or rotate its header')

    monkeypatch.setattr(storage.Objects, 'put', no_put)
    assert publish(env, encrypt=forced) == row
    assert state(env)[1] == item and state(env)[0] is None


@pytest.mark.parametrize('borrowed', [False, True])
def test_force_encryption_rejects_plain_published_receipt_without_adoption(env, monkeypatch, borrowed):
    publish(env)
    before = state(env)
    encrypt_target(env, True)
    puts = []
    monkeypatch.setattr(storage.Objects, 'put', lambda *args, **kwargs: puts.append(True))
    with connection(env.user['id']) as db:
        caller = principal(db)
        with pytest.raises(HTTPException) as error:
            publish(env, encrypt=True, **({'transaction': db} if borrowed else {}))
        assert error.value.status_code == 409 and principal(db) == caller
    assert not puts and state(env) == before


def test_force_encryption_rejects_existing_plain_unpublished_reservation(env):
    storage.Objects(env.target).put(str(env.identity), io.BytesIO(env.raw))
    assert state(env)[1]['header'] is None and state(env)[2] is None
    with connection(env.user['id']) as db:
        before = principal(db)
        with pytest.raises(HTTPException) as error:
            publish(env, transaction=db, encrypt=True)
        assert error.value.status_code == 409 and principal(db) == before
    collect_orphan(env, False)


@pytest.mark.parametrize('field', ['sha256', 'size', 'header', 'absent'])
def test_replay_rejects_corrupt_encrypted_reservation_without_io_mutation(env, monkeypatch, field):
    publish(env, encrypt=True)
    with connection() as db:
        if field == 'absent':
            db.execute('DELETE FROM storage_objects WHERE target_id=%s AND key=%s', (env.target['id'], str(env.identity)))
        else:
            value = {'sha256': '0'*64, 'size': len(env.raw)+1, 'header': b'wrong encrypted header'}[field]
            db.execute('UPDATE storage_objects SET '+field+'=%s WHERE target_id=%s AND key=%s',
                       (value, env.target['id'], str(env.identity)))
    before = state(env)

    def no_put(*args, **kwargs):
        raise AssertionError('Invalid encrypted replay must not Put')

    monkeypatch.setattr(storage.Objects, 'put', no_put)
    with pytest.raises(HTTPException) as error:
        publish(env, encrypt=True)
    assert error.value.status_code in (409, 503) and state(env) == before


@pytest.mark.parametrize('encrypted', [False, True])
def test_valid_replay_keeps_saved_target_key_header_despite_new_class(env, monkeypatch, encrypted):
    row = publish(env, encrypt=encrypted)
    alternate = 'saved-' + str(env.identity)
    storage.Objects(env.target).put(alternate, io.BytesIO(env.raw), encrypt=encrypted)
    replacement = str(uuid4())
    with connection() as db:
        db.execute('UPDATE files SET storage_key=%s WHERE id=%s', (alternate, env.identity))
        db.execute('INSERT INTO storage_gc(target_id,key) VALUES(%s,%s)', (env.target['id'], str(env.identity)))
        db.execute("INSERT INTO storage_targets(id,name,kind,reserve_bytes,reserve_percent) VALUES(%s,'Replacement','local',0,0)", (replacement,))
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'", (replacement,))
    native_worker.collect_deleted()
    before = state(env, alternate)
    assert before[0] is None and before[1] is not None and state(env)[1] is None

    def no_put(*args, **kwargs):
        raise AssertionError('Valid replay must retain saved placement')

    monkeypatch.setattr(storage.Objects, 'put', no_put)
    replay = publish(env, encrypt=encrypted)
    assert replay['storage_target'] == row['storage_target'] and replay['storage_key'] == alternate
    assert state(env, alternate) == before


@pytest.mark.parametrize('encrypted', [False, True])
def test_borrowed_sql_event_failure_preserves_outer_transaction_and_collectable_reservation(env, monkeypatch, encrypted):
    encrypt_target(env, encrypted)

    def sql_failure(db, *args):
        db.execute('SELECT 1/0')

    monkeypatch.setattr(files, 'event', sql_failure)
    with connection(env.user['id']) as db:
        before = principal(db)
        with pytest.raises(DivisionByZero):
            publish(env, transaction=db)
        assert principal(db) == before and db.execute('SELECT 1 healthy').fetchone()['healthy'] == 1
    collect_orphan(env, encrypted)


def wait_blocked(blocker, future):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as observer:
            row = observer.execute('SELECT query FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))',
                                   (blocker,)).fetchone()
            if row:
                return row['query']
        if future.done():
            break
        Event().wait(0.01)
    raise AssertionError('Expected actual PostgreSQL lock wait was not observed')


@pytest.mark.parametrize('encrypted', [False, True])
def test_marker_remains_locked_during_real_caller_wait_then_outer_rollback(env, encrypted):
    encrypt_target(env, encrypted)
    entered = Event()
    barrier = 99286001

    def caller():
        with connection(env.user['id']) as db:
            before = principal(db)
            publish(env, transaction=db)
            assert principal(db) == before
            entered.set()
            db.execute('SELECT pg_advisory_xact_lock(%s)', (barrier,))
            assert principal(db) == before
            raise RuntimeError('outer rollback after actual SQL wait')

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as writer:
            writer.execute('SELECT pg_advisory_xact_lock(%s)', (barrier,))
            execution = pool.submit(caller)
            assert entered.wait(5)
            assert 'pg_advisory_xact_lock' in wait_blocked(writer.info.backend_pid, execution)
            pending = state(env)
            assert pending[0] is not None and pending[1] is not None and pending[2] is None
            native_worker.collect_deleted()
            assert state(env) == pending and not execution.done()
        with pytest.raises(RuntimeError, match='outer rollback after actual SQL wait'):
            execution.result(timeout=5)
    collect_orphan(env, encrypted)


def project_editor(env):
    project=uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Publication project')", (project,env.other['id']))
        db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'editor')", (project,env.user['id']))
    env.owner=DataOwner(env.other['id'],project)


@pytest.mark.parametrize('change', ['project_membership', 'active_user'])
def test_actual_acl_share_locks_remain_until_borrowed_caller_commit(env, change):
    if change == 'project_membership':project_editor(env)
    def revoke():
        with connection() as writer:
            if change == 'project_membership':
                writer.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s",
                               (env.owner.project_id, env.user['id']))
            else:
                writer.execute('UPDATE users SET active=false WHERE id=%s', (env.user['id'],))

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(env.user['id']) as db:
            before = principal(db)
            row = publish(env, transaction=db)
            attempt = pool.submit(revoke)
            query = wait_blocked(db.info.backend_pid, attempt)
            assert ('UPDATE project_collection_members' if change == 'project_membership' else 'UPDATE users') in query
            assert not attempt.done() and principal(db) == before
            assert state(env)[2] is None
        attempt.result(timeout=5)
    assert state(env)[2] == row and state(env)[0] is None


@pytest.mark.parametrize('change', ['project_membership', 'active_user'])
def test_acl_revocation_winning_before_locked_recheck_refuses_io_and_restores_caller(env, monkeypatch, change):
    if change == 'project_membership':project_editor(env)
    puts = []
    monkeypatch.setattr(storage.Objects, 'put', lambda *args, **kwargs: puts.append(True))

    def caller():
        with connection(env.user['id']) as db:
            before = principal(db)
            with pytest.raises(HTTPException) as error:
                publish(env, transaction=db)
            assert error.value.status_code == 403 and principal(db) == before

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as writer:
            if change == 'project_membership':
                writer.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s",
                               (env.owner.project_id, env.user['id']))
            else:
                writer.execute('UPDATE users SET active=false WHERE id=%s', (env.user['id'],))
            attempt = pool.submit(caller)
            assert 'lumen_lock_data_owner' in wait_blocked(writer.info.backend_pid, attempt)
            assert not puts
        attempt.result(timeout=5)
    assert not puts and state(env) == (None, None, None)


def test_gc_winning_before_publication_lock_refuses_put_without_changing_caller(env, monkeypatch):
    puts = []
    monkeypatch.setattr(storage.Objects, 'put', lambda *args, **kwargs: puts.append(True))

    class Race:
        def __init__(self, db):
            self.db = db
            self.collected = False

        def __getattr__(self, name):
            return getattr(self.db, name)

        def execute(self, query, args=()):
            if isinstance(query, str) and query.startswith('SELECT 1 FROM storage_gc') and 'FOR UPDATE' in query and not self.collected:
                self.collected = True
                native_worker.collect_deleted()
            return self.db.execute(query, args)

    with connection(env.user['id']) as db:
        before = principal(db)
        race = Race(db)
        with pytest.raises(HTTPException) as error:
            publish(env, transaction=race)
        assert error.value.status_code == 503 and race.collected
        assert principal(db) == before
    assert not puts and state(env) == (None, None, None)


@pytest.mark.parametrize('encrypted', [False, True])
@pytest.mark.parametrize('when', ['before', 'during_io'])
def test_global_id_collision_preserves_foreign_row_bytes_and_cleanup_owner(env, monkeypatch, encrypted, when):
    encrypt_target(env, encrypted)
    foreign_key, foreign_body = 'foreign-'+str(env.identity), b'foreign publication remains unchanged'
    storage.Objects(env.target).put(foreign_key, io.BytesIO(foreign_body))

    def occupy():
        with connection() as db:
            return db.execute("""INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,storage_key)
              VALUES(%s,%s,%s,'Foreign.txt','text/plain',%s,%s,%s,%s,%s) RETURNING *""",
              (env.identity, env.other['data_owner'], env.other['id'], len(foreign_body), hashlib.sha256(foreign_body).hexdigest(),
               uuid4(), env.target['id'], foreign_key)).fetchone()

    original, collision = storage.RawObjects.put, []
    if when == 'before':
        collision.append(occupy())

    def put(*args):
        original(*args)
        collision.append(occupy())

    monkeypatch.setattr(storage.RawObjects, 'put', put)
    with connection(env.user['id']) as db:
        before = principal(db)
        with pytest.raises(HTTPException if when == 'before' else UniqueViolation) as error:
            publish(env, transaction=db)
        if when == 'before':
            assert error.value.status_code == 409
        assert principal(db) == before
    marker, item, row = state(env)
    assert row == collision[0]
    if when == 'before':
        assert marker is None and item is None
    else:
        assert marker == dict(target_id=env.target['id'], key=str(env.identity)) and item is not None
        assert item['sha256'] == hashlib.sha256(env.raw).hexdigest() and (item['header'] is not None) == encrypted
    with storage.Objects(env.target).open(foreign_key) as source:
        assert source.read() == foreign_body
    native_worker.collect_deleted()
    assert state(env) == (None, None, collision[0])
    with storage.Objects(env.target).open(foreign_key) as source:
        assert source.read() == foreign_body
    assert storage.capacity(env.target)['used'] == (encoded_size(len(foreign_body)) if encrypted else len(foreign_body))


@pytest.mark.parametrize('alteration', ['suppress', 'foreign_family'])
def test_unexpected_insert_return_never_clears_journal_or_rolls_back_caller(env, alteration):
    with connection() as db:
        body = 'RETURN NULL;' if alteration == 'suppress' else "NEW.family='"+str(uuid4())+"'::uuid; RETURN NEW;"
        db.execute('CREATE FUNCTION immutable_test_insert() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN '+body+' END $$')
        db.execute('CREATE TRIGGER immutable_test_insert BEFORE INSERT ON files FOR EACH ROW EXECUTE FUNCTION immutable_test_insert()')
    with connection(env.user['id']) as db:
        before = principal(db)
        with pytest.raises(HTTPException) as error:
            publish(env, transaction=db)
        assert error.value.status_code == 409 and principal(db) == before
    collect_orphan(env, False)


@pytest.mark.parametrize('invalid', ['local', 'unchecked', 'same_device', 'missing_marker', 'missing_class'])
def test_followup_contract_task_result_checks_dedicated_before_journal_or_put(env, monkeypatch, invalid):
    if invalid not in ('local', 'missing_class'):
        env.target = filesystem_target(env, monkeypatch)
    with connection() as db:
        if invalid == 'missing_class':
            db.execute("DELETE FROM storage_classes WHERE name='app_data'")
        else:
            db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (env.target['id'],))
        if invalid == 'unchecked':
            db.execute('UPDATE storage_targets SET checked_at=NULL WHERE id=%s', (env.target['id'],))
    if invalid == 'same_device':
        with storage.RawObjects(env.target).directory() as fd:
            assert os.fstat(fd).st_dev == env.root.stat().st_dev
    if invalid == 'missing_marker':
        roots = storage.roots()
        (Path(roots[env.target['config']['root']]['path']) / '.lumen-storage').unlink()
    puts, writes = [], []
    original_put, original_raw = storage.Objects.put, storage.RawObjects.put

    def put(*args, **kwargs):
        puts.append(True)
        return original_put(*args, **kwargs)

    def raw(*args):
        writes.append(True)
        return original_raw(*args)

    monkeypatch.setattr(storage.Objects, 'put', put)
    monkeypatch.setattr(storage.RawObjects, 'put', raw)
    with pytest.raises(HTTPException) as error:
        publish(env, purpose='task_result', encrypt=True)
    assert error.value.status_code in (409, 503)
    assert not puts and not writes, 'Invalid task_result destination must fail before any object Put'
    assert state(env) == (None, None, None)


@pytest.mark.parametrize('layer', ['objects', 'immutable'])
@pytest.mark.parametrize('raw_present', [False, True])
def test_followup_contract_force_plain_reservation_never_reads_or_writes_plain_raw(env, monkeypatch, layer, raw_present):
    key = str(env.identity)
    store = storage.Objects(env.target)
    store.put(key, io.BytesIO(env.raw))
    if not raw_present:
        storage.RawObjects(env.target).delete(key)
    reserved = state(env)[1]
    budget = storage.capacity(env.target)['used']
    writes, reads = [], []
    original_raw, original_open = storage.RawObjects.put, storage.RawObjects.open

    def raw(*args):
        writes.append(True)
        return original_raw(*args)

    def opened(*args):
        reads.append(True)
        return original_open(*args)

    monkeypatch.setattr(storage.RawObjects, 'put', raw)
    monkeypatch.setattr(storage.RawObjects, 'open', opened)
    status = None
    try:
        if layer == 'objects':
            store.put(key, io.BytesIO(env.raw), encrypt=True)
        else:
            publish(env, encrypt=True)
    except HTTPException as error:
        status = error.status_code
    assert not writes, 'Forced retry of a plain reservation must not create even a transient plaintext object'
    assert not reads, 'Plain reservation must be rejected under the existing lock before replay/open'
    assert status == 409
    marker, item, row = state(env)
    assert row is None and item == reserved and item['header'] is None
    assert storage.capacity(env.target)['used'] == budget
    physical = env.root / 'files' / key
    assert physical.exists() == raw_present
    if raw_present:
        assert physical.read_bytes() == env.raw
    if layer == 'immutable':
        assert marker == dict(target_id=env.target['id'], key=key)
        collect_orphan(env, False)
    else:
        assert marker is None


@pytest.mark.parametrize('raw_present', [False, True])
def test_followup_contract_encrypted_retry_keeps_encoding_header_and_budget(env, monkeypatch, raw_present):
    key = str(env.identity)
    store = storage.Objects(env.target)
    store.put(key, io.BytesIO(env.raw), encrypt=True)
    reserved = state(env)[1]
    budget = storage.capacity(env.target)['used']
    if not raw_present:
        storage.RawObjects(env.target).delete(key)
    writes = []
    original = storage.RawObjects.put

    def raw(*args):
        writes.append(True)
        return original(*args)

    monkeypatch.setattr(storage.RawObjects, 'put', raw)
    store.put(key, io.BytesIO(env.raw), encrypt=True)
    assert len(writes) == (0 if raw_present else 1)
    assert state(env)[1] == reserved and reserved['header'] is not None
    assert storage.capacity(env.target)['used'] == budget
    assert (env.root / 'files' / key).read_bytes().startswith(b'LUMOBJ01')
    with store.open(key) as source:
        assert source.read() == env.raw


@pytest.mark.parametrize('encrypted', [False, True])
def test_followup_contract_dedicated_saved_target_survives_invalid_current_class(dedicated_env, encrypted):
    env = dedicated_env
    row = publish(env, purpose='task_result', encrypt=encrypted)
    before = state(env)
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id='local-data' WHERE name='app_data'")
    assert publish(env, purpose='task_result', encrypt=encrypted) == row
    assert state(env) == before


@pytest.mark.parametrize('invalid', ['unchecked', 'missing_marker'])
def test_followup_contract_replay_rechecks_saved_target_even_when_new_class_is_valid(dedicated_env, monkeypatch, invalid):
    env = dedicated_env
    publish(env, purpose='task_result', encrypt=True)
    replacement = filesystem_target(env, monkeypatch)
    assert storage.dedicated(replacement) == replacement
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (replacement['id'],))
        if invalid == 'unchecked':
            db.execute('UPDATE storage_targets SET checked_at=NULL WHERE id=%s', (env.target['id'],))
    if invalid == 'missing_marker':
        root = Path(storage.roots()[env.target['config']['root']]['path'])
        (root / '.lumen-storage').unlink()
    before = state(env)
    opens = []
    original = storage.Objects.open

    def opened(*args):
        opens.append(True)
        return original(*args)

    monkeypatch.setattr(storage.Objects, 'open', opened)
    status = None
    try:
        publish(env, purpose='task_result', encrypt=True)
    except HTTPException as error:
        status = error.status_code
    assert not opens, 'Saved task_result destination must pass dedicated validation before object open'
    assert status in (409, 503) and state(env) == before


def test_followup_contract_replay_refuses_legacy_local_task_result_without_open(env, monkeypatch):
    publish(env, purpose='context', encrypt=True)
    with connection() as db:
        db.execute("UPDATE files SET purpose='task_result' WHERE id=%s", (env.identity,))
    before = state(env)
    opens = []
    original = storage.Objects.open

    def opened(*args):
        opens.append(True)
        return original(*args)

    monkeypatch.setattr(storage.Objects, 'open', opened)
    status = None
    try:
        publish(env, purpose='task_result', encrypt=True)
    except HTTPException as error:
        status = error.status_code
    assert not opens and status == 409
    assert state(env) == before
