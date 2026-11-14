"""Only persisted project snapshots may retain historical file versions on follow-up."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb
import tool_dispatch as tools
import native_worker as task_execution
from database import connection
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




def saved_scope(identity):
    with connection() as db:
        return db.execute('SELECT sources,selected FROM project_chat_contexts WHERE task_id=%s', (identity,)).fetchone()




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


# Restored after the R26 cleanup: these tests exercise the native owner.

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
