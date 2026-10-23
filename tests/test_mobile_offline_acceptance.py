"""Missing mobile authority/recovery edges, using real issued sessions and PostgreSQL.

Discarded responses model an uncertain result at the API boundary. These cases do
not claim a native network/offline, memory-budget or hardware acceptance test.
"""
import hashlib
import json
from uuid import UUID, uuid4

import pytest

from server import worker
from server.db import connection
from test_auth import account
from test_code_block_v3 import node, plan
from test_code_content_api import project_tasks
from test_code_project_readers import credential
from test_code_project_runs import case, native_device
from test_code_runtime_v3 import advance, entry, start
from test_drive_sharing import create, endpoint, grant
from test_mobile_login import phone
from test_mobile_panorama import grants
from test_mobile_scopes import mobile_storage, paired_mobile


@pytest.fixture
def mobile_case(isolated_database, mobile_storage):
    owner, user, mobile, identity = paired_mobile()
    grants(owner, identity, ['code', 'tasks', 'projects', 'notes', 'drive', 'artifacts'])
    return owner, user, mobile, identity


def reopened(mobile):
    client = phone()
    client.cookies.update(mobile.cookies)
    client.headers['X-Lumen-CSRF'] = mobile.headers['X-Lumen-CSRF']
    return client


def folder(owner, name, parent=None):
    response = owner.post('/api/file-folders', json=dict(name=name, parent_id=parent))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('role', ['reader', 'editor'])
def test_mobile_inherited_share_never_uses_a_stale_catalogue(mobile_case, role):
    _, recipient, mobile, _ = mobile_case
    owner, user = account()
    private = folder(owner, 'Private ancestor')
    shared = folder(owner, 'Shared root', private['id'])
    child = folder(owner, 'Inherited child', shared['id'])
    hidden = folder(owner, 'Private sibling', private['id'])
    item = create(user)
    sibling = create(user, 'Hidden.txt')
    with connection(user['id']) as db:
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (child['id'], item['id']))
        db.execute('UPDATE files SET folder_id=%s WHERE id=%s', (hidden['id'], sibling['id']))
    share = grant(owner, shared, recipient, 'folder', role)
    response = mobile.get('/api/drive/inventory')
    assert response.status_code == 200, response.text
    cached = response.json()
    assert {row['id'] for row in cached['folders']} == {shared['id'], child['id']}
    assert [row['id'] for row in cached['items']] == [str(item['id'])]
    assert cached['items'][0]['shared_with_me']
    assert cached['items'][0]['can_write'] == (role == 'editor')
    assert mobile.get('/api/files/' + str(sibling['id'])).status_code == 404
    path = '/api/files/' + str(item['id'])
    assert mobile.get(path + '/content').content == b'Shared content'
    changed = mobile.patch(path, json=dict(revision=1, name='Mobile edit.txt', folder_id=child['id']))
    assert changed.status_code == (200 if role == 'editor' else 403), changed.text
    current = owner.get(path).json()
    if role == 'editor':
        downgraded = owner.post(endpoint('folder', shared['id']), json=dict(
            email=recipient['email'], revision=shared['revision'], role='reader', share_id=share['id']))
        assert downgraded.status_code == 200, downgraded.text
        share = downgraded.json()
        assert mobile.patch(path, json=dict(revision=current['revision'], name='Stale edit.txt', folder_id=child['id'])).status_code == 403
        assert mobile.get(path + '/content').content == b'Shared content'
    removed = owner.delete(endpoint('folder', shared['id']) + '/' + share['id'], params=dict(revision=shared['revision']))
    assert removed.status_code == 200, removed.text
    # Reopening with the old cookies and cached identifiers must recheck the share.
    mobile = reopened(mobile)
    assert mobile.get(path + '/content').status_code == 404
    assert mobile.patch(path, json=dict(revision=current['revision'], name='Cached edit.txt', folder_id=child['id'])).status_code == 404
    assert mobile.get('/api/drive/inventory').json()['items'] == []
    assert mobile.get('/api/drive/inventory').json()['folders'] == []
    assert owner.get(path).json()['name'] == current['name']


def test_mobile_editor_upload_rechecks_share_after_return(mobile_case, monkeypatch):
    _, recipient, mobile, _ = mobile_case
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_BYTES', '0')
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_PERCENT', '0')
    owner, _ = account()
    shared = folder(owner, 'Shared upload target')
    share = grant(owner, shared, recipient, 'folder', 'editor')
    data = b'first-second'
    response = mobile.post('/api/drive/uploads/' + str(uuid4()), json=dict(
        name='Pending.txt', folder=shared['id'], size=len(data), sha256=hashlib.sha256(data).hexdigest()))
    assert response.status_code == 200, response.text
    path = '/api/drive/uploads/' + response.json()['id']
    assert mobile.put(path, params=dict(offset=0), content=data[:5]).status_code == 200
    response = owner.post(endpoint('folder', shared['id']), json=dict(
        email=recipient['email'], revision=shared['revision'], role='reader', share_id=share['id']))
    assert response.status_code == 200, response.text
    mobile = reopened(mobile)
    assert mobile.put(path, params=dict(offset=5), content=data[5:]).status_code == 403
    assert mobile.post(path + '/finish').status_code == 403
    with connection() as db:
        row = db.execute('SELECT received,completed FROM drive_uploads WHERE id=%s', (path.rsplit('/', 1)[1],)).fetchone()
        assert row == dict(received=5, completed=False)
        assert not db.execute("SELECT 1 FROM files WHERE name='Pending.txt'").fetchone()
    assert mobile.delete(path).status_code == 200


def test_projects_and_another_desktop_grant_cannot_start_mobile_code(case):
    owner, _, _, _, coding, repo = case
    automation = entry(owner, plan(dict(kind='text', text='Explicit'), node('approval')))
    response = owner.post('/api/code-library', json=dict(kind='tool', title='Tool', definition=dict(prompt='Explicit')))
    assert response.status_code == 200, response.text
    tool = response.json()
    desktop = native_device(owner, ['code', 'tasks', 'artifacts'])
    mobile, user, _ = credential(case, 'mobile', ['projects', 'tasks', 'notes', 'artifacts'])
    assert str(user['device_id']) != desktop['id']
    bodies = [
        (tool['id'], '/runs', dict(revision=tool['revision'], input='Blocked', idempotency_key=uuid4().hex)),
        (automation['id'], '/block-runs', dict(revision=automation['revision'], idempotency_key=uuid4().hex)),
        (coding['id'], '/coding-runs', dict(entry_revision=coding['revision'], repo_revision=repo['revision'],
                                         prompt='Blocked', idempotency_key=uuid4().hex)),
    ]
    for identity, suffix, body in bodies:
        response = mobile.post('/api/code-library/' + identity + suffix, json=body)
        assert response.status_code == 403, response.text
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()
        assert not db.execute('SELECT 1 FROM code_block_runs').fetchone()
        assert not db.execute('SELECT 1 FROM code_project_runs').fetchone()


@pytest.mark.parametrize('loss', ['code', 'projects', 'membership', 'source'])
@pytest.mark.parametrize('checkpoint', ['before_start', 'waiting_approval'])
def test_mobile_code_rechecks_original_authority_at_approval(mobile_case, loss, checkpoint):
    owner, user, mobile, identity = mobile_case
    project_owner, _ = account()
    project_id, tasks = project_tasks(project_owner)
    path = '/api/project-collections/' + project_id
    revision = project_owner.get(path).json()['project']['revision']
    response = project_owner.put(path + '/members', json=dict(revision=revision, email=user['email'], role='reader'))
    assert response.status_code == 200, response.text
    response = owner.post('/api/documents', json=dict(title='Explicit source', body='Original selected source', ai_allowed=True))
    assert response.status_code == 200, response.text
    note = response.json()
    blocks = [dict(kind='tasks', project_id=project_id, scope='selected', ids=[tasks[0]['id']]),
              dict(kind='sources', scope='selected', refs=[dict(kind='note', id=note['id'])])]
    item = entry(mobile, plan(dict(kind='text', blocks=blocks), node('approval'), node('save_note', 'Must stay absent')))
    url = '/api/code-library/' + item['id'] + '/block-runs'
    if checkpoint == 'waiting_approval':
        _, run, _ = start(mobile, item)
        run = advance(mobile, url, run)
        assert 'Original selected source' in run['value']['text']
        run = advance(mobile, url, run)
        assert run['state'] == 'waiting_approval'
    if loss in ('code', 'projects'):
        areas = ['code', 'tasks', 'projects', 'notes', 'drive', 'artifacts']
        areas.remove(loss)
        grants(owner, identity, areas)
    elif loss == 'membership':
        revision = project_owner.get(path).json()['project']['revision']
        response = project_owner.delete(path + '/members/' + str(user['id']), params=dict(revision=revision))
        assert response.status_code == 200, response.text
    else:
        response = owner.patch('/api/documents/' + note['id'], json=dict(
            revision=note['revision'], title=note['title'], body=note['body'], ai_allowed=False))
        assert response.status_code == 200, response.text
    mobile = reopened(mobile)
    if checkpoint == 'before_start':
        response = mobile.post(url, json=dict(revision=item['revision'], idempotency_key=uuid4().hex))
        assert response.status_code in (403, 404), response.text
        with connection(user['id']) as db:
            assert not db.execute('SELECT 1 FROM code_block_runs').fetchone()
    else:
        response = mobile.post(url + '/' + run['id'], json=dict(revision=run['revision'], action='approve'))
        if loss == 'code':
            assert response.status_code == 403, response.text
        else:
            assert response.status_code == 200, response.text
            assert response.json()['state'] == 'failed'
        if loss != 'code':
            response = mobile.get(url, params=dict(selected=run['id']))
            assert response.status_code == 200, response.text
            current = next(row for row in response.json() if row['id'] == run['id'])
            assert current['value']['redacted'] and current['value']['text'] == ''
            assert current['value']['steps'] == []
        # Restoring an area must not revive the original saved Code revision.
        if loss in ('code', 'projects'):
            grants(owner, identity, ['code', 'tasks', 'projects', 'notes', 'drive', 'artifacts'])
            current = mobile.get(url).json()[0]
            action = 'approve'
            if current['state'] == 'failed':
                current = advance(mobile, url, current, 'resume')
                action = 'next'
            response = mobile.post(url + '/' + run['id'], json=dict(revision=current['revision'], action=action))
            assert response.status_code == 200 and response.json()['state'] == 'failed', response.text
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Must stay absent'").fetchone()
        assert not db.execute('SELECT 1 FROM tasks').fetchone()


def test_mobile_lost_approval_response_reopens_without_duplicate_effect(mobile_case):
    _, user, mobile, _ = mobile_case
    item = entry(mobile, plan(dict(kind='text', text='Approved once'), node('approval'), node('save_note', 'Only once')))
    url, run, _ = start(mobile, item)
    run = advance(mobile, url, run)
    run = advance(mobile, url, run)
    assert run['state'] == 'waiting_approval'
    approval = dict(revision=run['revision'], action='approve')
    # The server commits, but the caller loses the response before storing revision.
    assert mobile.post(url + '/' + run['id'], json=approval).status_code == 200
    mobile = reopened(mobile)
    saved = next(row for row in mobile.get(url).json() if row['id'] == run['id'])
    assert saved['state'] == 'running' and saved['revision'] == run['revision'] + 1
    assert mobile.post(url + '/' + run['id'], json=approval).status_code == 409
    output = dict(revision=saved['revision'], action='next')
    assert mobile.post(url + '/' + run['id'], json=output).status_code == 200
    mobile = reopened(mobile)
    saved = next(row for row in mobile.get(url).json() if row['id'] == run['id'])
    assert saved['state'] == 'completed'
    assert mobile.post(url + '/' + run['id'], json=output).status_code == 409
    with connection(user['id']) as db:
        rows = db.execute("SELECT body FROM documents WHERE title='Only once'").fetchall()
        assert rows == [dict(body='Approved once')]


@pytest.mark.parametrize('checkpoint', ['approval', 'queued_ai'])
def test_mobile_cancel_after_reopen_cannot_execute_waiting_work(mobile_case, monkeypatch, checkpoint):
    _, user, mobile, _ = mobile_case
    item = entry(mobile, plan(dict(kind='text', text='Not executed'),
                              node('approval') if checkpoint == 'approval' else node('ai', 'Process'),
                              node('save_note', 'Cancelled effect')))
    url, run, _ = start(mobile, item)
    run = advance(mobile, url, run)
    run = advance(mobile, url, run)
    task_id = run['value']['steps'][1]['task_id']
    assert run['state'] == ('waiting_approval' if checkpoint == 'approval' else 'running')
    mobile = reopened(mobile)
    saved = next(row for row in mobile.get(url).json() if row['id'] == run['id'])
    cancelled = advance(mobile, url, saved, 'cancel')
    assert cancelled['state'] == 'cancelled'
    if task_id:
        monkeypatch.setattr(worker, 'respond', lambda *args, **kwargs: pytest.fail('Cancelled work reached model'))
        worker.execute(UUID(task_id))
        with connection(user['id']) as db:
            task = db.execute('SELECT state,result FROM tasks WHERE id=%s', (task_id,)).fetchone()
            assert task['state'] == 'cancelled' and not task['result']
    assert advance(mobile, url, cancelled, 'next')['state'] == 'cancelled'
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM documents WHERE title='Cancelled effect'").fetchone()


@pytest.mark.parametrize(('channel', 'version'), [
    ('browser', 2), ('browser', 3), ('mobile', 2), ('mobile', 3),
    ('code', 2), ('code', 3), ('projects', 2), ('projects', 3),
])
def test_shared_code_cancel_keeps_the_real_request_channel(mobile_case, version, channel):
    from test_code_blocks import make
    owner, user, mobile, _ = mobile_case
    if channel in ('code', 'projects'):
        from test_desktop_code_delegation import environment
        from test_desktop_app_scopes import app_client
        owner, user, device, native, code, _ = environment(('code', 'tasks', 'notes', 'projects'))
        client = code if channel == 'code' else app_client(native, user, device, 'projects')
    else:
        client = owner if channel == 'browser' else mobile
    item = make(owner, [('manual', ''), ('ai', 'Process'), ('save_note', 'Shared cancelled effect')]) if version == 2 else entry(
        owner, plan(dict(kind='text', text='Exact source'), node('ai', 'Process'), node('save_note', 'Shared cancelled effect')))
    if channel == 'projects':
        from test_projects import collection
        from test_project_checklist import task, edit
        project = collection(owner)['id']
        todo = task(client, project)
        linked = edit(client, project, todo, code_entry_id=item['id'], code_revision=item['revision'])
        assert linked.status_code == 200, linked.text
        todo = linked.json()
        url = f'/api/project-collections/{project}/tasks/{todo["id"]}/action'
        response = client.post(url, json=dict(revision=todo['revision'], request_id=str(uuid4())))
        assert response.status_code == 200, response.text
        run = response.json()['run']
        def step(current, action='next'):
            response = client.post(url + '/advance', json=dict(revision=current['revision'], action=action))
            assert response.status_code == 200, response.text
            return response.json()['run']
    else:
        url, run, _ = start(client, item)
        def step(current, action='next'):
            return advance(client, url, current, action)
    run = step(run)
    run = step(run)
    task_id = run['value']['steps'][1]['task_id']
    assert task_id
    cancelled = step(run, 'cancel')
    assert cancelled['state'] == 'cancelled'
    with connection(user['id']) as db:
        child = db.execute('SELECT state FROM tasks WHERE id=%s', (task_id,)).fetchone()
        assert child['state'] == 'cancelled'
        assert not db.execute("SELECT 1 FROM documents WHERE title='Shared cancelled effect'").fetchone()


@pytest.mark.parametrize('kind', ['tool', 'automation'])
def test_mobile_project_code_action_keeps_its_original_code_proof(mobile_case, kind):
    from server.code_app_access import REVISION
    from test_code_blocks import make
    from test_projects import collection
    from test_project_checklist import task, edit
    owner, user, mobile, identity = mobile_case
    project = collection(owner)['id']
    if kind == 'automation':
        item = make(owner, [('manual', ''), ('approval', '')])
    else:
        response = owner.post('/api/code-library', json=dict(kind='tool', title='Project action', definition=dict(prompt='Explicit')))
        assert response.status_code == 200, response.text
        item = response.json()
    todo = task(mobile, project)
    response = edit(mobile, project, todo, code_entry_id=item['id'], code_revision=item['revision'])
    assert response.status_code == 200, response.text
    todo = response.json()
    url = f'/api/project-collections/{project}/tasks/{todo["id"]}/action'
    response = mobile.post(url, json=dict(revision=todo['revision'], request_id=str(uuid4())))
    assert response.status_code == 200, response.text
    run = response.json()['run']
    reopened_result = reopened(mobile).get(url)
    assert reopened_result.status_code == 200, reopened_result.text
    assert reopened_result.json()['run']['id'] == run['id']
    with connection() as db:
        if kind == 'tool':
            proof = db.execute('SELECT device_id,permissions_revision FROM code_tool_tasks WHERE task_id=%s', (run['id'],)).fetchone()
            assert proof and str(proof['device_id']) == identity
        else:
            assert type(run['value'].get(REVISION)) is int and run['value'][REVISION] > 0
            assert run['value']['device_id'] == identity


@pytest.mark.parametrize('loss', ['code', 'projects', 'source'])
def test_mobile_project_origin_rechecks_grants_and_sources_before_worker(mobile_case, monkeypatch, loss):
    from test_code_blocks import make
    from test_projects import collection
    from test_project_checklist import task, edit
    owner, user, mobile, identity = mobile_case
    project = collection(owner)['id']
    response = owner.post('/api/documents', json=dict(title='Selected project source', body='Private source', ai_allowed=True))
    assert response.status_code == 200, response.text
    source = response.json()
    ref = dict(kind='note', id=source['id'], revision=source['revision'], mode='reference')
    item = make(owner, [('manual', ''), ('read_file', json.dumps(ref)), ('ai', 'Process'), ('save_note', 'Must not run')])
    todo = task(mobile, project)
    response = edit(mobile, project, todo, code_entry_id=item['id'], code_revision=item['revision'])
    assert response.status_code == 200, response.text
    todo = response.json()
    url = f'/api/project-collections/{project}/tasks/{todo["id"]}/action'
    response = mobile.post(url, json=dict(revision=todo['revision'], request_id=str(uuid4())))
    assert response.status_code == 200, response.text
    run = response.json()['run']
    for _ in range(3):
        response = mobile.post(url + '/advance', json=dict(revision=run['revision'], action='next'))
        assert response.status_code == 200, response.text
        run = response.json()['run']
    child = run['value']['steps'][2]['task_id']
    assert child
    if loss in ('code', 'projects'):
        areas = ['code', 'tasks', 'projects', 'notes', 'drive', 'artifacts']
        areas.remove(loss)
        grants(owner, identity, areas)
        grants(owner, identity, ['code', 'tasks', 'projects', 'notes', 'drive', 'artifacts'])
    else:
        response = owner.patch('/api/documents/' + source['id'], json=dict(
            revision=source['revision'], title=source['title'], body=source['body'], ai_allowed=False))
        assert response.status_code == 200, response.text
    # Current request still has Code, but the saved proof/source may no longer be used.
    response = mobile.post(url + '/advance', json=dict(revision=run['revision'], action='cancel'))
    assert response.status_code in (403, 409), response.text
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s', (child,)).fetchone()['state'] == 'queued'
    monkeypatch.setattr(worker, 'respond', lambda *args, **kwargs: pytest.fail('Revoked project action reached model'))
    worker.execute(UUID(child))
    with connection() as db:
        current = db.execute('SELECT state,result FROM tasks WHERE id=%s', (child,)).fetchone()
        assert current['state'] in ('failed', 'cancelled') and not current['result']
        assert not db.execute("SELECT 1 FROM documents WHERE title='Must not run'").fetchone()
