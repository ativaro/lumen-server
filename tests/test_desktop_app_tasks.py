"""Real Compose session/job bindings and a native worker with a scripted answer."""
from uuid import uuid4

import pytest
from database import connection, origin
from task_oracle import TaskRequest, submit
from test_desktop_app_session import paired
from test_desktop_app_scopes import app_client


@pytest.fixture
def environment(isolated_database):
    owner, user, device, native = paired()
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    client = app_client(native, user, device, 'compose')
    actor = client.get('/api/me').json()['user']
    assert actor['capabilities'] == ['translate'] and actor['desktop_app'] == 'compose'
    return owner, user, device, native, client, actor


def queued(environment):
    owner, user, device, native, client, actor = environment
    body = TaskRequest(prompt='Correct this input: Grüezi 世界', kind='text_transform', idempotency_key=str(uuid4()))
    with connection(user['id']) as db:
        task = submit(body, actor, transaction=db)
        assert db.execute('SELECT lumen_bind_desktop_task(%s,%s,%s,%s) AS bound', (task['id'], actor['device_id'], actor['csrf'], origin())).fetchone()['bound'] is True
    return task, body


def test_saved_address_survives_removal(environment, monkeypatch):
    """A job accepted by the API on address two runs and stays readable on address one."""
    import native_worker

    owner, _, _, _, client, _ = environment
    first, second = origin(), 'http://second.invalid'
    from test_server_addresses import add, remove
    add(second)
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE kind='local'")
    response = client.post('/api/translate', headers={'Host': 'second.invalid', 'Origin': second},
                           json={'mode': 'correct', 'text': 'Synthetic input', 'idempotency_key': str(uuid4())})
    assert response.status_code == 200
    identity = response.json()['id']
    assert binding(identity)['origin'] == first
    monkeypatch.setattr(native_worker, 'respond', lambda *args: 'Synthetic result')
    native_worker.execute(identity)
    path = '/api/tasks/' + identity
    for removed in (False, True):
        if removed:
            remove(second)
        result = owner.get(path, headers={'Host': 'testserver'})
        assert result.status_code == 200 and result.json()['result'] == 'Synthetic result'


def binding(identity):
    with connection() as db:
        return db.execute('SELECT * FROM desktop_app_tasks WHERE task_id=%s', (identity,)).fetchone()


























