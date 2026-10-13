from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def test_native_web_mobile_share_conversation_and_retry_does_not_fork(isolated_database):
    owner, user = account()
    stranger, _ = account()
    paired = owner.post('/api/devices', json={'name': 'Synthetic desktop'}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + paired['token']})
    first = native.post('/bridge/tasks', json=dict(workspace_id=str(user['workspace_id']), prompt='Synthetic continuation', idempotency_key=str(uuid4())))
    first.raise_for_status(); first = first.json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Verified steps' WHERE id=%s", (first['id'],))
    page = owner.get('/api/conversations', params={'workspace': str(user['workspace_id'])}).json()
    assert page['items'][0]['conversation_id'] == first['conversation_id']
    body = dict(workspace_id=str(user['workspace_id']), parent_id=first['id'], prompt='Continue 日本語', idempotency_key=str(uuid4()))
    second = owner.post('/api/tasks', json=body); second.raise_for_status(); second = second.json()
    assert owner.post('/api/tasks', json=body).json()['id'] == second['id']
    assert second['conversation_id'] == first['conversation_id']
    assert native.get('/bridge/conversations').json()['items'][0]['id'] == second['id']
    assert owner.get('/api/conversations/' + first['conversation_id']).json()['id'] == second['id']
    assert len(owner.get('/api/tasks/' + second['id'] + '/history').json()) == 2
    assert owner.post('/api/tasks', json={**body, 'idempotency_key': str(uuid4())}).status_code == 409
    assert stranger.get('/api/conversations/' + first['conversation_id']).status_code == 404


def test_reviewed_solution_has_provenance_and_no_execution_permission(isolated_database):
    owner, user = account()
    stranger, _ = account()
    task = owner.post('/api/tasks', json=dict(workspace_id=str(user['workspace_id']), prompt='Synthetic task', idempotency_key=str(uuid4()))).json()
    body = dict(title='Configure scanner', body='1. Connect scanner\n2. Test scan', memory_meta=dict(kind='solution', verification='user', automatic=False, source='conversation:' + task['conversation_id']))
    preview = owner.post('/api/tasks/' + task['id'] + '/proposals', json=body)
    preview.raise_for_status(); preview = preview.json()
    path = '/api/proposals/' + preview['id'] + '/approve'
    assert stranger.post(path, json={}).status_code == 404
    saved = owner.post(path, json={}); saved.raise_for_status(); saved = saved.json()
    assert saved['kind'] == 'memory' and saved['confirmed']
    assert saved['source_task'] == task['id'] and saved['memory_meta']['verification'] == 'user'
    assert owner.post(path, json={}).status_code == 409
    assert owner.get('/api/tasks/' + task['id'] + '/proposals').json()[0]['state'] == 'applied'
    assert owner.get('/api/tasks/' + task['id']).json()['state'] == task['state']
