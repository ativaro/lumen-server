"""Four app tickets use existing explicit data grants and separate sessions."""
import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from psycopg.errors import InsufficientPrivilege
from database import connection
from test_auth import account
from test_desktop_app_session import paired, web, ISSUE, EXCHANGE

APPS = {'notes': 'notes', 'projects': 'projects', 'code': 'code', 'compose': 'translate'}


def grant_all():
    owner, user, device, native = paired()
    path = '/api/devices/' + device['id'] + '/data-access'
    revision = owner.get(path).json()['revision']
    saved = owner.put(path, json={'areas': list(APPS.values()), 'revision': revision})
    assert saved.status_code == 200, saved.text
    return owner, user, device, native


def app_ticket(native, user, device, app):
    verifier = secrets.token_urlsafe(32)
    result = native.post(ISSUE, json={'app': app, 'challenge': hashlib.sha256(verifier.encode()).hexdigest()})
    assert result.status_code == 200, result.text
    return {'app': app, 'ticket': result.json()['ticket'], 'verifier': verifier, 'user_id': str(user['id']), 'device_id': device['id']}


def app_client(native, user, device, app):
    client = web()
    response = client.post(EXCHANGE, json=app_ticket(native, user, device, app))
    assert response.status_code == 200, response.text
    assert response.json()['app'] == app
    assert response.json()['access'] == ('read_write' if app in ('notes', 'projects', 'code', 'chat') else 'read')
    client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    return client


@pytest.mark.parametrize('app,area', APPS.items())
def test_each_app_needs_its_existing_explicit_data_grant(app, area):
    owner, user, device, native = paired()
    challenge = {'app': app, 'challenge': hashlib.sha256(b'proof').hexdigest()}
    if app != 'notes':
        assert native.post(ISSUE, json=challenge).status_code == 403
    path = '/api/devices/' + device['id'] + '/data-access'
    current = owner.get(path).json()
    granted = owner.put(path, json={'areas': [area], 'revision': current['revision']})
    assert granted.status_code == 200
    client = app_client(native, user, device, app)
    profile = client.get('/api/me').json()['user']
    assert profile['id'] == str(user['id']) and profile['device_id'] == device['id']
    assert profile['capabilities'] == [area] and profile['admin'] is False
    removed = owner.put(path, json={'areas': [], 'revision': granted.json()['revision']})
    assert removed.status_code == 200
    assert native.post(ISSUE, json=challenge).status_code == 403
    assert client.get('/api/me').status_code == 403


def test_app_binding_cannot_be_changed_during_one_time_exchange():
    owner, user, device, native = grant_all()
    body = app_ticket(native, user, device, 'notes')
    for app in ('projects', 'code', 'compose'):
        assert web().post(EXCHANGE, json={**body, 'app': app}).status_code == 403
    assert web().post(EXCHANGE, json=body).status_code == 200


def test_four_apps_can_open_and_renew_without_revoking_each_other():
    owner, user, device, native = grant_all()
    with ThreadPoolExecutor(max_workers=4) as pool:
        clients = dict(zip(APPS, pool.map(lambda app: app_client(native, user, device, app), APPS)))
    for client in clients.values():
        assert client.get('/api/me').status_code == 200
    replacement = app_client(native, user, device, 'notes')
    assert clients['notes'].get('/api/me').status_code == 401
    assert replacement.get('/api/me').status_code == 200
    for app in ('projects', 'code', 'compose'):
        assert clients[app].get('/api/me').status_code == 200
    assert clients['code'].post('/api/auth/logout').status_code == 200
    assert clients['code'].get('/api/me').status_code == 401
    assert replacement.get('/api/me').status_code == 200
    assert clients['projects'].get('/api/me').status_code == 200
    assert clients['compose'].get('/api/me').status_code == 200
    assert native.get('/bridge/me').status_code == 200


def test_project_and_code_reads_keep_existing_object_rls_and_deny_other_app_routes():
    owner, user, device, native = grant_all()
    project = owner.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Synthetic project'}).json()
    entry = owner.post('/api/code-library', json={'kind': 'tool', 'title': 'Synthetic tool', 'definition': {'prompt': 'Return selected input'}}).json()
    assert 'id' in project and 'id' in entry
    projects = app_client(native, user, device, 'projects')
    code = app_client(native, user, device, 'code')
    assert projects.get('/api/project-collections').status_code == 200
    assert projects.get('/api/project-collections/' + project['id']).json()['project']['id'] == project['id']
    assert projects.get('/api/projects/' + project['id']).status_code == 200
    assert code.get('/api/code-library').status_code == 200
    assert code.get('/api/code-library/' + entry['id']).json()['id'] == entry['id']
    other, _ = account()
    foreign_project = other.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Foreign'}).json()
    foreign_entry = other.post('/api/code-library', json={'kind': 'tool', 'title': 'Foreign', 'definition': {'prompt': 'Hidden'}}).json()
    assert projects.get('/api/project-collections/' + foreign_project['id']).status_code == 404
    assert code.get('/api/code-library/' + foreign_entry['id']).status_code == 404
    assert projects.get('/api/code-library').status_code == 403
    assert code.get('/api/project-collections').status_code == 403
    for client in (projects, code, app_client(native, user, device, 'compose')):
        assert client.get('/api/documents').status_code == 403
        assert client.post('/api/tasks', json={'prompt': 'No implicit job', 'idempotency_key': str(uuid4())}).status_code == 403
    created = projects.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'App project'})
    assert created.status_code == 200, created.text
    assert projects.get('/api/project-collections/' + created.json()['id']).json()['project']['title'] == 'App project'
    saved = code.post('/api/code-library', json={'kind': 'tool', 'title': 'Lumen draft'})
    assert saved.status_code == 200, saved.text
    # Saved tools now have a typed run path, but Code alone must not gain Tasks.
    assert code.post('/api/code-library/' + saved.json()['id'] + '/runs', json={
        'input': 'Lumen restricted run', 'revision': saved.json()['revision'],
        'target': 'server', 'idempotency_key': str(uuid4()),
    }).status_code == 403


@pytest.mark.parametrize('app,area', APPS.items())
def test_sql_publish_fence_binds_area_to_the_specific_app(app, area):
    owner, user, device, native = grant_all()
    client = app_client(native, user, device, app)
    csrf = client.headers['X-Lumen-CSRF']
    with connection(user['id']) as db:
        db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)', (device['id'], csrf, 'http://testserver', area))
    for other_area in APPS.values():
        if other_area == area:
            continue
        with pytest.raises(InsufficientPrivilege):
            with connection(user['id']) as db:
                db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)', (device['id'], csrf, 'http://testserver', other_area))


def test_unknown_app_and_free_url_are_rejected_without_consuming_valid_proof():
    owner, user, device, native = grant_all()
    for name in ('files', 'https://foreign.invalid', '../notes', ''):
        result = native.post(ISSUE, json={'app': name, 'challenge': hashlib.sha256(b'test').hexdigest()})
        assert result.status_code == 422
    body = app_ticket(native, user, device, 'code')
    assert web().post(EXCHANGE, json={**body, 'app': 'https://foreign.invalid'}).status_code == 422
    assert web().post(EXCHANGE, json=body).status_code == 200
