"""Real Coding file transports; inherited synthetic receipts are fixture setup only."""
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

import pytest
from fastapi import HTTPException
from server import files, code_project_results as coding
from server.db import connection
from server.data_ownership import DataOwner
from test_projects import collection
from test_code_project_readers import saved, credential, expiry, elapsed, publish
from test_code_project_runs import case, grant_native, wait_origin_lock


@pytest.fixture
def result(saved):
    identity = UUID(saved[2]['artifact_id'])
    with connection() as db:
        db.execute("INSERT INTO storage_classes(name,target_id) SELECT 'data',target_id FROM storage_classes WHERE name='app_data' ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id")
        row = db.execute('SELECT * FROM files WHERE id=%s', (identity,)).fetchone()
    with files.open_content(identity) as source:
        data = source.read()
    return SimpleNamespace(saved=saved, case=saved[0], identity=identity, row=row, data=data,
                           copy=uuid5(NAMESPACE_URL, 'lumen-file-copy:' + str(saved[0][1]['id']) + ':' + str(identity)),
                           save='/api/files/' + str(identity) + '/save')


def retained(result):
    with connection() as db:
        task = db.execute('SELECT * FROM tasks WHERE id=%s', (result.saved[1]['task_id'],)).fetchone()
        db.execute("""INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash)
                      VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)""",
                   (uuid4(), task['id'], task['data_owner'], result.identity, uuid4().hex, 'a'*64))
        db.execute('UPDATE tasks SET artifact_id=NULL,generation=generation+1 WHERE id=%s', (task['id'],))


@pytest.mark.parametrize('handoff', [False, True], ids=['direct', 'retained'])
def test_real_native_missing_code_never_receives_code_artifact(result, handoff):
    if handoff:
        retained(result)
    client, user, _ = credential(result.case, 'native', ['artifacts'])
    response = client.get('/bridge/artifacts/' + str(result.identity))
    assert response.status_code == 403
    assert result.data not in response.content


def copy_row(result):
    with connection() as db:
        return db.execute('SELECT * FROM files WHERE id=%s', (result.copy,)).fetchone()


@pytest.mark.parametrize('phase', ['object-read', 'copy-dto'])
def test_public_code_save_false_binding_rechecks_expiry_before_commit(result, monkeypatch, phase):
    owner, user, _ = credential(result.case, 'browser')
    with connection() as db:
        deadline = expiry(db, user, .4)
    if phase == 'object-read':
        original = files.Objects.open
        class Slow(io.BufferedIOBase):
            def __init__(self, source): self.source = source
            def readable(self): return True
            def seekable(self): return True
            def seek(self, *args): return self.source.seek(*args)
            def tell(self): return self.source.tell()
            def read(self, count=-1):
                value = self.source.read(count)
                with connection() as db: elapsed(db, deadline)
                return value
            def readinto(self, target):
                value = self.read(len(target)); target[:len(value)] = value; return len(value)
            def close(self):
                self.source.close(); super().close()
        def opened(store, key):
            source = original(store, key)
            return Slow(source) if key == str(result.identity) else source
        monkeypatch.setattr(files.Objects, 'open', opened)
    else:
        original = files.public_file
        def public(row):
            value = original(row)
            if row['id'] == result.copy:
                with connection() as db: elapsed(db, deadline)
            return value
        monkeypatch.setattr(files, 'public_file', public)
    response = owner.post(result.save, json={})
    assert response.status_code == 403
    assert copy_row(result) is None


def test_code_metadata_rechecks_after_actual_public_dto(result, monkeypatch):
    owner, user, _ = credential(result.case, 'browser')
    with connection() as db:
        deadline = expiry(db, user, .4)
    original = files.public_file
    def public(row):
        value = original(row)
        with connection() as db: elapsed(db, deadline)
        return value
    monkeypatch.setattr(files, 'public_file', public)
    assert owner.get('/api/files/' + str(result.identity)).status_code == 403


def test_code_range_enforces_its_manifest_size_before_any_bytes(result):
    client, _, _ = credential(result.case, 'native')
    with connection() as db:
        db.execute('UPDATE files SET size=%s WHERE id=%s', (coding.MAX_MANIFEST + 1, result.identity))
    response = client.get('/bridge/artifacts/' + str(result.identity), headers={'Range': 'bytes=0-31'})
    assert response.status_code == 413


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'native'])
@pytest.mark.parametrize('handoff', [False, True], ids=['direct', 'retained'])
def test_real_code_readers_keep_false_compose_binding_and_exact_ranges(result, channel, handoff):
    if handoff:
        retained(result)
    client, user, _ = credential(result.case, channel)
    if channel != 'browser':
        assert 'tasks' not in user['capabilities']
    with connection(user['id']) as db:
        proof = coding.file_access(db, result.identity, user)
        row, bound = files._read_file(db, result.identity, user, expected=proof)
        assert isinstance(proof, tuple) and proof[1] and bound is False
        assert row['mime'] == coding.MIME
        assert coding.file_access(db, result.identity, user, expected=proof) == proof
    path = ('/bridge/artifacts/' if channel == 'native' else '/api/files/') + str(result.identity)
    if channel != 'native':
        assert client.get(path).json()['id'] == str(result.identity)
        path += '/content'
    full = client.get(path)
    assert full.status_code == 200 and full.content == result.data
    assert full.headers['etag'] == '"' + hashlib.sha256(result.data).hexdigest() + '"'
    part = client.get(path, headers={'Range': 'bytes=7-39', 'If-Range': full.headers['etag']})
    assert part.status_code == 206 and part.content == result.data[7:40]
    assert client.get(path, headers={'Range': 'bytes=9999999-'}).status_code == 416
    assert client.get(path, headers={'Range': 'bytes=0-9', 'If-Range': '"different"'}).content == result.data


@pytest.mark.parametrize('handoff', [False, True], ids=['direct', 'retained'])
def test_public_code_save_uses_borrowed_protected_path_and_one_independent_copy(result, monkeypatch, handoff):
    if handoff:
        retained(result)
    owner, user, _ = credential(result.case, 'browser')
    original = files.immutable_file
    transactions = []
    def publish(*args, **kwargs):
        transactions.append(kwargs.get('transaction'))
        return original(*args, **kwargs)
    monkeypatch.setattr(files, 'immutable_file', publish)
    response = owner.post(result.save, json={})
    assert response.status_code == 200, response.text
    value = response.json()
    assert value['id'] == str(result.copy) and value['saved_from'] == str(result.identity)
    assert value['purpose'] == 'user' and value['sha256'] == hashlib.sha256(result.data).hexdigest()
    assert transactions and all(db is not None for db in transactions)
    assert owner.get('/api/files/' + value['id'] + '/content').content == result.data
    assert owner.post(result.save, json={}).json()['id'] == value['id']
    with connection(user['id']) as db:
        proof = coding.file_access(db, result.copy, {'id': user['id']})
        assert proof == ((), ())  # saved_from does not make an independent copy a Code artifact.
        assert db.execute("SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s",
                          (str(result.copy),)).fetchone()['n'] == 1


def legacy_artifact(result, data, *, audio=False):
    from server.jobs import submit, TaskRequest
    task = submit(TaskRequest(prompt='Synthetic ordinary artifact', idempotency_key=uuid4().hex), result.case[1])
    with connection(result.case[1]['id']) as db:
        identity = files.result_artifact(db, task, '' if audio else data.decode(), audio=data if audio else None)
        db.execute("UPDATE tasks SET artifact_id=%s,state='completed',result=%s WHERE id=%s",
                   (identity, '' if audio else data.decode(), task['id']))
    return task, identity


def test_non_code_audio_over_two_mib_does_not_enter_code_or_compose_path(result):
    data = b'synthetic audio bytes\n' * 155000
    assert len(data) > coding.MAX_MANIFEST
    task, identity = legacy_artifact(result, data, audio=True)
    owner, user, _ = credential(result.case, 'browser')
    with connection(user['id']) as db:
        proof = coding.file_access(db, identity, user)
        row, bound = files._read_file(db, identity, user, expected=proof)
        assert proof[0] == (task['id'],) and proof[1] == () and bound is False
    native, _, _ = credential(result.case, 'native', ['artifacts'])
    response = native.get('/bridge/artifacts/' + str(identity), headers={'Range': 'bytes=3-38'})
    assert response.status_code == 206 and response.content == data[3:39]
    response = owner.post('/api/files/' + str(identity) + '/save', json={})
    assert response.status_code == 200, response.text
    assert owner.get('/api/files/' + response.json()['id'] + '/content').content == data


@pytest.mark.parametrize('resource', ['tasks', 'files'])
@pytest.mark.parametrize('mode', ['gain', 'loss'])
def test_code_classification_change_during_real_task_wait_fails_before_new_authority(result, mode, resource):
    if mode == 'gain':
        task, identity = legacy_artifact(result, b'Ordinary before wait')
        client, _, _ = credential(result.case, 'native', ['artifacts'])
    else:
        task, identity = result.saved[1], result.identity
        client, _, _ = credential(result.case, 'native')
    task_id = task['id'] if mode == 'gain' else task['task_id']
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            if resource == 'tasks':
                blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (task_id,))
            else:
                blocker.execute('SELECT id FROM files WHERE id=%s FOR UPDATE', (identity,))
            pending = pool.submit(client.get, '/bridge/artifacts/' + str(identity))
            wait_origin_lock(blocker.info.backend_pid, pending)
            if mode == 'gain':
                blocker.execute('''INSERT INTO code_project_runs(entry_id,owner_id,task_id,generation,entry_revision,
                    repo_revision,idempotency_key,request_hash,base_snapshot,state)
                    SELECT entry_id,owner_id,%s,1,entry_revision,repo_revision,%s,request_hash,base_snapshot,'completed'
                    FROM code_project_runs WHERE id=%s''', (task['id'], uuid4().hex, result.saved[1]['id']))
            else:
                blocker.execute('DELETE FROM code_project_runs WHERE id=%s', (task['id'],))
        response = pending.result(timeout=5)
    # In gain, the actual caller lacks code: a late authority adoption would yield403, not409.
    assert response.status_code == 409, response.text


@pytest.mark.parametrize('resource', ['tasks', 'files'])
@pytest.mark.parametrize('channel', ['browser', 'mobile'])
def test_code_exact_session_expiry_during_real_domain_wait_denies(result, resource, channel):
    client, user, _ = credential(result.case, channel)
    with connection() as db:
        deadline = expiry(db, user, .6)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            if resource == 'tasks':
                blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE', (result.saved[1]['task_id'],))
            else:
                blocker.execute('SELECT id FROM files WHERE id=%s FOR UPDATE', (result.identity,))
            pending = pool.submit(client.get, '/api/files/' + str(result.identity) + '/content')
            wait_origin_lock(blocker.info.backend_pid, pending)
            observed = blocker.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            assert observed < deadline
            elapsed(blocker, deadline)
            assert not pending.done()
        response = pending.result(timeout=5)
    assert response.status_code == 403
    print({'code_file_wait': resource, 'channel': channel, 'observed': str(observed),
           'deadline': str(deadline), 'status': response.status_code})


def test_expected_unbound_token_is_concrete_and_compared_before_code_authority(result):
    task, identity = legacy_artifact(result, b'Ordinary fixture')
    _, user, _ = credential(result.case, 'native', ['artifacts'])
    with connection(user['id']) as db:
        proof = coding.file_access(db, identity, user)
        assert proof == ((task['id'],), ())
    with connection() as db:
        db.execute('''INSERT INTO code_project_runs(entry_id,owner_id,task_id,generation,entry_revision,
            repo_revision,idempotency_key,request_hash,base_snapshot,state)
            SELECT entry_id,owner_id,%s,1,entry_revision,repo_revision,%s,request_hash,base_snapshot,'completed'
            FROM code_project_runs WHERE id=%s''', (task['id'], uuid4().hex, result.saved[1]['id']))
    with connection(user['id']) as db:
        before = db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone()
        with pytest.raises(HTTPException) as denied:
            coding.file_access(db, identity, user, expected=proof)
        assert denied.value.status_code == 409
        assert db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone() == before


def test_foreign_editor_code_cookie_and_legacy_do_not_gain_file_access(case):
    owner, user, foreign, editor, entry, repo = case
    project = collection(owner)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project['id'], editor['id']))
    changed = owner.put('/api/code-library/' + entry['id'], json={
        **{key: entry[key] for key in ('kind', 'title', 'description', 'definition', 'revision')}, 'project_id': project['id']})
    assert changed.status_code == 200, changed.text
    local = owner, user, foreign, editor, changed.json(), repo
    identity = UUID(publish(local)[2]['artifact_id'])
    with connection() as db:
        row = db.execute('SELECT * FROM files WHERE id=%s', (identity,)).fetchone()
    assert owner.get('/api/files/' + str(identity)).status_code == 200
    assert foreign.get('/api/project-collections/' + project['id']).status_code == 200
    assert foreign.get('/api/files/' + str(identity)).status_code == 404
    client, _, _ = credential(local, 'code')
    assert client.get('/api/files/' + str(identity)).status_code == 403
    assert client.post('/api/files/' + str(identity) + '/save', json={}).status_code == 403
    with pytest.raises(HTTPException) as denied:
        files.file_record(identity, {'id': user['id']})
    assert denied.value.status_code == 403
    from server.resource_text import capability
    assert capability(row)['supported'] is False  # Code custom MIME remains outside Context.


def test_same_direct_and_retained_task_is_deduplicated_but_ambiguity_is_hidden(result):
    _, user, _ = credential(result.case, 'native')
    with connection() as db:
        db.execute("""INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash)
            VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)""",
            (uuid4(), result.saved[1]['task_id'], result.row['data_owner'], result.identity, uuid4().hex, 'b'*64))
    with connection(user['id']) as db:
        proof = coding.file_access(db, result.identity, user)
        assert proof[0] == (result.saved[1]['task_id'],)
        assert files._read_file(db, result.identity, user, expected=proof)[1] is False
    other, _ = legacy_artifact(result, b'Different task')
    with connection() as db:
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (result.identity, other['id']))
    with pytest.raises(HTTPException) as denied:
        files.file_record(result.identity, user)
    assert denied.value.status_code == 404


def test_code_file_versions_do_not_expand_a_family_sibling(result):
    owner, user, _ = credential(result.case, 'browser')
    sibling = files.immutable_file(uuid4(), result.row['data_owner'], {'id': user['id']},
                                   'Synthetic unrelated sibling', b'Not the Code result')
    with connection() as db:
        db.execute('UPDATE files SET family=%s,version=2 WHERE id=%s', (result.identity, sibling['id']))
    response = owner.get('/api/files/' + str(result.identity) + '/versions')
    assert response.status_code == 200
    assert [row['id'] for row in response.json()] == [str(result.identity)]


@pytest.mark.parametrize('ending', ['collision', 'event-rollback'])
def test_code_false_save_keeps_collision_and_real_publication_rollback(result, monkeypatch, ending):
    owner, user, _ = credential(result.case, 'browser')
    if ending == 'collision':
        files.immutable_file(uuid4(), result.row['data_owner'], {'id': user['id']},
                             result.row['name'], b'Existing ordinary name')
    else:
        original = files.event
        def event(db, scope, kind, payload):
            original(db, scope, kind, payload)
            if kind == 'file.created' and payload.get('id') == str(result.copy):
                raise HTTPException(503, 'Synthetic post-event failure')
        monkeypatch.setattr(files, 'event', event)
    response = owner.post(result.save, json={})
    if ending == 'collision':
        assert response.status_code == 200, response.text
        assert str(result.copy)[:8] in response.json()['name']
        assert owner.post(result.save, json={}).json()['id'] == str(result.copy)
        assert owner.get('/api/files/' + str(result.copy) + '/content').content == result.data
    else:
        assert response.status_code == 503
        assert copy_row(result) is None
        with connection() as db:
            assert db.execute("SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s",
                              (str(result.copy),)).fetchone()['n'] == 0


def test_code_save_oversized_source_is_denied_even_on_existing_copy_replay(result):
    owner, _, _ = credential(result.case, 'browser')
    assert owner.post(result.save, json={}).status_code == 200
    with connection() as db:
        db.execute('UPDATE files SET size=%s WHERE id=%s', (coding.MAX_MANIFEST + 1, result.identity))
    assert owner.post(result.save, json={}).status_code == 413
    assert copy_row(result)['size'] == len(result.data)


@pytest.mark.parametrize('suffix,query', [('/access', 'SELECT id,name FROM users'),
                                         ('/activity', 'SELECT kind,created FROM events')])
def test_code_collection_dto_expiry_is_checked_after_actual_rows(result, monkeypatch, suffix, query):
    import psycopg
    owner, user, _ = credential(result.case, 'browser')
    with connection() as db:
        deadline = expiry(db, user, .4)
    original = psycopg.Connection.execute
    def execute(db, statement, *args, **kwargs):
        cursor = original(db, statement, *args, **kwargs)
        if isinstance(statement, str) and statement.startswith(query):
            value = cursor.fetchall()
            elapsed(db, deadline)
            return SimpleNamespace(fetchall=lambda: value)
        return cursor
    monkeypatch.setattr(psycopg.Connection, 'execute', execute)
    assert owner.get('/api/files/' + str(result.identity) + suffix).status_code == 403


@pytest.mark.parametrize('kind', ['code', 'ordinary'])
def test_file_access_returns_only_exact_scope_names_on_same_actor(result, monkeypatch, kind):
    from test_auth import account
    hidden_client, hidden = account()
    _, user, _ = credential(result.case, 'browser')
    shared = result.case[3]
    project = collection(result.case[0])
    excluded = collection(hidden_client)
    identity = result.identity
    owner = result.row['data_owner']
    if kind == 'ordinary':
        owner = DataOwner(UUID(user['id']), UUID(project['id']))
        identity = files.immutable_file(uuid4(), owner, {'id': user['id']},
                                        'Synthetic ordinary metadata', b'Ordinary file')['id']
    with connection() as db:
        db.execute("UPDATE users SET name='Zulu owner' WHERE id=%s", (user['id'],))
        db.execute("UPDATE users SET name='Alpha shared' WHERE id=%s", (shared['id'],))
        db.execute("UPDATE users SET name='Excluded other scope' WHERE id=%s", (hidden['id'],))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], shared['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (excluded['id'], user['id']))
        expected = db.execute('''SELECT id,name,'manager'::text AS role FROM users WHERE id=%s
            UNION ALL SELECT u.id,u.name,m.role FROM project_collection_members m JOIN users u ON u.id=m.user_id
            WHERE m.project_id=%s ORDER BY name,id''', (owner.user_id, owner.project_id)).fetchall()
    with connection(user['id']) as db:
        original = db.execute
        original("SELECT set_config('lumen.reader_probe','keep-r4',true)")
        state = "SELECT current_role role,lumen_uid()::text actor,pg_backend_pid() pid,txid_current() xid,current_setting('lumen.reader_probe',true) probe"
        before = original(state).fetchone()
        lookups = []
        def execute(query, params=None, **kwargs):
            if isinstance(query, str) and query.startswith('SELECT id,name FROM users'):
                assert set(params[0]) == {row['id'] for row in expected}
                inside = original(state).fetchone()
                assert inside['role'] != 'lumen_app' and inside['actor'] is None
                assert inside['pid'] == before['pid'] and inside['xid'] == before['xid']
                lookups.append(inside)
            return original(query, params, **kwargs)
        monkeypatch.setattr(db, 'execute', execute)
        @contextmanager
        def borrowed(actor):
            assert str(actor) == str(user['id'])
            yield db
        monkeypatch.setattr(files, 'connection', borrowed)
        assert files.file_access(identity, user=user) == expected
        assert lookups and original(state).fetchone() == before
        print({'access_same_actor_before': before, 'name_lookup': lookups, 'after': original(state).fetchone()})


def test_file_access_name_lookup_sql_failure_restores_usable_actor(result, monkeypatch):
    from psycopg.errors import DivisionByZero
    _, user, _ = credential(result.case, 'browser')
    with connection(user['id']) as db:
        original = db.execute
        original("SELECT set_config('lumen.reader_probe','keep-r4',true)")
        state = "SELECT current_role role,lumen_uid()::text actor,pg_backend_pid() pid,txid_current() xid,current_setting('lumen.reader_probe',true) probe"
        before = original(state).fetchone()
        def execute(query, params=None, **kwargs):
            if isinstance(query, str) and query.startswith('SELECT id,name FROM users'):
                return original('SELECT 1/0')
            return original(query, params, **kwargs)
        monkeypatch.setattr(db, 'execute', execute)
        @contextmanager
        def borrowed(actor):
            assert str(actor) == str(user['id'])
            yield db
        monkeypatch.setattr(files, 'connection', borrowed)
        with pytest.raises(DivisionByZero):
            files.file_access(result.identity, user=user)
        assert original(state).fetchone() == before
        assert original('SELECT 1 AS usable').fetchone()['usable'] == 1


def test_file_access_retains_real_code_authority_and_busy_rollback_on_supplied_actor(result):
    _, user, _ = credential(result.case, 'native')
    with connection() as blocker:
        blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (user['device_id'],))
        with connection(user['id']) as db:
            db.execute("SET LOCAL statement_timeout='1s'")
            before = db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone()
            with pytest.raises(HTTPException) as denied:
                coding.file_access(db, result.identity, user)
            assert denied.value.status_code == 503
            assert db.execute('SELECT current_role role,lumen_uid()::text actor').fetchone() == before
            with connection() as observer:
                assert observer.execute('SELECT id FROM users WHERE id=%s FOR UPDATE NOWAIT', (user['id'],)).fetchone()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(user['id']) as db:
            proof = coding.file_access(db, result.identity, user)
            pending = pool.submit(grant_native, result.case[0], user['device_id'], ['artifacts'])
            wait_origin_lock(db.info.backend_pid, pending)
            assert not pending.done()
            assert coding.file_access(db, result.identity, user, expected=proof) == proof
        pending.result(timeout=5)
    with pytest.raises(HTTPException) as denied:
        files.file_record(result.identity, user)
    assert denied.value.status_code == 403


def test_code_classification_sql_error_restores_role_uid_and_usable_outer_cursor(result, monkeypatch):
    from psycopg.errors import DivisionByZero
    _, user, _ = credential(result.case, 'native')
    with connection(user['id']) as db:
        original = db.execute
        before = original('SELECT current_role role,lumen_uid()::text actor').fetchone()
        def failing(query, params=None, **kwargs):
            if isinstance(query, str) and query.startswith('SELECT id,task_id,owner_id FROM code_project_runs'):
                return original('SELECT 1/0')
            return original(query, params, **kwargs)
        monkeypatch.setattr(db, 'execute', failing)
        with pytest.raises(DivisionByZero):
            coding.file_access(db, result.identity, user)
        assert original('SELECT current_role role,lumen_uid()::text actor').fetchone() == before
        assert original('SELECT 1 AS usable').fetchone()['usable'] == 1


def test_code_output_after_actual_object_read_and_later_chunk_rechecks_grants(case, monkeypatch):
    import asyncio
    from server import code_project_runs as runs, code_project_storage as snapshots
    from test_code_project_runs import start, running
    run = start(case); running(run)
    source_files = {'main.py': 'value=2\n'}
    digest = hashlib.sha256(snapshots.encode(source_files)).hexdigest()
    def receipt(operation, code):
        output = operation + ':' + 'x' * (100 * 1024)
        return dict(operation=operation, exit_code=code, output=output,
                    output_sha256=hashlib.sha256(output.encode()).hexdigest(),
                    before_sha256=run['base_snapshot']['sha256'], after_sha256=digest,
                    duration_ms=1, profile='coding-offline-single-process/1')
    with connection(case[1]['id']) as db:
        value = coding.finalize(db, run['task_id'], run['generation'], source_files, receipt('diff', 1), receipt('test_python', 0))
    identity = UUID(value['artifact_id'])
    with files.open_content(identity) as source:
        data = source.read()
    assert 128 * 1024 < len(data) < coding.MAX_MANIFEST
    _, user, _ = credential(case, 'native')
    response = files.download(identity, user=user)
    async def consume():
        iterator = response.body_iterator
        first = await anext(iterator)
        assert first == data[:128 * 1024]
        grant_native(case[0], user['device_id'], ['artifacts'])
        with pytest.raises(HTTPException) as denied:
            await anext(iterator)
        assert denied.value.status_code == 403
        await iterator.aclose()
    asyncio.run(consume())
    assert response.background.func.__self__.closed


def test_revocation_after_real_code_object_read_denies_before_response(result, monkeypatch):
    _, user, _ = credential(result.case, 'native')
    original = files.Objects.open
    changed = False
    @contextmanager
    def opened(store, key):
        nonlocal changed
        with original(store, key) as source:
            if key != str(result.identity):
                yield source
            else:
                class Actual:
                    def read(self, count):
                        nonlocal changed
                        data = source.read(count)
                        if not changed:
                            grant_native(result.case[0], user['device_id'], ['artifacts'])
                            changed = True
                        return data
                yield Actual()
    monkeypatch.setattr(files.Objects, 'open', opened)
    with pytest.raises(HTTPException) as denied:
        files.download(result.identity, user=user)
    assert changed and denied.value.status_code == 403


def test_code_expiry_after_actual_range_response_dto_closes_source(result, monkeypatch):
    from server import file_ranges
    _, user, _ = credential(result.case, 'browser')
    with connection() as db:
        deadline = expiry(db, user, .4)
    original = file_ranges.response
    sources = []
    def response(source, *args, **kwargs):
        value = original(source, *args, **kwargs)
        assert value.status_code == 200 and value.headers['content-length'] == str(len(result.data))
        assert value.headers['etag'] == '"' + hashlib.sha256(result.data).hexdigest() + '"'
        sources.append(source)
        with connection() as db:
            elapsed(db, deadline)
        return value
    monkeypatch.setattr(file_ranges, 'response', response)
    with pytest.raises(HTTPException) as denied:
        files.download(result.identity, user=user)
    assert denied.value.status_code == 403 and sources and all(source.closed for source in sources)


def test_empty_visible_member_set_never_queries_users_and_rechecks_source(result, monkeypatch):
    _, user, _ = credential(result.case, 'browser')
    manager, manager_user = result.case[2:4]
    project = collection(manager)
    owner = DataOwner(manager_user['id'], UUID(project['id']))
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], user['id']))
    identity = files.immutable_file(uuid4(), owner, {'id': manager_user['id']},
                                    'Synthetic disappearing scope', b'Ordinary file')['id']
    with connection(user['id']) as db:
        original = db.execute
        observed = []
        def execute(query, params=None, **kwargs):
            if isinstance(query, str) and query.startswith('SELECT user_id,role FROM lumen_data_members'):
                with connection() as writer:
                    writer.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',
                                   (project['id'], user['id']))
                cursor = original(query, params, **kwargs)
                assert cursor.fetchall() == []
                observed.append('actual empty RLS set')
                return SimpleNamespace(fetchall=lambda: [])
            assert not (isinstance(query, str) and query.startswith('SELECT id,name FROM users'))
            return original(query, params, **kwargs)
        monkeypatch.setattr(db, 'execute', execute)
        @contextmanager
        def borrowed(actor):
            assert str(actor) == str(user['id'])
            yield db
        monkeypatch.setattr(files, 'connection', borrowed)
        with pytest.raises(HTTPException) as denied:
            files.file_access(identity, user=user)
        assert observed and denied.value.status_code == 404
