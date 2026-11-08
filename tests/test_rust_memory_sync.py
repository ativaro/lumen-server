"""Replication reuses stored receipts rather than rewriting existing user data."""
from uuid import uuid4

from test_auth import account
from test_memory_sync import paired
from test_rust_api import rust_server as rust_server


def headers(client):
    return {'Authorization': client.headers['Authorization']}


def test_native_sync_uses_existing_receipts_and_can_be_read_back_by_old_client(rust_server):
    owner, _ = account()
    client, _ = paired(owner, ['memory_sync'])
    identity = str(uuid4())
    path = '/bridge/memories/' + identity
    body = dict(operation_id=str(uuid4()), revision=0, title='資料 ☀️', body='Line\n"quoted"\tÄ\U0001f680',
                metadata=dict(kind='preference', source='Original/Source', evidence='Line'))
    original = client.post(path, json=body)
    assert original.status_code == 200, original.text
    replay = rust_server.post(path, headers=headers(client), json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json() == {**original.json(), 'replayed': True}
    edit = {**body, 'operation_id': str(uuid4()), 'revision': 1, 'body': 'Updated ☀️'}
    changed = rust_server.post(path, headers=headers(client), json=edit)
    assert changed.status_code == 200, changed.text
    assert client.get(path).json() == changed.json()['memory']
    assert client.post(path, json=edit).json() == {**changed.json(), 'replayed': True}
    assert not changed.json()['memory']['confirmed']


def test_native_sync_tombstone_and_operation_receipt_survive_process_restart(rust_server):
    owner, _ = account()
    client, _ = paired(owner, ['memory_sync'])
    path = '/bridge/memories/' + str(uuid4())
    body = dict(operation_id=str(uuid4()), revision=0, title='Disposable', body='Original')
    first = rust_server.post(path, headers=headers(client), json=body)
    assert first.status_code == 200, first.text
    deletion = {**body, 'operation_id': str(uuid4()), 'revision': 1, 'deleted': True}
    removed = rust_server.post(path, headers=headers(client), json=deletion)
    assert removed.status_code == 200, removed.text
    rust_server.rust_restart()
    replay = rust_server.post(path, headers=headers(client), json=body).json()
    assert replay['revision'] == 1 and replay['memory']['deleted']
    restore = rust_server.post(path, headers=headers(client), json={**body, 'operation_id': str(uuid4()), 'revision': 2}).json()
    assert not restore['applied'] and restore['memory']['deleted'] and restore['memory']['body'] == ''


def test_native_context_stamp_is_identical_to_current_client_contract(rust_server):
    owner, _ = account()
    client, _ = paired(owner, ['memory', 'notes'])
    owner.post('/api/documents', json=dict(kind='memory', title='Current', body='Shared recall', confirmed=True)).raise_for_status()
    owner.post('/api/documents', json=dict(title='Current note', body='Shared note', ai_allowed=True)).raise_for_status()
    for path, params in [('/bridge/memories/context', {}),
                         ('/bridge/memories/context', {'q': 'recall'}),
                         ('/bridge/knowledge-context', {'q': 'note'})]:
        actual = rust_server.get(path, params=params, headers=headers(client))
        expected = client.get(path, params=params)
        assert actual.status_code == expected.status_code == 200, actual.text
        assert actual.json() == expected.json()
    stamp = client.get('/bridge/memories/context').json()['stamp']
    assert rust_server.post('/bridge/memories/context/validate', headers=headers(client),
                            json={'stamp': stamp}).json() == {'valid': True}


def test_native_learning_reuses_existing_intake_receipts(rust_server):
    from test_memory_events import enable, event
    owner, _ = account()
    client, _ = paired(owner, ['memory', 'tasks'])
    settings = enable(owner)
    body = event(settings, previous_answer=dict(id='Earlier', answer='Synthetic prior answer.'))
    original = client.post('/bridge/memory-learning', json=body)
    assert original.status_code == 200, original.text
    replay = rust_server.post('/bridge/memory-learning', headers=headers(client), json=body)
    assert replay.status_code == 200 and replay.json() == original.json(), replay.text
    new_body = {**body, 'event_id': str(uuid4()), 'text': 'Bitte knapp antworten. ☀️'}
    native = rust_server.post('/bridge/memory-learning', headers=headers(client), json=new_body)
    assert native.status_code == 200, native.text
    assert client.post('/bridge/memory-learning', json=new_body).json() == native.json()


def test_native_learning_uses_the_shared_pending_limit(monkeypatch, request):
    from test_memory_events import enable, event
    monkeypatch.setenv('LUMEN_USER_PENDING_TASKS', '1')
    server = request.getfixturevalue('rust_server')
    owner, _ = account()
    client, _ = paired(owner, ['memory', 'tasks'])
    settings = enable(owner)
    owner.post('/api/tasks', json=dict(prompt='Existing task', idempotency_key=str(uuid4()))).raise_for_status()
    response = server.post('/bridge/memory-learning', headers=headers(client), json=event(settings))
    assert response.status_code == 429, response.text
