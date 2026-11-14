"""Pause is a mutation of the originating Compose task, never a read-side takeover."""
from threading import Event
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.requests import Request
from server.auth import current_user  # MANUAL
from database import connection
from test_auth import account
from test_desktop_app_tasks import environment, queued
from test_account_sync import share


def profile_path(token):
    """A read the session kind may use; /api/me itself is served natively."""
    from database import digest
    with connection() as db:
        row = db.execute("SELECT d.kind,a.app FROM sessions s LEFT JOIN devices d ON d.id=s.device_id"
                         " LEFT JOIN desktop_app_logins a ON a.session_hash=s.token_hash WHERE s.token_hash=%s",
                         (digest(token),)).fetchone()
    if row and row['kind'] == 'desktop':
        if row['app'] == 'vault':  # the Vault app's only remaining Python route (one-use consent execution)
            return '/api/vault/assistant/requests/{identity}/approve'
        return '/api/note-collections' if row['app'] == 'notes' else '/api/tasks/{identity}'
    return '/api/mobile/events/stream'


def principal(client):
    token = client.cookies.get('lumen_session')
    path = profile_path(token)
    request = Request({'type':'http', 'method':'POST' if path.endswith('/approve') else 'GET', 'path':path,
                       'headers':[(b'cookie', ('lumen_session=' + token).encode())],
                       'route':SimpleNamespace(path=path)})
    return current_user(request)


def expose_corrupt_bound_row(task, owner, reader, role='editor'):
    """An actual project row is visible to the member but loses its private execution proof."""
    scope = share(owner, reader, role)
    with connection() as db:
        db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s', (scope, task['id']))
    with connection(reader['id']) as db:
        assert db.execute('SELECT id FROM tasks WHERE id=%s', (task['id'],)).fetchone()
    return scope




def snapshot(identity):
    with connection() as db:
        return {'task':db.execute('SELECT state,revision,result,target,generation FROM tasks WHERE id=%s', (identity,)).fetchone(),
                'events':db.execute("SELECT id,kind,payload FROM events WHERE payload->>'id'=%s ORDER BY id", (str(identity),)).fetchall(),
                'outbox':db.execute('SELECT * FROM outbox WHERE task_id=%s', (identity,)).fetchall(),
                'binding':db.execute('SELECT * FROM desktop_app_tasks WHERE task_id=%s', (identity,)).fetchone()}


def wait_blocked(blocker, future):
    deadline = monotonic() + 4
    while monotonic() < deadline:
        with connection() as db:
            if db.execute('SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))', (blocker,)).fetchone():
                return
        if future.done():
            break
        Event().wait(0.01)
    raise AssertionError('No actual PostgreSQL blocker observed')


def revoke(environment):
    owner, user, device, *_ = environment
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas':[], 'revision':owner.get(path).json()['revision']}).raise_for_status()








