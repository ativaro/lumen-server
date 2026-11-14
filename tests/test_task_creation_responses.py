"""Creation and its current-reader response commit together; no workers or models."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from server import jobs
from gateway_app import app
from server.db import connection
from test_auth import account
from test_desktop_app_session import paired
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_pause import principal, wait_blocked
from test_mobile_login import phone, start
from photo_fixtures import installed_photo_tools, set_role, shared_library
from test_photo_import import scan, source as source
from test_photos import configure, upload
from test_rust_api import auth


# Photo task creation is native (R09); its creation/response contracts live in tests/test_rust_photos.py.
@pytest.fixture
def creation(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    return client, principal(client), '/api/tasks', {
        'kind': 'summary', 'prompt': 'Synthetic creation 世界', 'idempotency_key': str(uuid4()),
    }


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) row FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts', 'events')}


def expires_during_response(monkeypatch, client, boundary):
    actor = principal(client)
    original_event, original_public = jobs.event, jobs.public_task
    inserted, built = [], []

    def event(db, storage, kind, payload):
        original_event(db, storage, kind, payload)
        if kind == 'task.created':
            assert db.execute('SELECT id FROM tasks WHERE id=%s', (payload['id'],)).fetchone()
            assert db.execute('SELECT task_id FROM outbox WHERE task_id=%s', (payload['id'],)).fetchone()
            inserted.append(payload['id'])
            if boundary == 'event':
                Event().wait(1.05)

    def public(row):
        value = original_public(row)
        built.append(value['id'])
        if boundary == 'payload':
            Event().wait(1.05)
        return value

    monkeypatch.setattr(jobs, 'event', event)
    monkeypatch.setattr(jobs, 'public_task', public)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    return inserted, built


def test_normal_response_preserves_enrichment_and_replay(creation):
    client, actor, path, body = creation
    before = snapshot()
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task['can_write'] is True and task['can_control'] is True
    assert {'routine_name', 'routine_enabled', 'current_routine_revision', 'project_item_id',
            'project_item_title', 'project_kind', 'conversation_title', 'project_context'} <= task.keys()
    assert not {'data_owner', 'workspace_title', 'session_hash', 'contract_hash'} & task.keys()
    after = snapshot()
    assert len(after['tasks']) == len(before['tasks']) + 1
    assert len(after['outbox']) == len(before['outbox']) + 1
    assert after['desktop_app_task_inserts'] == before['desktop_app_task_inserts']
    assert after['desktop_app_tasks'] == before['desktop_app_tasks']
    assert len(after['events']) == len(before['events']) + 1
    replay = client.post(path, json=body)
    assert replay.status_code == 200 and replay.json()['id'] == task['id'], replay.text
    assert snapshot() == after
    assert client.get('/api/tasks/' + task['id']).status_code == 200
    stranger, person = account()
    assert stranger.get('/api/tasks/' + task['id']).status_code == 404


@pytest.mark.parametrize('boundary', ['event', 'payload'])
def test_actual_expiry_rolls_back_creation_and_queue(creation, monkeypatch, boundary):
    client, actor, path, body = creation
    before = snapshot()
    inserted, built = expires_during_response(monkeypatch, client, boundary)
    response = client.post(path, json=body)
    assert inserted and (boundary != 'payload' or built)
    assert response.status_code == 403, response.text
    assert snapshot() == before


def test_replay_denial_preserves_existing_task_and_receipt(creation, monkeypatch):
    client, actor, path, body = creation
    first = client.post(path, json=body)
    assert first.status_code == 200, first.text
    before = snapshot()
    inserted, built = expires_during_response(monkeypatch, client, 'payload')
    denied = client.post(path, json=body)
    assert not inserted and built
    assert denied.status_code == 403, denied.text
    assert snapshot() == before


def test_revoke_wins_before_source_or_task_locks(creation):
    client, actor, path, body = creation
    before = snapshot()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT csrf FROM sessions WHERE csrf=%s FOR UPDATE', (actor['csrf'],))
            attempt = pool.submit(client.post, path, json=body)
            response = attempt.result(timeout=3)
            assert response.status_code == 503, response.text
            assert response.headers['Retry-After'] == '1'
            observed = snapshot()
            unlocked = blocker.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok',
                                       ('task-user:' + str(actor['id']),)).fetchone()['ok']
            blocker.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
    assert unlocked and observed == before and snapshot() == before
    assert client.post(path, json=body).status_code == 401
    from server import desktop_app_tasks
    with connection(actor['id']) as db:
        with pytest.raises(HTTPException) as denied:
            desktop_app_tasks.check_reader(db, actor)
        assert denied.value.status_code == 403
    assert snapshot() == before


def test_current_reader_holds_logout_until_creation_commit(creation, monkeypatch):
    client, actor, path, body = creation
    ready, release = Event(), Event()
    original_event, original_public = jobs.event, jobs.public_task
    writer = []

    def event(db, storage, kind, payload):
        original_event(db, storage, kind, payload)
        if kind == 'task.created':
            writer.append(db.info.backend_pid)

    def public(row):
        value = original_public(row)
        ready.set()
        assert release.wait(8), 'creation response was not released'
        return value

    monkeypatch.setattr(jobs, 'event', event)
    monkeypatch.setattr(jobs, 'public_task', public)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempt = pool.submit(client.post, path, json=body)
        try:
            assert ready.wait(8) and writer
            logout = pool.submit(client.post, '/api/auth/logout')
            wait_blocked(writer[0], logout)
            assert not logout.done()
        finally:
            release.set()
        response = attempt.result(timeout=8)
        assert response.status_code == 200, response.text
        assert logout.result(timeout=8).status_code == 200
    assert client.get('/api/tasks/' + response.json()['id']).status_code == 401
    with pytest.raises(HTTPException) as denied:
        jobs.get_task(response.json()['id'], actor)
    assert denied.value.status_code == 403
    with connection() as db:
        assert db.execute('SELECT id FROM tasks WHERE id=%s', (response.json()['id'],)).fetchone()


@pytest.mark.parametrize('boundary', ['event', 'payload'])
def test_bound_internal_creator_also_rolls_back_binding(environment, monkeypatch, boundary):
    owner, user, device, native, client, actor = environment
    before = snapshot()
    inserted, built = expires_during_response(monkeypatch, client, boundary)
    body = jobs.TaskRequest(prompt='Synthetic Compose input 世界', kind='text_transform', idempotency_key=str(uuid4()))
    # This exercises the existing internal creator, not an opened Compose HTTP route.
    with pytest.raises(HTTPException) as denied:
        jobs.create_task(body, actor)
    assert denied.value.status_code == 403
    assert inserted and (boundary != 'payload' or built)
    assert snapshot() == before


def test_task_request_conflict_remains_409(creation):
    client, actor, path, body = creation
    first = client.post(path, json=body)
    assert first.status_code == 200, first.text
    body = {**body, 'prompt': 'Different'}
    before = snapshot()
    response = client.post(path, json=body)
    assert response.status_code == 409, response.text
    assert snapshot() == before


def test_creation_keeps_the_shared_queue_limit(creation, monkeypatch):
    client, actor, path, body = creation
    monkeypatch.setenv('LUMEN_USER_PENDING_TASKS', '0')
    before = snapshot()
    response = client.post(path, json=body)
    assert response.status_code == 429, response.text
    assert snapshot() == before


@pytest.mark.parametrize('kind', ['photo_process', 'photo_analyze', 'photo_ocr'])
def test_existing_active_photo_producer_is_reused_without_mutation(monkeypatch, tmp_path, kind):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr('server.photos.ready', lambda: True)
    monkeypatch.setattr('server.photo_analysis.ready', lambda: True)
    monkeypatch.setattr('server.photo_ocr.ready', lambda: True)
    client, user = account()
    photo = upload(client, user['data_owner'])
    task = jobs.submit(jobs.NewTask(data_owner=user['data_owner'], kind=kind,
                       media_file=photo['id'], prompt='Existing preview', idempotency_key=str(uuid4())), principal(client))
    before = snapshot()
    response = client.post('/api/photos/' + photo['id'] + '/process', json={'request_id': str(uuid4())})
    assert response.status_code == 200 and response.json()['id'] == str(task['id']), response.text
    assert snapshot() == before


@pytest.fixture(params=['task', 'analyze', 'edit', 'ocr', 'process', 'import'])
def mobile_creation(request, monkeypatch, tmp_path):
    """Mobile creation routes; the Photos producers are served natively since R09."""
    if request.param == 'task':
        return request.getfixturevalue('creation')
    installed_photo_tools(monkeypatch, tmp_path)
    if request.param == 'import':
        inputs = request.getfixturevalue('source')
        return inputs[0], None, '/api/photos/imports/' + scan(inputs)['id'] + '/start', {'request_id': str(uuid4())}
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    photo = upload(client, user['data_owner'])
    routes = {'analyze': '/api/photos/discover/analyze/' + photo['id'],
              'edit': '/api/photos/' + photo['id'] + '/variants',
              'ocr': '/api/photos/' + photo['id'] + '/text',
              'process': '/api/photos/' + photo['id'] + '/process'}
    body = {'request_id': str(uuid4())}
    if request.param == 'edit':
        body['recipe'] = {'rotation': 1}
    return client, None, routes[request.param], body


def mobile_login(owner, areas):
    ticket, body = start(owner)
    mobile = phone()
    mobile.post('/api/auth/mobile/claim', json=body).raise_for_status()
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).raise_for_status()
    response = mobile.post('/api/auth/mobile/exchange', json=body)
    response.raise_for_status()
    mobile.headers['X-Lumen-CSRF'] = response.json()['csrf']
    device = mobile.get('/api/me').json()['user']['device_id']
    grant = '/api/devices/' + device + '/data-access'
    owner.put(grant, json={'areas': areas, 'revision': owner.get(grant).json()['revision']}).raise_for_status()
    return mobile, device


@pytest.mark.parametrize('areas', [['photos'], ['photos', 'tasks']])
def test_mobile_photo_processing_requires_selected_scope(mobile_creation, areas):
    owner, actor, path, payload = mobile_creation
    mobile, device = mobile_login(owner, areas)
    before = snapshot()
    result = mobile.post(path, json=payload)
    if path.startswith('/api/photos/') and '/imports/' not in path and 'tasks' in areas:
        assert result.status_code == 200, result.text
        after = snapshot()
        assert len(after['tasks']) == len(before['tasks']) + 1
        assert len(after['outbox']) == len(before['outbox']) + 1
        assert result.json()['tool_device_id'] == device
        assert mobile.get('/api/tasks/' + result.json()['id']).status_code == 200
    else:
        assert result.status_code == 403, result.text
        if '/imports/' in path:
            assert result.json()['detail'] == ('Dieser Auftrag ist für mobile Geräte nicht freigegeben.' if 'tasks' in areas
                                               else 'Die App-Sitzung oder Auftragsfreigabe wurde entzogen.')
        assert snapshot() == before


def test_import_start_checks_the_manifest_before_the_mobile_refusal(source, rust_server):
    owner, _, _, _ = source
    guest, guest_user = account()
    project = shared_library(owner)
    manifest = scan(source, folder_id=configure(owner, project))
    set_role(owner, project, guest_user, 'reader')
    path = '/api/photos/imports/' + manifest['id'] + '/start'
    request = {'request_id': str(uuid4())}
    read_only = 'Dieser Bereich ist schreibgeschützt.'
    before = snapshot()
    task = {'kind': 'photo_import', 'prompt': 'Lumen Fotos: Ordner importieren',
            'photo_import_id': manifest['id'], 'idempotency_key': str(uuid4())}
    # POST /api/tasks is native in the gateway; ask the native owner directly.
    for response in (guest.post(path, json=request), rust_server.post('/api/tasks', json=task, headers=auth(guest))):
        assert response.status_code == 403 and response.json()['detail'] == read_only, response.text
    mobile, _ = mobile_login(guest, ['photos', 'tasks'])
    for route, status, detail in ((path, 403, read_only),
                                  ('/api/photos/imports/' + str(uuid4()) + '/start', 404, 'Import nicht gefunden.')):
        response = mobile.post(route, json=request)
        assert response.status_code == status and response.json()['detail'] == detail, response.text
    assert snapshot() == before


REFUSED = 'Dieser Auftrag ist für mobile Geräte nicht freigegeben.'


@pytest.mark.parametrize('case', [
    ('summary', {}, 403, REFUSED),
    ('summary', {'parent_id': '<missing>'}, 404, 'Auftrag nicht gefunden.'),
    ('backup_check', {}, 403, REFUSED),
    ('household_check', {}, 403, REFUSED),
    ('photo_import', {'photo_import_id': '<manifest>'}, 403, REFUSED),
    ('photo_import', {'photo_import_id': '<missing>'}, 404, 'Import nicht gefunden.'),
    ('assistant', {'target': '<missing>'}, 403, REFUSED),
    ('assistant', {'service_ids': ['<missing>']}, 403, REFUSED),
], ids=lambda case: case[0] + '-' + ('-'.join(case[1]) or 'plain'))
def test_native_mobile_task_refusal_follows_the_target_resolution(request, case):
    kind, extra, status, detail = case
    if extra.get('photo_import_id') == '<manifest>':
        source = request.getfixturevalue('source')
        owner = source[0]
        extra = {'photo_import_id': scan(source)['id']}
    else:
        owner, _ = account()
    def swap(value):
        return str(uuid4()) if value == '<missing>' else value
    extra = {key: [swap(v) for v in value] if isinstance(value, list) else swap(value) for key, value in extra.items()}
    mobile, _ = mobile_login(owner, ['tasks'])
    rust_server = request.getfixturevalue('rust_server')  # after the source roots are configured
    before = snapshot()
    # POST /api/tasks is native in the gateway; ask the native owner directly.
    response = rust_server.post('/api/tasks', headers=auth(mobile), json={
        'kind': kind, 'prompt': 'Synthetic mobile task', 'idempotency_key': str(uuid4()), **extra})
    assert response.status_code == status and response.json()['detail'] == detail, response.text
    assert snapshot() == before


def test_bearer_alone_does_not_authenticate_browser_creation_routes(creation):
    owner, actor, path, body = creation
    response = owner.post('/api/devices', json={'name': 'Synthetic Photos device', 'capabilities': ['photos']})
    response.raise_for_status()
    native = TestClient(app, headers={'Origin': 'http://testserver', 'Authorization': 'Bearer ' + response.json()['token']})
    before = snapshot()
    assert native.post(path, json=body).status_code == 401
    assert snapshot() == before


def test_native_photo_submission_keeps_its_explicit_tasks_gate(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr('server.photos.ready', lambda: True)
    owner, user, device, native = paired()
    photo = upload(owner, user['data_owner'])
    grant = '/api/devices/' + device['id'] + '/data-access'
    body = {'kind': 'photo_process', 'media_file': photo['id'], 'prompt': 'Native photo', 'idempotency_key': str(uuid4())}
    for areas in [['photos'], ['photos', 'tasks']]:
        owner.put(grant, json={'areas': areas, 'revision': owner.get(grant).json()['revision']}).raise_for_status()
        before = snapshot()
        response = native.post('/bridge/tasks', json=body)
        if 'tasks' not in areas:
            assert response.status_code == 403 and snapshot() == before, response.text
        else:
            assert response.status_code == 200, response.text
            assert response.json()['kind'] == 'photo_process'
            assert native.get('/bridge/tasks/' + response.json()['id']).status_code == 200
