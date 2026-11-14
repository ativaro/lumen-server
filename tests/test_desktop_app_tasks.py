"""Real Compose session/job bindings; no model, worker or route activation."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege
from database import connection, origin
from database import DataOwner
from task_oracle import TaskRequest
from task_oracle import submit
from test_auth import account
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


def binding(identity):
    with connection() as db:
        return db.execute('SELECT * FROM desktop_app_tasks WHERE task_id=%s', (identity,)).fetchone()


























