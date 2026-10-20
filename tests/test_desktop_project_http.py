"""Actual app-cookie HTTP writes retain object grants, fences and closed job routes."""
from uuid import uuid4

import pytest
from server.db import connection
from test_auth import account
from test_desktop_app_scopes import app_client, grant_all
from test_project_collections import create
from test_project_publish_fences import snapshot
from test_projects import create as planned


OPERATIONS = ['create', 'replay', 'edit', 'link', 'unlink', 'web', 'web_replay',
              'member_set', 'member_remove', 'item_create', 'item_edit', 'item_archive']


@pytest.fixture(params=OPERATIONS)
def mutation(request, isolated_database):
    owner, user, device, native = grant_all()
    other, person = account()
    project = create(owner)
    root = '/api/project-collections/' + project['id']
    planning = '/api/projects/' + project['id'] + '/items'
    note = owner.post('/api/documents', json={'title': 'Existing source', 'body': 'Keep original', 'ai_allowed': True}).json()
    initiative = planned(owner, project['id'], project['id'], 'Existing plan')
    web = {'id': str(uuid4()), 'title': 'Source link', 'url': 'https://source.test.invalid/page'}
    operation = request.param
    if operation == 'unlink':
        owner.post(root + '/links', json={'kind': 'note', 'resource_id': note['id'], 'revision': 1}).raise_for_status()
    if operation == 'member_remove':
        owner.put(root + '/members', json={'email': person['email'], 'role': 'reader', 'revision': 1}).raise_for_status()
    if operation == 'web_replay':
        owner.post(root + '/web-links', json={**web, 'revision': 1}).raise_for_status()
    project = owner.get(root).json()['project']
    revision = project['revision']
    cases = {
        'create': ('POST', '/api/project-collections', {'id': str(uuid4()), 'title': 'Created in app'}),
        'replay': ('POST', '/api/project-collections', {key: project[key] for key in ('id', 'title', 'notes')}),
        'edit': ('PUT', root, {'revision': revision, 'title': 'Edited in app', 'notes': 'Preserve material', 'archived': False}),
        'link': ('POST', root + '/links', {'revision': revision, 'kind': 'note', 'resource_id': note['id']}),
        'unlink': ('DELETE', root + '/links', {'revision': revision, 'kind': 'note', 'resource_id': note['id']}),
        'web': ('POST', root + '/web-links', {**web, 'revision': revision}),
        'web_replay': ('POST', root + '/web-links', {**web, 'revision': revision - 1}),
        'member_set': ('PUT', root + '/members', {'revision': revision, 'email': person['email'], 'role': 'reader'}),
        'member_remove': ('DELETE', root + '/members/' + str(person['id']) + '?revision=' + str(revision), None),
        'item_create': ('POST', planning, {'id': str(uuid4()), 'parent_id': project['id'], 'kind': 'initiative', 'title': 'Created plan'}),
        'item_edit': ('PUT', planning + '/' + initiative['id'], {'revision': initiative['revision'], 'title': 'Edited plan'}),
        'item_archive': ('PATCH', planning + '/' + initiative['id'] + '/archive', {'revision': initiative['revision'], 'archived': True}),
    }
    client = app_client(native, user, device, 'projects')
    return owner, user, device, native, client, project, note, person, initiative, cases[operation], operation


def test_ten_http_write_routes_and_replays_use_current_app_session_without_jobs(mutation):
    owner, user, device, native, client, project, note, person, initiative, request, operation = mutation
    before = snapshot(project, user)
    method, path, body = request
    response = client.request(method, path, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    root = '/api/project-collections/' + project['id']
    current = owner.get(root).json()
    if operation in ('create', 'replay', 'item_create'):
        assert result['id'] == body['id']
        readback = owner.get('/api/project-collections/' + body['id']) if operation != 'item_create' else client.get('/api/projects/' + project['id'])
        assert readback.status_code == 200
        if operation == 'item_create':
            assert any(item['id'] == body['id'] for item in readback.json()['items'])
    elif operation == 'edit':
        assert current['project']['title'] == 'Edited in app'
    elif operation in ('link', 'unlink'):
        linked = any(link['kind'] == 'note' and link['resource_id'] == note['id'] for link in current['links'])
        assert linked == (operation == 'link')
    elif operation in ('web', 'web_replay'):
        assert result['id'] == project['id']
        assert sum(link['kind'] == 'url' for link in current['links']) == 1
    elif operation in ('member_set', 'member_remove'):
        members = client.get(root + '/members').json()['items']
        assert any(member['id'] == str(person['id']) for member in members) == (operation == 'member_set')
    else:
        items = client.get('/api/projects/' + project['id']).json()['items']
        saved = next(item for item in items if item['id'] == initiative['id'])
        assert saved['title'] == 'Edited plan' if operation == 'item_edit' else saved['archived'] is True
    assert owner.get('/api/documents/' + note['id']).json()['body'] == 'Keep original'
    assert snapshot(project, user)['tasks'] == before['tasks']
    with connection() as db:
        assert not db.execute('SELECT 1 FROM routines WHERE project_id=%s', (project['id'],)).fetchone()


def test_every_project_http_write_requires_csrf_and_leaves_data_unchanged(mutation):
    owner, user, device, native, client, project, note, person, initiative, request, operation = mutation
    before = snapshot(project, user)
    method, path, body = request
    response = client.request(method, path, json=body, headers={'X-Lumen-CSRF': 'invalid'})
    assert response.status_code == 403, response.text
    assert snapshot(project, user) == before


@pytest.mark.parametrize('mode', ['grants', 'logout', 'expired'])
def test_project_http_write_rechecks_session_after_request_authentication(isolated_database, monkeypatch, mode):
    from server import mobile_devices
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, 'projects')
    original = mobile_devices.lock
    identity = str(uuid4())
    seen = []

    def revoke_before_lock(db, actor, area):
        if actor.get('desktop_app') == 'projects':
            seen.append(area)
            if mode == 'logout':
                client.post('/api/auth/logout').raise_for_status()
            elif mode == 'grants':
                path = '/api/devices/' + device['id'] + '/data-access'
                owner.put(path, json={'areas': [], 'revision': owner.get(path).json()['revision']}).raise_for_status()
            else:
                with connection() as admin:
                    admin.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (actor['csrf'],))
        return original(db, actor, area)

    monkeypatch.setattr(mobile_devices, 'lock', revoke_before_lock)
    response = client.post('/api/project-collections', json={'id': identity, 'title': 'Denied publication'})
    assert response.status_code == 403 and seen == ['projects'], response.text
    with connection() as db:
        assert not db.execute('SELECT 1 FROM project_collections WHERE id=%s', (identity,)).fetchone()


def test_project_http_metadata_reads_keep_source_grants_and_job_routes_closed(isolated_database):
    owner, user, device, native = grant_all()
    project = create(owner)
    root = '/api/project-collections/' + project['id']
    note = owner.post('/api/documents', json={'title': 'Linked note', 'body': 'Private source body', 'ai_allowed': True}).json()
    owner.post(root + '/links', json={'kind': 'note', 'resource_id': note['id'], 'revision': 1}).raise_for_status()
    initiative = planned(owner, project['id'], project['id'], 'Parent plan')
    task = planned(owner, project['id'], initiative['id'], 'Manual plan', 'manual')
    client = app_client(native, user, device, 'projects')
    sources = client.get(root + '/question-sources')
    assert sources.status_code == 200, sources.text
    assert any(item['id'] == note['id'] and item['revision'] == note['revision'] for item in sources.json()['items'])
    assert 'Private source body' not in sources.text
    found = client.get('/api/project-collections/resources/search?kind=note&query=Linked')
    assert found.status_code == 200 and any(item['id'] == note['id'] for item in found.json()['items'])
    detail = client.get('/api/project-collections/resources/project-task/' + task['id'])
    assert detail.status_code == 200 and detail.json()['item']['id'] == task['id']
    for method, path, body in [
        ('POST', '/api/tasks', {'prompt': 'Forbidden job', 'idempotency_key': str(uuid4())}),
        ('POST', root + '/questions', {'request_id': str(uuid4()), 'revision': 2, 'question': 'Forbidden question'}),
        ('POST', '/api/projects/' + project['id'] + '/items/' + task['id'] + '/runs', {'revision': 1, 'request_id': str(uuid4())}),
        ('PUT', '/api/projects/' + project['id'] + '/items/' + task['id'] + '/automation', {'revision': 1, 'enabled': True}),
    ]:
        denied = client.request(method, path, json=body)
        assert denied.status_code == 403, (path, denied.text)
    runs = '/api/projects/' + project['id'] + '/items/' + task['id'] + '/runs'
    assert owner.get(runs).status_code == 200
    assert client.get(runs).status_code == 403
    assert client.post('/api/context/preview', json={**note, 'kind': 'note'}).status_code == 403


@pytest.mark.parametrize('app', ['notes', 'code', 'compose'])
def test_other_app_sessions_do_not_gain_project_writes(isolated_database, app):
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, app)
    identity = str(uuid4())
    assert client.post('/api/project-collections', json={'id': identity, 'title': 'Wrong app'}).status_code == 403
    with connection() as db:
        assert not db.execute('SELECT 1 FROM project_collections WHERE id=%s', (identity,)).fetchone()
