"""Issued identities and actual encrypted source heads; no public writer fixture."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from server import code_project_runs as runs, code_project_storage as snapshots, storage
from server.db import connection
from server.engine import cipher
from test_auth import account
from fastapi import HTTPException
from test_code_project_readers import credential, elapsed, expiry
from test_code_project_runs import grant_native, wait_origin_lock


@pytest.fixture
def source(isolated_database, monkeypatch, request):
    owner, user = account()
    other, foreign = account()
    root = Path(tempfile.mkdtemp(dir=os.environ['LUMEN_TEST_SOURCE_OBJECTS']))
    try:
        (root / '.lumen-storage').write_text('source-api-fixture')
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps({'source-api': {
            'path': str(root), 'marker': 'source-api-fixture'}}))
        target = str(uuid4())
        with connection() as db:
            db.execute("""INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent)
                VALUES(%s,'Synthetic source API','filesystem',%s,clock_timestamp(),0,0)""",
                (target, cipher().encrypt(json.dumps({'root': 'source-api'}).encode()).decode()))
            db.execute("INSERT INTO storage_classes VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (target,))
        destination = storage.dedicated(storage.target(target))
        assert root.stat().st_dev != Path(os.environ['LUMEN_DATA']).stat().st_dev
        entry = owner.post('/api/code-library', json={
            'kind': 'code', 'title': 'Synthetic source head', 'definition': {'prompt': 'Read the source.'}}).json()
        files = getattr(request, 'param', {'main.py': 'value = 1\n', 'grüße.txt': 'Eigene Quellen\n'})
        # Existing private initialize is fixture setup, not an end-user writer claim.
        with connection(user['id']) as db:
            repo = runs.initialize(db, entry['id'], user, files, entry_revision=entry['revision'])
        with connection() as db:
            reservation = db.execute('SELECT header FROM storage_objects WHERE target_id=%s AND key=%s',
                                     (target, repo['snapshot']['object_key'])).fetchone()
        assert reservation['header'] is not None
        with storage.RawObjects(destination).open(repo['snapshot']['object_key']) as raw:
            assert raw.read() != snapshots.encode(files)
        yield SimpleNamespace(case=(owner, user, other, foreign, entry, repo), owner=owner,
                              user=user, foreign=foreign, entry=entry, repo=repo, files=files)
    finally:
        shutil.rmtree(root)


def url(source, channel='browser'):
    prefix = '/bridge' if channel == 'native' else '/api'
    return prefix + '/code-library/' + source.entry['id'] + '/sources?entry_revision=' + str(source.entry['revision'])


def counts():
    with connection() as db:
        return {name: db.execute('SELECT count(*) AS n FROM ' + name).fetchone()['n']
                for name in ('code_project_repos', 'code_project_runs', 'tasks', 'outbox', 'events', 'proposals',
                             'storage_objects', 'storage_gc')}


@pytest.mark.parametrize('channel', ['browser', 'code', 'mobile', 'native'])
def test_actual_issued_code_only_reader_receives_exact_encrypted_head(source, channel):
    client, user, _ = credential(source.case, channel, ['code'])
    if channel != 'browser':
        assert 'code' in user['capabilities'] and not {'tasks', 'artifacts'} & set(user['capabilities'])
    if channel == 'native':
        assert 'csrf' not in user and 'device_kind' not in user
    if channel == 'code':
        assert user['desktop_app'] == 'code' and user['device_kind'] == 'desktop' and user['csrf']
    before = counts()
    response = client.get(url(source, channel))
    assert response.status_code == 200, response.text
    assert response.json() == dict(entry_id=source.entry['id'], entry_revision=source.entry['revision'],
                                   repo_revision=source.repo['revision'], files=source.files,
                                   sha256=hashlib.sha256(snapshots.encode(source.files)).hexdigest())
    assert response.headers['cache-control'] == 'no-store'
    assert counts() == before
    if channel == 'native':
        assert client.get(url(source)).status_code == 401  # No API Bearer fallback.


def bind_project(source, role):
    manager = source.owner if role == 'owner' else source.case[2]
    response = manager.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Synthetic source scope'})
    assert response.status_code == 200, response.text
    value = response.json()
    if role != 'owner':
        response = manager.put('/api/project-collections/' + value['id'] + '/members', json={
            'revision': value['revision'], 'email': source.user['email'], 'role': role})
        assert response.status_code == 200, response.text
    body = {k: source.entry[k] for k in ('kind', 'title', 'description', 'definition', 'project_id', 'revision')}
    response = source.owner.put('/api/code-library/' + source.entry['id'], json={**body, 'project_id': value['id']})
    assert response.status_code == 200, response.text
    source.entry = response.json()
    return manager, value['id']


@pytest.mark.parametrize('channel', ['browser', 'code', 'mobile', 'native'])
@pytest.mark.parametrize('role', ['owner', 'manager', 'editor', 'reader'])
def test_project_owner_without_member_and_actual_reader_keep_source_read_policy(source, channel, role):
    _, identity = bind_project(source, role)
    with connection() as db:
        member = db.execute('SELECT role FROM project_collection_members WHERE project_id=%s AND user_id=%s',
                            (identity, source.user['id'])).fetchone()
        assert member is None if role == 'owner' else member['role'] == role
    client, user, _ = credential(source.case, channel, ['code'])
    response = client.get(url(source, channel))
    assert response.status_code == 200, response.text
    assert response.json()['files'] == source.files
    if channel != 'browser':
        assert not {'tasks', 'artifacts'} & set(user['capabilities'])


@pytest.mark.parametrize('source', [{}], indirect=True)
def test_initialized_empty_head_is_distinct_from_missing_repo(source):
    assert source.owner.get(url(source)).json()['files'] == {}
    entry = source.owner.post('/api/code-library', json={
        'kind': 'code', 'title': 'Uninitialized', 'definition': {}}).json()
    before = counts()
    response = source.owner.get('/api/code-library/' + entry['id'] + '/sources?entry_revision=' + str(entry['revision']))
    assert response.status_code == 409 and counts() == before


@pytest.mark.parametrize('channel', ['browser', 'code', 'mobile', 'native'])
def test_foreign_owner_stays_hidden_even_when_project_manager(source, channel):
    bind_project(source, 'reader')
    owner, user, other, foreign, entry, repo = source.case
    foreign_case = (other, foreign, owner, user, entry, repo)
    client, _, _ = credential(foreign_case, channel, ['code'])
    response = client.get(url(source, channel))
    assert response.status_code == 404 and 'Eigene Quellen' not in response.text


@pytest.mark.parametrize('channel', ['code', 'mobile', 'native'])
def test_actual_code_grant_withdrawal_and_closed_routes_stay_closed(source, channel):
    client, user, _ = credential(source.case, channel, ['code'])
    before = counts()
    assert client.post(url(source, channel).split('?')[0], json={
        'entry_revision': source.entry['revision'], 'files': {'new.py': 'not allowed'}}).status_code == 403
    if channel != 'native':
        assert client.post('/api/code-library/' + source.entry['id'] + '/runs', json={
            'input': 'No new execution grant', 'idempotency_key': uuid4().hex}).status_code == 403
    grant_native(source.owner, user['device_id'], [])
    assert client.get(url(source, channel)).status_code == 403
    assert counts() == before


def test_query_does_not_accept_actor_or_storage_selection_and_get_needs_no_mutation_header(source):
    assert source.owner.get(url(source) + '&owner_id=' + str(source.foreign['id'])).status_code == 422
    assert source.owner.get(url(source).replace('entry_revision=1', 'entry_revision=0')).status_code == 422
    assert source.owner.get(url(source).replace('entry_revision=1', 'entry_revision=2')).status_code == 409
    source.owner.headers.pop('X-Lumen-CSRF')
    assert source.owner.get(url(source)).status_code == 200


@pytest.mark.parametrize('channel', ['browser', 'code', 'mobile'])
def test_expired_exact_session_cannot_be_replaced_by_another_live_session(source, channel):
    from server.identity import new_session
    client, user, _ = credential(source.case, channel, ['code'])
    with connection() as db:
        new_session(db, user['id'])
        expiry(db, user, -1)
    assert client.get(url(source, channel)).status_code in (401, 403)


@pytest.mark.parametrize('channel', ['code', 'native'])
def test_failed_result_does_not_replace_source_head_or_need_artifacts(source, channel):
    from server import code_project_results as results
    from test_code_project_runs import start, running
    run = start(source.case)
    running(run)
    files = {'main.py': 'changed but failing\n'}
    digest = hashlib.sha256(snapshots.encode(files)).hexdigest()
    def receipt(operation):
        output = 'Synthetic failing-source fixture: ' + operation
        return dict(operation=operation, exit_code=1, output=output,
                    output_sha256=hashlib.sha256(output.encode()).hexdigest(),
                    before_sha256=run['base_snapshot']['sha256'], after_sha256=digest,
                    duration_ms=1, profile='coding-offline-single-process/1')
    with connection(source.user['id']) as db:
        result = results.finalize(db, run['task_id'], run['generation'], files,
                                  receipt('diff'), receipt('test_python'))
        assert result['manifest']['state'] == 'failed'
        saved = db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (run['id'],)).fetchone()
    assert snapshots.load(saved['result_snapshot']) == files
    client, _, _ = credential(source.case, channel, ['code'])
    response = client.get(url(source, channel))
    assert response.status_code == 200 and response.json()['files'] == source.files
    assert response.json()['repo_revision'] == 1


@pytest.mark.parametrize('stage', ['object-read', 'response-dto'])
def test_actual_source_io_and_serialized_response_expiry_denies_output(source, monkeypatch, stage):
    from server import code_project_api as api
    client, user, _ = credential(source.case, 'browser')
    with connection() as db:
        deadline = expiry(db, user, .5)
    actual = api.load if stage == 'object-read' else api.JSONResponse
    observed = []
    def after(*args, **kwargs):
        value = actual(*args, **kwargs)
        with connection() as db:
            elapsed(db, deadline)
        observed.append(True)
        return value
    monkeypatch.setattr(api, 'load' if stage == 'object-read' else 'JSONResponse', after)
    response = client.get(url(source))
    assert observed and response.status_code == 403
    assert 'Eigene Quellen' not in response.text


@pytest.mark.parametrize('channel', ['code', 'mobile', 'native'])
def test_actual_read_finishes_without_authority_locks_then_revocation_denies_phase_b(source, monkeypatch, channel):
    from server import code_project_api as api
    client, user, _ = credential(source.case, channel, ['code'])
    actual = api.load
    observed = []
    def after(snapshot):
        value = actual(snapshot)
        # A real writer can commit here; no source actor or authority transaction spans I/O.
        grant_native(source.owner, user['device_id'], [])
        observed.append(True)
        return value
    monkeypatch.setattr(api, 'load', after)
    response = client.get(url(source, channel))
    assert observed and response.status_code == 403 and 'Eigene Quellen' not in response.text


@pytest.mark.parametrize('table', ['project', 'member', 'entry', 'repo'])
def test_actual_domain_wait_expiry_denies_before_object_read(source, monkeypatch, table):
    from server import code_project_api as api
    project_id = bind_project(source, 'reader')[1] if table in ('project', 'member') else None
    client, user, _ = credential(source.case, 'browser')
    original = api.load
    reads = []
    def load(snapshot):
        reads.append(True)
        return original(snapshot)
    monkeypatch.setattr(api, 'load', load)
    with connection() as db:
        deadline = expiry(db, user, .8)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            if table == 'project':
                blocker.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE', (project_id,))
            elif table == 'member':
                blocker.execute('SELECT user_id FROM project_collection_members WHERE project_id=%s AND user_id=%s FOR UPDATE',
                                (project_id, user['id']))
            else:
                blocker.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE' if table == 'entry' else
                                'SELECT entry_id FROM code_project_repos WHERE entry_id=%s FOR UPDATE',
                                (source.entry['id'],))
            pending = pool.submit(client.get, url(source))
            wait_origin_lock(blocker.info.backend_pid, pending)
            observed = blocker.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            assert observed < deadline
            elapsed(blocker, deadline)
            assert not reads and not pending.done()
        response = pending.result(timeout=5)
    assert response.status_code == 403 and not reads
    print({'actual_source_wait': table, 'observed': str(observed), 'deadline': str(deadline)})


@pytest.mark.parametrize('when', ['entry-wait', 'object-io'])
def test_changed_project_is_compared_before_new_project_pin(source, monkeypatch, when):
    from server import code_project_api as api
    new_project = source.owner.post('/api/project-collections', json={
        'id': str(uuid4()), 'title': 'Not adopted after the wait'}).json()['id']
    client, _, _ = credential(source.case, 'native', ['code'])
    actual = api.load
    def changed(snapshot):
        value = actual(snapshot)
        with connection() as db:
            db.execute('UPDATE code_library SET project_id=%s WHERE id=%s', (new_project, source.entry['id']))
        return value
    if when == 'object-io':
        monkeypatch.setattr(api, 'load', changed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as unavailable_new_scope:
            # FK KEY SHARE remains possible; adopting a new Source SHARE pin would block.
            unavailable_new_scope.execute('SELECT id FROM project_collections WHERE id=%s FOR NO KEY UPDATE', (new_project,))
            if when == 'entry-wait':
                with connection() as blocker:
                    blocker.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE', (source.entry['id'],))
                    pending = pool.submit(client.get, url(source, 'native'))
                    wait_origin_lock(blocker.info.backend_pid, pending)
                    blocker.execute('UPDATE code_library SET project_id=%s WHERE id=%s', (new_project, source.entry['id']))
            else:
                pending = pool.submit(client.get, url(source, 'native'))
            response = pending.result(timeout=3)
    assert response.status_code == 409 and 'Eigene Quellen' not in response.text


@pytest.mark.parametrize('change', ['revision', 'snapshot'])
def test_original_repo_head_changes_after_real_io_deny_without_adopting_new_head(source, monkeypatch, change):
    from server import code_project_api as api
    from psycopg.types.json import Jsonb
    actual = api.load
    def changed(snapshot):
        value = actual(snapshot)
        with connection() as db:
            if change == 'revision':
                db.execute('UPDATE code_project_repos SET revision=revision+1 WHERE entry_id=%s', (source.entry['id'],))
            else:
                db.execute('SELECT 1')
                with snapshots.store(db, source.entry['id'], {'different.py': 'Different actual bytes\n'}) as different:
                    db.execute('UPDATE code_project_repos SET snapshot=%s WHERE entry_id=%s',
                               (Jsonb(different), source.entry['id']))
        return value
    monkeypatch.setattr(api, 'load', changed)
    response = source.owner.get(url(source))
    assert response.status_code == 409 and 'Eigene Quellen' not in response.text


def actor_state(db):
    return db.execute("SELECT current_role role,lumen_uid()::text actor,pg_backend_pid() pid,"
                      "txid_current() xid,current_setting('lumen.source_probe',true) probe").fetchone()


def test_supplied_actor_busy_releases_partial_pins_and_preserves_usable_cursor(source):
    from server import code_project_api as api
    _, user, _ = credential(source.case, 'native', ['code'])
    with connection() as blocker:
        blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (user['device_id'],))
        with connection(user['id']) as db:
            db.execute("SELECT set_config('lumen.source_probe','keep-source',true)")
            before = actor_state(db)
            with pytest.raises(HTTPException) as denied:
                api._head(db, UUID(source.entry['id']), source.entry['revision'], user)
            assert denied.value.status_code == 503 and actor_state(db) == before
            with connection() as observer:
                assert observer.execute('SELECT id FROM users WHERE id=%s FOR UPDATE NOWAIT', (user['id'],)).fetchone()
            assert db.execute('SELECT 1 AS usable').fetchone()['usable'] == 1


def test_actual_scope_sql_error_restores_same_actor_and_releases_positive_scope_pins(source, monkeypatch):
    from psycopg.errors import DivisionByZero
    from server import code_project_api as api
    _, project_id = bind_project(source, 'reader')
    _, user, _ = credential(source.case, 'browser')
    with connection(user['id']) as db:
        db.execute("SELECT set_config('lumen.source_probe','keep-source',true)")
        before = actor_state(db)
        actual = db.execute
        def execute(query, params=None, **kwargs):
            if isinstance(query, str) and query.startswith('SELECT user_id FROM project_collection_members'):
                return actual('SELECT 1/0')
            return actual(query, params, **kwargs)
        monkeypatch.setattr(db, 'execute', execute)
        with pytest.raises(DivisionByZero):
            api._head(db, UUID(source.entry['id']), source.entry['revision'], user)
        assert actor_state(db) == before
        assert actual('SELECT 1 AS usable').fetchone()['usable'] == 1
        with connection() as observer:
            assert observer.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE NOWAIT', (project_id,)).fetchone()
            assert observer.execute('SELECT id FROM users WHERE id=%s FOR UPDATE NOWAIT', (user['id'],)).fetchone()
        print({'sql_rollback_before': before, 'after': actor_state(db)})


@pytest.mark.parametrize('failure', ['missing', 'corrupt', 'oversized'])
def test_real_unavailable_corrupt_or_oversized_source_never_outputs_partial_files(source, failure):
    from psycopg.types.json import Jsonb
    snapshot = source.repo['snapshot']
    if failure == 'oversized':
        with connection() as db:
            db.execute('UPDATE code_project_repos SET snapshot=%s WHERE entry_id=%s',
                       (Jsonb({**snapshot, 'size': snapshots.MAX_TOTAL + 1}), source.entry['id']))
    else:
        raw = storage.RawObjects(storage.target(snapshot['storage_target']))
        if failure == 'missing':
            raw.delete(snapshot['object_key'])
        else:
            # Actual owned ciphertext corruption, bypassing the immutable writer on purpose.
            with raw.directory() as directory:
                fd = os.open(raw.key(snapshot['object_key']), os.O_RDWR | os.O_NOFOLLOW, dir_fd=directory)
                with os.fdopen(fd, 'r+b') as value:
                    value.seek(-1, os.SEEK_END)
                    last = value.read(1)
                    value.seek(-1, os.SEEK_END)
                    value.write(bytes([last[0] ^ 1]))
                    value.flush()
                    os.fsync(value.fileno())
    response = source.owner.get(url(source))
    assert response.status_code in (404, 409, 413, 503), response.text
    assert 'Eigene Quellen' not in response.text


def test_saved_source_placement_does_not_follow_a_changed_default_class(source):
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=(SELECT id FROM storage_targets WHERE kind='local' LIMIT 1) WHERE name='app_data'")
    response = source.owner.get(url(source))
    assert response.status_code == 200 and response.json()['files'] == source.files


def test_missing_accepted_schema_fails_closed_with_controlled_unavailability(source):
    with connection() as db:
        db.execute('DROP TABLE code_project_repos CASCADE')
    response = source.owner.get(url(source))
    assert response.status_code == 503 and 'Eigene Quellen' not in response.text


def test_legal_project_writer_waits_for_reader_then_later_source_access_is_revoked(source, monkeypatch):
    from server import code_project_api as api
    manager, project_id = bind_project(source, 'reader')
    revision = manager.get('/api/project-collections/' + project_id).json()['project']['revision']
    actual_connection, actual_response = api.connection, api.JSONResponse
    actors, writes = [], []
    @contextmanager
    def observed(actor):
        with actual_connection(actor) as db:
            db.execute("SELECT set_config('lumen.source_probe','actual-api-actor',true)")
            before = actor_state(db)
            actors.append(before)
            yield db
            assert actor_state(db) == before
    monkeypatch.setattr(api, 'connection', observed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        def response(*args, **kwargs):
            value = actual_response(*args, **kwargs)
            pending = pool.submit(manager.delete,
                                  '/api/project-collections/' + project_id + '/members/' + str(source.user['id']),
                                  params={'revision': revision})
            wait_origin_lock(actors[-1]['pid'], pending)
            assert not pending.done()
            writes.append(pending)
            return value
        monkeypatch.setattr(api, 'JSONResponse', response)
        response = source.owner.get(url(source))
        assert response.status_code == 200 and response.json()['files'] == source.files
        assert writes[0].result(timeout=5).status_code == 200
    assert len(actors) == 2 and actors[0]['pid'] != actors[1]['pid']
    assert all(row['role'] == 'lumen_app' and row['actor'] == str(source.user['id']) for row in actors)
    print({'two_actual_source_actors': actors})
    assert source.owner.get(url(source)).status_code == 404


def test_legal_project_member_writer_wins_before_reader_scope_pin(source, monkeypatch):
    import psycopg
    from threading import Event
    manager, project_id = bind_project(source, 'reader')
    revision = manager.get('/api/project-collections/' + project_id).json()['project']['revision']
    actual = psycopg.Connection.execute
    entered, release, writer = Event(), Event(), []
    def execute(db, query, params=None, **kwargs):
        value = actual(db, query, params, **kwargs)
        if (isinstance(query, str) and 'FROM project_collections WHERE id=' in query and
                query.endswith(' FOR UPDATE') and str(params[0]) == project_id):
            writer.append(db.info.backend_pid)
            entered.set()
            assert release.wait(4)
        return value
    monkeypatch.setattr(psycopg.Connection, 'execute', execute)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending_write = pool.submit(manager.delete,
                                    '/api/project-collections/' + project_id + '/members/' + str(source.user['id']),
                                    params={'revision': revision})
        try:
            assert entered.wait(3)
            pending_read = pool.submit(source.owner.get, url(source))
            wait_origin_lock(writer[0], pending_read)
        finally:
            release.set()
        assert pending_write.result(timeout=5).status_code == 200
        response = pending_read.result(timeout=5)
    assert response.status_code == 404 and 'Eigene Quellen' not in response.text


def test_get_uses_no_writer_exec_or_backend_and_closes_actual_object(source, monkeypatch):
    from server import code_project_exec, code_project_tools, engine, native_tools
    def unavailable(*args, **kwargs):
        pytest.fail('Source GET must not initialize, write, execute or invoke the backend')
    for module, name in ((runs, 'initialize'), (runs, 'start'), (snapshots, 'store'),
                         (code_project_exec, 'execute'), (code_project_tools, 'working'),
                         (engine, 'respond'), (native_tools, 'run')):
        monkeypatch.setattr(module, name, unavailable)
    actual = storage.Objects.open
    streams = []
    def opened(store, key):
        stream = actual(store, key)
        streams.append(stream)
        return stream
    monkeypatch.setattr(storage.Objects, 'open', opened)
    before = counts()
    response = source.owner.get(url(source))
    assert response.status_code == 200 and response.json()['files'] == source.files
    assert streams and all(stream.closed and stream.source.closed for stream in streams)
    assert counts() == before
