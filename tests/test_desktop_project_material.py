"""A Projects session can preview only current, explicitly linked source versions."""
import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from psycopg.errors import LockNotAvailable
from server.db import connection
from server.data_ownership import DataOwner
from server.files import immutable_file
from test_auth import account
from test_desktop_app_session import paired
from test_desktop_app_scopes import app_client
from test_project_collections import create, shared_project


def areas(owner, device, values):
    path = '/api/devices/' + device['id'] + '/data-access'
    result = owner.put(path, json={'areas': values, 'revision': owner.get(path).json()['revision']})
    assert result.status_code == 200, result.text


@pytest.fixture(params=['note', 'file', 'conversation'])
def material(request, monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, device, native = paired()
    kind = request.param
    area = {'note': 'notes', 'file': 'drive', 'conversation': 'tasks'}[kind]
    areas(owner, device, ['projects', area])
    project = create(owner)
    if kind == 'note':
        row = owner.post('/api/documents', json={'title': 'Project source', 'body': 'Bound source content', 'ai_allowed': True}).json()
        ref = dict(id=row['id'], kind=kind, revision=row['revision'])
        linked = ref['id']
    elif kind == 'file':
        with connection() as db:
            db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE kind='local'")
        row = immutable_file(uuid4(), DataOwner(user['id']), user, 'Source.txt', b'Bound source content', 'text/plain')
        ref = dict(id=str(row['id']), kind=kind, revision=row['version'])
        linked = ref['id']
    else:
        task = owner.post('/api/tasks', json={'prompt': 'Bound original question', 'idempotency_key': str(uuid4())}).json()
        with connection() as db:
            row = db.execute("UPDATE tasks SET state='completed',result='Bound source content' WHERE id=%s RETURNING *", (task['id'],)).fetchone()
        ref = dict(id=str(row['id']), kind=kind, revision=row['context_revision'])
        linked = str(row['conversation_id'])
    response = owner.post('/api/project-collections/' + project['id'] + '/links', json={
        'revision': project['revision'], 'kind': kind, 'resource_id': linked,
    })
    assert response.status_code == 200, response.text
    client = app_client(native, user, device, 'projects')
    return owner, user, device, native, client, project, ref, area, linked


def endpoint(project):
    return '/api/project-collections/' + project['id'] + '/source-preview'


def shared_source(material, role='reader'):
    _, user, _, _, _, _, ref, *_ = material
    _, manager = account()
    source = shared_project(manager, user, role)
    table = {'note': 'documents', 'file': 'files', 'conversation': 'tasks'}[ref['kind']]
    key = 'family' if ref['kind'] == 'file' else 'id'
    with connection() as db:
        db.execute('UPDATE ' + table + ' SET data_owner=%s WHERE ' + key + '=%s', (source['data_owner'], ref['id']))
        if ref['kind'] == 'conversation':
            ref['revision'] = db.execute('SELECT context_revision FROM tasks WHERE id=%s', (ref['id'],)).fetchone()['context_revision']
    return source


def test_scoped_preview_reuses_source_evidence_without_global_content_access(material):
    owner, user, device, native, client, project, ref, area, linked = material
    result = client.post(endpoint(project), json=ref)
    assert result.status_code == 200, result.text
    value = result.json()
    assert 'Bound source content' in value['text']
    assert value['project_id'] == project['id']
    assert value['source'] == {**ref, 'mode': 'reference'}
    assert value['provenance']['sha256'] == hashlib.sha256(value['text'].encode()).hexdigest()
    if ref['kind'] == 'conversation':
        assert value['provenance']['previous_ai_analysis'] is True
        assert value['provenance']['roles'] == ['user', 'assistant']
    assert result.headers['cache-control'] == 'no-store'
    assert client.post('/api/context/preview', json={**ref, 'mode': 'reference'}).status_code == 403
    assert client.get('/api/documents/' + ref['id']).status_code == 403
    assert client.get('/api/files/' + ref['id'] + '/content').status_code == 403
    browser = owner.post(endpoint(project), json=ref)
    assert browser.status_code == 200 and browser.json()['text'] == value['text']


def test_project_membership_does_not_grant_someone_elses_private_source(material):
    owner, user, device, native, client, project, ref, area, linked = material
    other, person = account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], person['id']))
    denied = other.post(endpoint(project), json=ref)
    assert denied.status_code in (403, 404), denied.text
    assert 'Bound source content' not in denied.text


def test_valid_account_source_is_not_readable_through_another_project(material):
    owner, user, device, native, client, project, ref, area, linked = material
    unrelated = create(owner)
    assert client.post(endpoint(unrelated), json=ref).status_code == 403
    assert client.post(endpoint({'id': str(uuid4())}), json=ref).status_code == 404


def test_source_grant_removal_blocks_even_after_fresh_projects_login(material):
    owner, user, device, native, client, project, ref, area, linked = material
    areas(owner, device, ['projects'])
    fresh = app_client(native, user, device, 'projects')
    assert fresh.post(endpoint(project), json=ref).status_code == 403
    assert owner.post(endpoint(project), json=ref).status_code == 200


def test_revision_and_link_are_rechecked_after_read(material, monkeypatch):
    from server import context
    owner, user, device, native, client, project, ref, area, linked = material
    assert client.post(endpoint(project), json={**ref, 'revision': ref['revision'] + 1}).status_code == 409
    original = context.read

    def remove_link_after_read(*args, **kwargs):
        value = original(*args, **kwargs)
        with connection() as db:
            db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s',
                       (project['id'], ref['kind'], linked))
        return value

    monkeypatch.setattr(context, 'read', remove_link_after_read)
    denied = client.post(endpoint(project), json=ref)
    assert denied.status_code == 403, denied.text
    assert 'Bound source content' not in denied.text


def test_source_revocation_during_extraction_prevents_publication(material, monkeypatch):
    from server import context
    owner, user, device, native, client, project, ref, area, linked = material
    original = context.read

    def revoke_after_read(*args, **kwargs):
        value = original(*args, **kwargs)
        with connection() as db:
            db.execute("SET LOCAL lock_timeout='200ms'")
            db.execute('UPDATE devices SET capabilities=array_remove(capabilities,%s),permissions_revision=permissions_revision+1 WHERE id=%s',
                       (area, device['id']))
        return value

    monkeypatch.setattr(context, 'read', revoke_after_read)
    denied = client.post(endpoint(project), json=ref)
    assert denied.status_code == 403, denied.text
    assert 'Bound source content' not in denied.text


def test_csrf_and_other_app_sessions_do_not_borrow_projects_access(material):
    owner, user, device, native, client, project, ref, area, linked = material
    assert client.post(endpoint(project), json=ref, headers={'X-Lumen-CSRF': 'invalid'}).status_code == 403
    areas(owner, device, ['projects', area, 'notes'])
    notes = app_client(native, user, device, 'notes')
    assert notes.post(endpoint(project), json=ref).status_code == 403


def test_preview_proof_expires_during_read_without_falling_back(material, monkeypatch):
    from time import sleep
    from server import context
    owner, user, device, native, client, project, ref, area, linked = material
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '400 milliseconds' WHERE csrf=%s", (client.headers['X-Lumen-CSRF'],))
    original = context.read

    def delayed(*args, **kwargs):
        value = original(*args, **kwargs)
        sleep(0.5)
        return value

    monkeypatch.setattr(context, 'read', delayed)
    denied = client.post(endpoint(project), json=ref)
    assert denied.status_code == 403, denied.text
    assert 'Bound source content' not in denied.text


def test_source_preview_refuses_hidden_file_versions_and_disabled_ai(material):
    owner, user, device, native, client, project, ref, area, linked = material
    with connection() as db:
        if ref['kind'] == 'file':
            db.execute('UPDATE files SET current=false WHERE id=%s', (ref['id'],))
        elif ref['kind'] == 'note':
            db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (ref['id'],))
        else:
            db.execute('UPDATE tasks SET dismissed=true WHERE id=%s', (ref['id'],))
    assert client.post(endpoint(project), json=ref).status_code in (403, 404, 409)


@pytest.mark.parametrize('extra', [{'mode': 'copy'}, {'kind': 'folder'}, {'revision': 0}, {'path': '/etc/passwd'}])
def test_source_preview_only_accepts_the_existing_exact_reference_schema(material, extra):
    owner, user, device, native, client, project, ref, area, linked = material
    assert client.post(endpoint(project), json={**ref, **extra}).status_code == 422


@pytest.mark.parametrize('material', ['file'], indirect=True)
def test_current_version_identity_is_not_replaced_by_family_or_old_link(material):
    owner, user, device, native, client, project, ref, area, linked = material
    with connection() as db:
        db.execute('UPDATE files SET current=false WHERE id=%s', (ref['id'],))
    newer = immutable_file(uuid4(), DataOwner(user['id']), user, 'Source.txt', b'New version content', 'text/plain')
    with connection() as db:
        db.execute('UPDATE files SET family=%s,version=2 WHERE id=%s', (ref['id'], newer['id']))
    current = {'id': str(newer['id']), 'kind': 'file', 'revision': 2}
    assert client.post(endpoint(project), json=ref).status_code == 404
    assert client.post(endpoint(project), json={**current, 'id': ref['id']}).status_code == 404
    result = client.post(endpoint(project), json=current)
    assert result.status_code == 200 and result.json()['text'] == 'New version content', result.text
    assert result.json()['source'] == {**current, 'mode': 'reference'}
    revision = owner.get('/api/project-collections/' + project['id']).json()['project']['revision']
    result = owner.post('/api/project-collections/' + project['id'] + '/links', json={
        'revision': revision, 'kind': 'file', 'resource_id': current['id'],
    })
    assert result.status_code == 200, result.text
    result = client.post(endpoint(project), json=current)
    assert result.status_code == 200 and result.json()['text'] == 'New version content'
    assert result.json()['source']['id'] == current['id']


@pytest.mark.parametrize('material', ['file'], indirect=True)
def test_folder_membership_is_current_and_cannot_reach_unlinked_files(material):
    owner, user, device, native, client, project, ref, area, linked = material
    parent = owner.post('/api/file-folders', json={'name': 'Project materials'}).json()
    child = owner.post('/api/file-folders', json={'name': 'Child', 'parent_id': parent['id']}).json()
    with connection() as db:
        db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='file'", (project['id'],))
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (child['id'], ref['id']))
    revision = owner.get('/api/project-collections/' + project['id']).json()['project']['revision']
    linked = owner.post('/api/project-collections/' + project['id'] + '/links', json={
        'revision': revision, 'kind': 'folder', 'resource_id': parent['id'],
    })
    assert linked.status_code == 200, linked.text
    assert client.post(endpoint(project), json=ref).status_code == 200
    with connection() as db:
        db.execute('UPDATE files SET folder_id=NULL WHERE id=%s', (ref['id'],))
    assert client.post(endpoint(project), json=ref).status_code == 403


@pytest.mark.parametrize('mode,material', [
    (mode, kind) for kind in ('note', 'file', 'conversation')
    for mode in ('link', 'membership', 'source_acl', 'source_changed')
] + [('folder_link', 'file'), ('folder_move', 'file')], indirect=['material'])
def test_rights_removal_after_last_metadata_waits_for_reader_commit(material, monkeypatch, mode):
    from server import context
    owner, user, device, native, client, project, ref, area, linked = material
    if mode == 'source_acl':
        source = shared_source(material, 'editor')
    if mode == 'membership':
        other, person = account()
        project = create(other)
        with connection() as db:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], user['id']))
            db.execute('INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,%s,%s)',
                       (project['id'], ref['kind'], linked))
    if mode in ('folder_link', 'folder_move'):
        parent = owner.post('/api/file-folders', json={'name': 'Linked parent'}).json()
        child = owner.post('/api/file-folders', json={'name': 'Child', 'parent_id': parent['id']}).json()
        with connection() as db:
            db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='file'", (project['id'],))
            db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (child['id'], ref['id']))
            db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'folder',%s)", (project['id'], parent['id']))
    reached, release = Event(), Event()
    original = context.read
    readers = []

    def hold_metadata(db, reference, **kwargs):
        value = original(db, reference, **kwargs)
        if kwargs.get('metadata_only'):
            readers.append(db.info.backend_pid)
            reached.set()
            assert release.wait(5)
        return value

    def revoke():
        with connection() as db:
            if mode == 'link':
                db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s',
                           (project['id'], ref['kind'], linked))
            elif mode == 'folder_link':
                db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='folder' AND resource_id=%s", (project['id'], parent['id']))
            elif mode == 'folder_move':
                db.execute('UPDATE file_folders SET parent_id=NULL WHERE id=%s', (child['id'],))
            elif mode == 'membership':
                db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (project['id'], user['id']))
            elif mode == 'source_acl':
                db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (source['id'], user['id']))
            elif ref['kind'] == 'note':
                db.execute('UPDATE documents SET ai_allowed=false WHERE id=%s', (ref['id'],))
            elif ref['kind'] == 'file':
                db.execute('UPDATE files SET trashed=true WHERE id=%s', (ref['id'],))
            else:
                db.execute('UPDATE tasks SET dismissed=true WHERE id=%s', (ref['id'],))

    monkeypatch.setattr(context, 'read', hold_metadata)
    with ThreadPoolExecutor(max_workers=2) as pool:
        preview = pool.submit(client.post, endpoint(project), json=ref)
        try:
            assert reached.wait(5) and len(readers) == 1
            removal = pool.submit(revoke)
            deadline = monotonic() + 3
            blocked = False
            while monotonic() < deadline:
                with connection() as db:
                    blocked = db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (readers[0],)).fetchone()
                if blocked or removal.done():
                    break
                release.wait(0.01)
            assert blocked and not removal.done(), 'Final project/source rights must be held through publication'
        finally:
            release.set()
        result = preview.result(timeout=5)
        removal.result(timeout=5)
    assert result.status_code == 200 and 'Bound source content' in result.text, result.text
    monkeypatch.setattr(context, 'read', original)
    assert client.post(endpoint(project), json=ref).status_code in (403, 404, 409)


def test_project_and_source_readers_keep_read_authority_without_write_policies(material):
    owner, user, device, native, client, project, ref, area, linked = material
    other, person = account()
    shared_source(material)
    project = create(other)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project['id'], user['id']))
        db.execute('INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,%s,%s)',
                   (project['id'], ref['kind'], linked))
    result = client.post(endpoint(project), json=ref)
    assert result.status_code == 200 and 'Bound source content' in result.text, result.text
    assert owner.put('/api/project-collections/' + project['id'], json={
        'revision': 1, 'title': 'No write escalation', 'notes': '', 'archived': False,
    }).status_code in (403, 404)
    with connection(user['id']) as db:
        assert not db.execute("UPDATE project_collections SET title='Denied by RLS' WHERE id=%s RETURNING id", (project['id'],)).fetchone()


def test_source_fence_stays_held_while_preparing_the_returned_evidence(material, monkeypatch):
    from server import project_material
    owner, user, device, native, client, project, ref, area, linked = material
    original = project_material.hashlib.sha256
    seen = []

    def evidence(data):
        with pytest.raises(LockNotAvailable):
            with connection() as db:
                db.execute("SET LOCAL lock_timeout='100ms'")
                db.execute('DELETE FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s',
                           (project['id'], ref['kind'], linked))
        seen.append(True)
        return original(data)

    monkeypatch.setattr(project_material, 'hashlib', SimpleNamespace(sha256=evidence))
    result = client.post(endpoint(project), json=ref)
    assert result.status_code == 200 and seen == [True], result.text


@pytest.fixture
def family_material(material):
    owner, user, device, native, client, project, ref, area, linked = material
    second = immutable_file(UUID(int=1), DataOwner(user['id']), user, 'Old.txt', b'Old anchor', 'text/plain')
    head = immutable_file(uuid4(), DataOwner(user['id']), user, 'Current.txt', b'Current family content', 'text/plain')
    with connection() as db:
        db.execute('UPDATE files SET current=false WHERE id IN (%s,%s)', (linked, second['id']))
        for identity, version in ((second['id'], 2), (head['id'], 3)):
            db.execute('UPDATE files SET family=%s,version=%s WHERE id=%s', (linked, version, identity))
        db.execute("UPDATE project_collection_links SET created='2000-01-01' WHERE project_id=%s", (project['id'],))
        for identity, created in ((second['id'], '2001-01-01'), (head['id'], '2002-01-01')):
            db.execute("INSERT INTO project_collection_links VALUES(%s,'file',%s,%s)", (project['id'], identity, created))
    return material, dict(id=str(head['id']), kind='file', revision=3), linked, str(second['id'])


def blocked_reader(blocker, future):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as db:
            row = db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))',
                             (blocker,)).fetchone()
        if row:
            return row['pid']
        if future.done():
            break
        Event().wait(0.01)
    raise AssertionError('Expected a real database lock wait')


@pytest.mark.parametrize('material', ['file'], indirect=True)
@pytest.mark.parametrize('tie,mutation', [(tie, mutation) for tie in (False, True) for mutation in ('link', 'anchor')])
def test_family_preview_holds_the_selected_anchor_and_link(family_material, monkeypatch, tie, mutation):
    from server import context, project_collections
    material, ref, first, second = family_material
    owner, user, device, native, client, project, *_ = material
    if tie:
        with connection() as db:
            db.execute("UPDATE project_collection_links SET created='2000-01-01' WHERE project_id=%s AND resource_id=%s",
                       (project['id'], second))
    selected, other = (second, first) if tie else (first, second)
    with connection(user['id']) as db:
        assert str(project_collections.file_link_anchor(db, project['id'], ref['id'])['resource_id']) == selected
    reached, release = Event(), Event()
    readers = []
    original = context.read

    def hold(db, reference, **kwargs):
        value = original(db, reference, **kwargs)
        if kwargs.get('metadata_only'):
            readers.append(db.info.backend_pid)
            reached.set()
            assert release.wait(5)
        return value

    def revoke():
        with connection() as db:
            if mutation == 'link':
                db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND kind='file' AND resource_id=%s",
                           (project['id'], selected))
            else:
                db.execute('UPDATE files SET trashed=true WHERE id=%s', (selected,))

    monkeypatch.setattr(context, 'read', hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        preview = pool.submit(client.post, endpoint(project), json=ref)
        try:
            assert reached.wait(5), preview.result(timeout=1).text if preview.done() else 'No payload boundary'
            removal = pool.submit(revoke)
            blocked_reader(readers[0], removal)
            with connection() as db:
                assert db.execute('SELECT id FROM files WHERE id=%s FOR UPDATE NOWAIT', (other,)).fetchone()
        finally:
            release.set()
        result = preview.result(timeout=5)
        removal.result(timeout=5)
    assert result.status_code == 200 and result.json()['text'] == 'Current family content', result.text
    monkeypatch.setattr(context, 'read', original)
    assert client.post(endpoint(project), json=ref).status_code == 200


@pytest.mark.parametrize('material', ['file'], indirect=True)
@pytest.mark.parametrize('mutation', ['link_aba', 'anchor_delete', 'family', 'scope'])
def test_family_anchor_changed_while_waiting_cannot_publish(family_material, mutation):
    material, ref, first, second = family_material
    owner, user, device, native, client, project, *_ = material
    _, person = account()
    scope = shared_project(user, person)
    with connection() as db:
        db.execute("DELETE FROM project_collection_links WHERE project_id=%s AND resource_id<>%s", (project['id'], first))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as writer:
            writer.execute('SELECT id FROM files WHERE id=%s FOR UPDATE', (first,))
            preview = pool.submit(client.post, endpoint(project), json=ref)
            blocked_reader(writer.info.backend_pid, preview)
            if mutation == 'link_aba':
                writer.execute("DELETE FROM project_collection_links WHERE project_id=%s AND resource_id=%s", (project['id'], first))
                writer.execute("INSERT INTO project_collection_links VALUES(%s,'file',%s,'2003-01-01')", (project['id'], first))
            elif mutation == 'anchor_delete':
                writer.execute('DELETE FROM files WHERE id=%s', (first,))
            elif mutation == 'family':
                writer.execute('UPDATE files SET family=%s WHERE id=%s', (uuid4(), first))
            else:
                writer.execute('UPDATE files SET data_owner=%s WHERE id=%s', (scope['data_owner'], first))
        result = preview.result(timeout=5)
    assert result.status_code in (403, 404, 409) and 'Current family content' not in result.text, result.text
    with connection(user['id']) as db:
        assert db.execute('SELECT id FROM files WHERE id=%s', (ref['id'],)).fetchone()
        assert db.execute('SELECT id FROM project_collections WHERE id=%s', (scope['id'],)).fetchone()
    if mutation == 'link_aba':
        assert client.post(endpoint(project), json=ref).status_code == 200


@pytest.mark.parametrize('material', ['file'], indirect=True)
@pytest.mark.parametrize('change', ['current', 'version'])
def test_family_preview_waits_for_current_before_locking_old_anchor(family_material, change):
    material, ref, first, second = family_material
    owner, user, device, native, client, project, *_ = material
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as writer:
            writer.execute('SELECT id FROM files WHERE id=%s FOR UPDATE', (ref['id'],))
            preview = pool.submit(client.post, endpoint(project), json=ref)
            blocked_reader(writer.info.backend_pid, preview)
            assert writer.execute('SELECT id FROM files WHERE id=%s FOR UPDATE NOWAIT', (first,)).fetchone()
            if change == 'current':
                writer.execute('UPDATE files SET current=false WHERE id=%s', (ref['id'],))
            else:
                writer.execute('UPDATE files SET version=version+1 WHERE id=%s', (ref['id'],))
        result = preview.result(timeout=5)
    assert result.status_code in (403, 404, 409) and 'Current family content' not in result.text, result.text


@pytest.mark.parametrize('material', ['file'], indirect=True)
def test_family_preview_allows_another_target_and_readers(material, monkeypatch, tmp_path):
    from test_storage import configure
    owner, user, device, native, client, project, ref, area, first = material
    target = configure(owner, user, monkeypatch, tmp_path, 'filesystem')
    owner.put('/api/storage/classes/data', json={'target_id': target}).raise_for_status()
    head = immutable_file(uuid4(), DataOwner(user['id']), user, 'Current.txt', b'New target content', 'text/plain')
    with connection() as db:
        db.execute('UPDATE files SET current=false WHERE id=%s', (first,))
        db.execute('UPDATE files SET family=%s,version=2 WHERE id=%s', (first, head['id']))
        original = db.execute('SELECT storage_target FROM files WHERE id=%s', (first,)).fetchone()
        assert original['storage_target'] != head['storage_target']
    shared_source(material)
    result = client.post(endpoint(project), json=dict(id=str(head['id']), kind='file', revision=2))
    assert result.status_code == 200 and result.json()['text'] == 'New target content', result.text
