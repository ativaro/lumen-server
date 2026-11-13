"""Only persisted project snapshots may retain historical file versions on follow-up."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from server import assistant_tools as tools, project_chat
import native_worker as task_execution
from server.db import connection
from test_auth import account
from test_desktop_app_scopes import app_client
from test_mobile_scopes import paired_mobile
from test_project_chat import raw, start
from test_project_chat_device_grants import areas
from test_project_collections import create, shared_project
from test_project_sync import paired
from test_project_file_links import file_project, upload, detail, change_link, source_page


def ref(file):
    return {'id': file['id'], 'kind': 'file', 'revision': file['version']}


def completed_source_turn(owner, user, project, source, *, selected=True):
    response = start(owner, detail(owner, project)['project'], sources=[ref(source)] if selected else [])
    assert response.status_code == 200, response.text
    task = response.json()['task']
    value = tools.invoke(raw(task['id']), 'lumen_project_source_read', ref(source), uuid4())
    citation = f"Historical source [v{source['version']}](/?app=reader&file={source['id']})"
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,source_revisions) "
                   "VALUES(%s,%s,%s,%s,'lumen_project_source_read',%s,'completed',%s,%s)",
                   (uuid4(), task['id'], user['data_owner'], user['id'], Jsonb(ref(source)), Jsonb(value), Jsonb(project_chat.receipts(value))))
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s", (citation, task['id']))
    return task, citation


def saved_scope(identity):
    with connection() as db:
        return db.execute('SELECT sources,selected FROM project_chat_contexts WHERE task_id=%s', (identity,)).fetchone()


@pytest.mark.parametrize('selected', [True, False], ids=['trusted-explicit-selection', 'automatic-current-inventory'])
def test_followup_preserves_historical_selection_without_rewriting_prior_citations(file_project, selected):
    owner, user, project = file_project
    first = upload(owner, user, b'Exact historical bytes v1')
    change_link(owner, project, first['id'])
    task, citation = completed_source_turn(owner, user, project, first, selected=selected)
    before = saved_scope(task['id'])
    second = upload(owner, user, b'Current bytes v2', first['id'])
    response = owner.post('/api/tasks', json={'prompt': 'Continue using the source evidence', 'parent_id': task['id'],
                                            'idempotency_key': str(uuid4())})
    assert response.status_code == 200, response.text
    child = response.json()
    assert child['conversation_id'] == task['conversation_id']
    assert child['project_context']['id'] == project['id']
    assert saved_scope(task['id']) == before and raw(task['id'])['result'] == citation
    inherited = saved_scope(child['id'])
    assert inherited['selected'] is selected
    expected = first if selected else second
    sources = [row for row in inherited['sources'] if row['kind'] == 'file']
    assert [(row['id'], row['revision']) for row in sources] == [(expected['id'], expected['version'])]
    historical = tools.invoke(raw(task['id']), 'lumen_project_source_read', ref(first), uuid4())
    assert historical['text'] == 'Exact historical bytes v1'
    assert historical['source'] == {**ref(first), 'mode': 'reference'}
    continued = tools.invoke(raw(child['id']), 'lumen_project_source_read', ref(expected), uuid4())
    assert continued['text'] == ('Exact historical bytes v1' if selected else 'Current bytes v2')
    assert owner.get('/api/files/' + first['id'] + '/content').content == b'Exact historical bytes v1'


def test_new_selection_and_preview_cannot_opt_into_trusted_historical_scope(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'v1')
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'v2', first['id'])
    stale = start(owner, detail(owner, project)['project'], sources=[ref(first)])
    assert stale.status_code == 409, stale.text
    preview = '/api/project-collections/' + project['id'] + '/source-preview'
    assert owner.post(preview, json={**ref(second), 'historical': True}).status_code == 422
    denied = owner.post(preview, json=ref(first))
    assert denied.status_code in (403, 404, 409), denied.text
    response = start(owner, detail(owner, project)['project'])
    assert response.status_code == 200, response.text
    task = raw(response.json()['task']['id'])
    for candidate in (first, upload(owner, user, b'Unlinked family', name='Other.txt')):
        with pytest.raises(HTTPException) as error:
            tools.invoke(task, 'lumen_project_source_read', ref(candidate), uuid4())
        assert error.value.status_code == 403


def test_new_question_rechecks_current_version_after_reading_its_source(file_project, monkeypatch):
    from server import context
    owner, user, project = file_project
    first = upload(owner, user, b'Initially current v1')
    change_link(owner, project, first['id'])
    read = context.read
    changed = []
    def replace_during_read(db, ref, **options):
        result = read(db, ref, **options)
        if not changed:
            changed.append(upload(owner, user, b'Concurrent v2', first['id']))
        return result
    monkeypatch.setattr(context, 'read', replace_during_read)
    response = owner.post('/api/project-collections/' + project['id'] + '/questions',
                          json={'request_id': str(uuid4()), 'revision': detail(owner, project)['project']['revision'],
                                'question': 'Use the current selected version', 'sources': [ref(first)]})
    assert response.status_code == 409, response.text
    assert len(changed) == 1 and changed[0]['version'] == 2
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()
        assert not db.execute('SELECT 1 FROM outbox').fetchone()


def test_current_preview_needs_real_project_app_and_fresh_drive_grant(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'v1')
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'Current authorized v2', first['id'])
    native, device = paired(owner, ['projects', 'drive'])
    app = app_client(native, user, device, 'projects')
    path = '/api/project-collections/' + project['id'] + '/source-preview'
    response = app.post(path, json=ref(second))
    assert response.status_code == 200, response.text
    assert response.json()['text'] == 'Current authorized v2'
    assert response.json()['source'] == {**ref(second), 'mode': 'reference'}
    owner.put('/api/devices/' + device['id'] + '/permissions', json={'capabilities': ['projects']}).raise_for_status()
    assert app.post(path, json=ref(second)).status_code == 403
    renewed = app_client(native, user, device, 'projects')
    assert renewed.post(path, json=ref(second)).status_code == 403
    assert not detail(renewed, project)['links'][0]['available']
    assert detail(owner, project)['links'][0]['available']


def test_project_reader_does_not_gain_private_file_or_family_metadata(file_project):
    owner, user, project = file_project
    reader, person = account()
    first = upload(owner, user, b'Private v1')
    change_link(owner, project, first['id'])
    second = upload(owner, user, b'Private v2', first['id'])
    current = detail(owner, project)['project']
    owner.put('/api/project-collections/' + project['id'] + '/members',
              json={'revision': current['revision'], 'email': person['email'], 'role': 'reader'}).raise_for_status()
    link = detail(reader, project)['links'][0]
    assert link['resource_id'] == first['id'] and not link['available'] and link['resource'] is None
    assert not any(row['eligible'] for row in source_page(reader, project)['items'])
    denied = reader.post('/api/project-collections/' + project['id'] + '/source-preview', json=ref(second))
    assert denied.status_code in (403, 404, 409), denied.text
    assert reader.get('/api/files/' + second['id'] + '/content').status_code == 404


def test_source_acl_revocation_blocks_selected_followup_without_rewriting_saved_evidence(file_project):
    from server.drive_folders import create as create_folder
    from server.files import CreateFolder
    owner, user, project = file_project
    _, person = account()
    storage = shared_project(person, user, 'editor')
    folder = create_folder(CreateFolder(name='Explicit shared destination'), storage['data_owner'], user)
    first = upload(owner, user, b'Historical shared v1', folder=str(folder['id']))
    change_link(owner, project, first['id'])
    task, citation = completed_source_turn(owner, user, project, first)
    before = saved_scope(task['id'])
    upload(owner, user, b'Current shared v2', first['id'], folder=str(folder['id']))
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (storage['id'], user['id']))
        count = db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']
    response = owner.post('/api/tasks', json={'prompt': 'Must not reuse revoked evidence', 'parent_id': task['id'],
                                            'idempotency_key': str(uuid4())})
    assert response.status_code in (403, 404, 409), response.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n'] == count
    assert saved_scope(task['id']) == before and raw(task['id'])['result'] == citation
    with pytest.raises(HTTPException) as error:
        tools.invoke(raw(task['id']), 'lumen_project_source_read', ref(first), uuid4())
    assert error.value.status_code in (403, 404, 409)


def test_only_last_family_link_removal_revokes_historical_snapshot(file_project):
    owner, user, project = file_project
    first = upload(owner, user, b'Historical v1')
    change_link(owner, project, first['id'])
    task, citation = completed_source_turn(owner, user, project, first)
    second = upload(owner, user, b'v2', first['id'])
    with connection() as db:
        db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'file',%s)",
                   (project['id'], second['id']))
    change_link(owner, project, first['id'], remove=True)
    assert tools.invoke(raw(task['id']), 'lumen_project_source_read', ref(first), uuid4())['text'] == 'Historical v1'
    change_link(owner, project, second['id'], remove=True)
    with pytest.raises(HTTPException) as error:
        tools.invoke(raw(task['id']), 'lumen_project_source_read', ref(first), uuid4())
    assert error.value.status_code == 403
    assert raw(task['id'])['result'] == citation


@pytest.mark.parametrize('after_queue', [False, True], ids=['before-followup', 'after-followup'])
def test_selected_historical_followup_requires_current_device_drive_grant(isolated_database, monkeypatch, tmp_path, after_queue):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, device = paired_mobile()
    areas(owner, device, ['tasks', 'projects', 'drive'])
    project = create(owner)
    first = upload(owner, user, b'Historical device source')
    change_link(owner, project, first['id'])
    task, citation = completed_source_turn(owner, user, project, first)
    upload(owner, user, b'Current device source', first['id'])
    if not after_queue:
        areas(owner, device, ['tasks', 'projects'])
    with connection() as db:
        before = db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n']
    response = mobile.post('/api/tasks', json={'prompt': 'Continue with the selected evidence', 'parent_id': task['id'],
                                             'idempotency_key': str(uuid4())})
    if not after_queue:
        assert response.status_code in (403, 409), response.text
        with connection() as db:
            assert db.execute('SELECT count(*) AS n FROM tasks').fetchone()['n'] == before
    else:
        assert response.status_code == 200, response.text
        areas(owner, device, ['tasks', 'projects'])
        seen = []
        monkeypatch.setattr(task_execution, 'respond', lambda *args: seen.append(args) or '{"action":"answer","text":"Must not run"}')
        task_execution.execute(response.json()['id'])
        assert owner.get('/api/tasks/' + response.json()['id']).json()['state'] == 'failed'
        assert seen == []
    assert raw(task['id'])['result'] == citation
