"""Code references and the shared collector retain published and malformed data safely."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.errors import DivisionByZero
from psycopg.types.json import Jsonb
import pytest

from server import code_project_results as results, code_project_runs as runs
from server import code_project_storage as snapshots, storage
from server.db import connection
from server.engine import cipher
from test_code_project_api import source as source
from test_code_project_runs import start, running


def marker(snapshot):
    # Only this disposable fixture schedules the real Code object for collection.
    with connection() as db:
        db.execute('INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING',
                   (snapshot['storage_target'], snapshot['object_key']))


def state(snapshot):
    with connection() as db:
        item = db.execute('SELECT * FROM storage_objects WHERE target_id=%s AND key=%s',
                          (snapshot['storage_target'], snapshot['object_key'])).fetchone()
        pending = db.execute('SELECT target_id,key FROM storage_gc WHERE target_id=%s AND key=%s',
                             (snapshot['storage_target'], snapshot['object_key'])).fetchone()
    raw_hash = None
    if item:
        with storage.RawObjects(storage.target(snapshot['storage_target'])).open(snapshot['object_key']) as raw:
            raw_hash = hashlib.file_digest(raw, 'sha256').hexdigest()
    return item, pending, raw_hash


def orphan(source):
    item = source.owner.post('/api/code-library', json={'kind': 'code', 'title': 'Private rollback fixture'}).json()
    with connection(source.user['id']) as db:
        repo = runs.initialize(db, item['id'], source.user,
                               {'orphan.txt': 'Only this private fixture writes these bytes.\n'},
                               entry_revision=item['revision'])
        db.rollback()
    return repo['snapshot']


def referenced(source, position):
    if position == 'head':
        return source.repo['snapshot'], None
    run = start(source.case)
    running(run)
    files = {'main.py': 'value = 2\n'}
    if position == 'base':
        with connection(source.user['id']) as db:
            runs.complete(db, run['task_id'], run['generation'], files)
        return run['base_snapshot'], run
    digest = hashlib.sha256(snapshots.encode(files)).hexdigest()

    def receipt(operation):
        # Synthetic setup receipt for the real private finalizer, no Exec/agent claim.
        output = 'Private GC-reference fixture: ' + operation
        return dict(operation=operation, exit_code=1, output=output,
                    output_sha256=hashlib.sha256(output.encode()).hexdigest(),
                    before_sha256=run['base_snapshot']['sha256'], after_sha256=digest,
                    duration_ms=1, profile='coding-offline-single-process/1')

    with connection(source.user['id']) as db:
        results.finalize(db, run['task_id'], run['generation'], files, receipt('diff'), receipt('test_python'))
        saved = db.execute('SELECT * FROM code_project_runs WHERE id=%s', (run['id'],)).fetchone()
        assert saved['state'] == 'failed'
        assert db.execute('SELECT snapshot FROM code_project_repos WHERE entry_id=%s',
                          (source.entry['id'],)).fetchone()['snapshot'] != saved['result_snapshot']
    return saved['result_snapshot'], saved


def replace_descriptor(source, position, run, value):
    with connection() as db:
        if position == 'head':
            db.execute('UPDATE code_project_repos SET snapshot=%s WHERE entry_id=%s',
                       (Jsonb(value), source.entry['id']))
        else:
            column = 'base_snapshot' if position == 'base' else 'result_snapshot'
            db.execute(sql.SQL('UPDATE code_project_runs SET {}=%s WHERE id=%s').format(sql.Identifier(column)),
                       (Jsonb(value), run['id']))


@pytest.mark.parametrize('position', ['head', 'base', 'result'])
@pytest.mark.parametrize('scope', ['active', 'archived', 'inactive'])
def test_committed_code_references_survive_fixture_markers(source, position, scope):
    snapshot, run = referenced(source, position)
    if scope != 'active':
        with connection() as db:
            if scope == 'inactive':
                db.execute('UPDATE users SET active=false WHERE id=%s', (source.user['id'],))
            else:
                # Construct historical archived data without opening an archive/write API.
                db.execute('UPDATE code_library SET archived=true WHERE id=%s', (source.entry['id'],))
        if scope == 'inactive':
            with connection(source.user['id']) as db:
                assert db.execute('SELECT * FROM code_project_repos').fetchall() == []
                assert db.execute('SELECT * FROM code_project_runs').fetchall() == []
    marker(snapshot)
    before = state(snapshot)
    assert before[0]['header'] is not None and before[1] and before[2]
    storage.collect_deleted()
    after = state(snapshot)
    assert after[0] == before[0], 'A fixture marker must not delete a committed Code reference'
    assert after[1] is None and after[2] == before[2]
    assert snapshots.load(snapshot)


@pytest.mark.parametrize('position', ['head', 'base', 'result'])
@pytest.mark.parametrize('field', ['size', 'sha256'])
def test_bad_nonidentity_metadata_preserves_exact_pair(source, position, field):
    snapshot, run = referenced(source, position)
    replace_descriptor(source, position, run, {**snapshot, field: {'synthetic': 'malformed'}})
    marker(snapshot)
    before = state(snapshot)
    storage.collect_deleted()
    after = state(snapshot)
    assert after[0] == before[0] and after[1] is None and after[2] == before[2]


@pytest.mark.parametrize('position', ['head', 'base', 'result'])
@pytest.mark.parametrize('damage', ['missing', 'json-null', 'array', 'scalar', 'target-null', 'key-null',
                                    'target-number', 'key-number', 'target-empty', 'key-empty',
                                    'invalid-key', 'unknown-target'])
def test_unknown_physical_identity_retains_fixture_marker(source, position, damage):
    snapshot, run = referenced(source, position)
    value = dict(snapshot)
    if damage == 'missing':
        value.pop('object_key')
    elif damage in ('json-null', 'array', 'scalar'):
        value = {'json-null': None, 'array': [], 'scalar': 'not a descriptor'}[damage]
    elif damage == 'invalid-key':
        value['object_key'] = '../not-an-internal-key'
    elif damage == 'unknown-target':
        value['storage_target'] = 'missing-physical-target'
    else:
        part, kind = damage.split('-')
        value['storage_target' if part == 'target' else 'object_key'] = {
            'null': None, 'number': 12, 'empty': ''}[kind]
    replace_descriptor(source, position, run, value)
    marker(snapshot)
    before = state(snapshot)
    storage.collect_deleted()
    assert state(snapshot) == before, 'UNKNOWN is not proof that this object is unreferenced'


def test_regular_sql_null_result_is_not_an_unknown_descriptor(source):
    run = start(source.case)
    with connection() as db:
        row = db.execute('SELECT result_snapshot IS NULL missing,jsonb_typeof(result_snapshot) kind '
                         'FROM code_project_runs WHERE id=%s', (run['id'],)).fetchone()
        assert row == dict(missing=True, kind=None)
    snapshot = orphan(source)
    marker(snapshot)
    assert state(snapshot)[0]['header'] is not None
    storage.collect_deleted()
    assert state(snapshot) == (None, None, None)
    assert snapshots.load(source.repo['snapshot']) == source.files


def test_multiple_refs_and_old_failed_history_preserve_one_physical_object(source):
    snapshot, run = referenced(source, 'result')
    with connection() as db:
        db.execute('UPDATE code_project_repos SET snapshot=%s WHERE entry_id=%s',
                   (Jsonb(snapshot), source.entry['id']))
        db.execute("UPDATE code_project_runs SET base_snapshot=%s,state='interrupted',created=now()-interval '1 year' WHERE id=%s",
                   (Jsonb(snapshot), run['id']))
    marker(snapshot)
    before = state(snapshot)
    storage.collect_deleted()
    assert state(snapshot) == (before[0], None, before[2])


def test_same_key_on_another_actual_target_is_collectable(source, monkeypatch):
    snapshot = source.repo['snapshot']
    with tempfile.TemporaryDirectory(dir=os.environ['LUMEN_TEST_SOURCE_OBJECTS']) as directory:
        root = Path(directory)
        (root / '.lumen-storage').write_text('other-code-target')
        roots = json.loads(os.environ['LUMEN_STORAGE_ROOTS'])
        roots['other-code-target'] = dict(path=str(root), marker='other-code-target')
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps(roots))
        target = str(uuid4())
        with connection() as db:
            db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) "
                       "VALUES(%s,'Other physical fixture','filesystem',%s,now(),0,0)",
                       (target, cipher().encrypt(json.dumps({'root': 'other-code-target'}).encode()).decode()))
        destination = storage.dedicated(storage.target(target))
        storage.Objects(destination).put(snapshot['object_key'], io.BytesIO(snapshots.encode(source.files)), encrypt=True)
        other = {**snapshot, 'storage_target': target}
        marker(other)
        before = state(snapshot)
        storage.collect_deleted()
        assert state(other) == (None, None, None)
        assert state(snapshot) == before


def actor(db):
    return db.execute("SELECT current_role role,current_setting('lumen.user_id',true) uid,"
                      "pg_backend_pid() pid,pg_current_xact_id()::text xid").fetchone()


@pytest.mark.parametrize('ending', ['commit', 'rollback'])
def test_marker_core_keeps_outer_commit_ownership_and_gc_exclusion(source, ending):
    snapshot = orphan(source)
    with connection() as registration:
        registration.execute('SELECT 1')
        storage._register_publication(registration, snapshot['storage_target'], snapshot['object_key'])
    with connection(source.user['id']) as db:
        before = actor(db)
        with storage._publication_lock(db, snapshot['storage_target'], snapshot['object_key']):
            assert actor(db) == before
            storage.collect_deleted()
            assert state(snapshot)[0] and state(snapshot)[1]
        assert actor(db) == before
        storage.collect_deleted()
        assert state(snapshot)[1], 'A released savepoint must not commit the outer marker lock'
        if ending == 'rollback':
            db.rollback()
    storage.collect_deleted()
    assert state(snapshot) == (None, None, None)


def test_marker_sql_failure_restores_role_uid_xid_and_releases_partial_pin(source):
    snapshot = orphan(source)
    marker(snapshot)
    with connection(source.user['id']) as db:
        before = actor(db)
        with pytest.raises(DivisionByZero):
            with storage._publication_lock(db, snapshot['storage_target'], snapshot['object_key']):
                db.execute('RESET ROLE')
                db.execute("SELECT set_config('lumen.user_id','changed-only-in-private-savepoint',true)")
                db.execute('SELECT 1/0')
        assert actor(db) == before and db.execute('SELECT 42 value').fetchone()['value'] == 42
        storage.collect_deleted()
        assert state(snapshot) == (None, None, None), 'Failed normal savepoint must release its marker pin'


def test_missing_marker_does_not_recreate_or_commit_the_borrower(source):
    from fastapi import HTTPException
    snapshot = orphan(source)
    with connection() as registration:
        registration.execute('DELETE FROM storage_gc WHERE target_id=%s AND key=%s',
                             (snapshot['storage_target'], snapshot['object_key']))
    with connection(source.user['id']) as db:
        before = actor(db)
        with pytest.raises(HTTPException) as error:
            with storage._publication_lock(db, snapshot['storage_target'], snapshot['object_key']):
                pytest.fail('Missing marker cannot permit publication')
        assert error.value.status_code == 503 and actor(db) == before
    assert state(snapshot)[0] and state(snapshot)[1] is None


@pytest.mark.parametrize('operation', ['register', 'lock'])
def test_marker_core_refuses_idle_autocommit_without_starting_transaction(source, operation):
    snapshot = orphan(source)
    with psycopg.connect(os.environ['LUMEN_DATABASE_URL'], autocommit=True) as db:
        assert db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
        with pytest.raises(RuntimeError):
            if operation == 'register':
                storage._register_publication(db, snapshot['storage_target'], snapshot['object_key'])
            else:
                with storage._publication_lock(db, snapshot['storage_target'], snapshot['object_key']):
                    pytest.fail('Idle publication cannot yield')
        assert db.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


@pytest.mark.parametrize('missing', ['file-table', 'repo-table', 'run-table', 'file-column',
                                   'head-column', 'base-column', 'result-column'])
def test_missing_schema_retains_marker_and_outer_sql_remains_usable(source, monkeypatch, missing):
    snapshot = orphan(source)
    marker(snapshot)
    with connection() as db:
        before = actor(db)
        if missing.endswith('table'):
            table = {'file-table': 'files', 'repo-table': 'code_project_repos',
                     'run-table': 'code_project_runs'}[missing]
            db.execute(sql.SQL('ALTER TABLE {} RENAME TO private_missing_table').format(sql.Identifier(table)))
        else:
            table = {'file-column': 'files', 'head-column': 'code_project_repos',
                     'base-column': 'code_project_runs', 'result-column': 'code_project_runs'}[missing]
            column = {'file-column': 'storage_key', 'head-column': 'snapshot',
                      'base-column': 'base_snapshot', 'result-column': 'result_snapshot'}[missing]
            db.execute(sql.SQL('ALTER TABLE {} RENAME COLUMN {} TO private_missing_column').format(
                sql.Identifier(table), sql.Identifier(column)))

        @contextmanager
        def borrowed():
            yield db

        with monkeypatch.context() as patch:
            patch.setattr(storage, 'connection', borrowed)
            storage.collect_deleted()
        assert actor(db) == before and db.execute('SELECT 42 value').fetchone()['value'] == 42
        assert state(snapshot)[0] and state(snapshot)[1]


def test_rls_filtered_collector_is_unknown_even_if_its_visible_reference_list_is_empty(source, monkeypatch):
    snapshot = source.repo['snapshot']
    marker(snapshot)

    def acls():
        with connection() as service:
            return service.execute("SELECT relname,relacl::text acl FROM pg_class WHERE oid IN "
                                   "('storage_gc'::regclass,'storage_targets'::regclass) ORDER BY relname").fetchall()

    original = acls()
    with connection() as db:
        try:
            # Private test grants only allow exercising a genuinely restricted collector role.
            db.execute('GRANT SELECT,UPDATE,DELETE ON storage_gc TO lumen_app')
            db.execute('GRANT SELECT ON storage_targets TO lumen_app')
            db.execute('SET LOCAL ROLE lumen_app')
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(source.foreign['id']),))
            assert db.execute('SELECT * FROM code_project_repos').fetchall() == []
            before = actor(db)

            @contextmanager
            def borrowed():
                yield db

            with monkeypatch.context() as patch:
                patch.setattr(storage, 'connection', borrowed)
                storage.collect_deleted()
            assert actor(db) == before and db.execute('SELECT 42 value').fetchone()['value'] == 42
        finally:
            db.rollback()
            assert acls() == original, 'Fixture grants must not escape the deliberate test rollback'
    assert state(snapshot)[0] and state(snapshot)[1]
