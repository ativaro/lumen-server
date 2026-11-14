"""Issued credentials, real authority locks and the actual Mobile revoke route."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from fastapi import HTTPException
from database import connection
from paired_mcp import token_user
from test_desktop_app_tasks import environment
from test_desktop_app_scopes import app_client
from test_desktop_compose_artifact_reads import published
from test_desktop_compose_pause import principal, wait_blocked
from test_mobile_login import phone, start


def mobile_session(environment):
    owner = environment[0]
    ticket, body = start(owner)
    mobile = phone()
    mobile.post('/api/auth/mobile/claim', json=body).raise_for_status()
    owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).raise_for_status()
    response = mobile.post('/api/auth/mobile/exchange', json=body)
    response.raise_for_status()
    mobile.headers['X-Lumen-CSRF'] = response.json()['csrf']
    actor = principal(mobile)
    assert actor['device_kind'] == 'mobile'
    return mobile, actor, response.json()['revoke_token']


def payload():
    with connection() as db:
        rows = {table: db.execute('SELECT to_jsonb(r) value FROM ' + table +
                                 ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts',
                              'files', 'events', 'storage_objects', 'storage_gc')}
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def evidence(name, value):
    if directory := os.getenv('NOWAIT_EVIDENCE'):
        with (Path(directory) / name).open('x') as file:
            file.write(json.dumps(value, indent=2, default=str) + '\n')


def outcome(future):
    try:
        value = future.result(timeout=10)
        return {'status': value.status_code} if hasattr(value, 'status_code') else {'bound': value}
    except HTTPException as error:
        return {'status': error.status_code, 'headers': error.headers}
    except psycopg.Error as error:
        return {'sqlstate': error.sqlstate, 'type': type(error).__name__}


def held(statement, *params):
    """Holds the native writer's first lock (same statement and order) on a separate backend."""
    db = psycopg.connect(os.environ['LUMEN_DATABASE_URL'])
    db.execute(statement, params)
    return db




@pytest.fixture
def readers(published):
    env, task, _, _ = published
    owner, user, device, native, *_ = env
    path = '/api/devices/' + device['id'] + '/data-access'
    owner.put(path, json={'areas': ['translate', 'tasks', 'artifacts'],
                         'revision': owner.get(path).json()['revision']}).raise_for_status()
    compose = app_client(native, user, device, 'compose')
    _, mobile, _ = mobile_session(env)
    extra = owner.post('/api/devices', json={'name': 'Only current artifacts', 'capabilities': []}).json()
    path = '/api/devices/' + extra['id'] + '/data-access'
    owner.put(path, json={'areas': ['artifacts'], 'revision': owner.get(path).json()['revision']}).raise_for_status()
    return env, task, {'browser': principal(owner), 'compose': principal(compose),
                       'mobile': mobile, 'native': token_user(device['token']),
                       'native-artifacts': token_user(extra['token']), 'legacy': {'id': user['id']}}


CHANNELS = [('browser', area) for area in ('tasks', 'artifacts')]
CHANNELS += [('compose', area) for area in ('tasks', 'artifacts')]
CHANNELS += [('mobile', area) for area in ('tasks', 'artifacts')]
CHANNELS += [('native', area) for area in ('tasks', 'artifacts')]
CHANNELS += [('native-artifacts', 'artifacts'), ('legacy', 'tasks'), ('legacy', 'artifacts')]
MATRIX = [(channel, area, row) for channel, area in CHANNELS
          for row in (['user'] + ([] if channel in ('browser', 'legacy') else ['device']) +
                      (['session'] if channel in ('browser', 'compose', 'mobile') else []) +
                      (['login'] if channel == 'compose' else []))]


def hold(db, actor, row):
    if row == 'user':
        db.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (actor['id'],)).fetchone()
    elif row == 'device':
        db.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE', (actor['device_id'],)).fetchone()
    elif row == 'session':
        db.execute('SELECT token_hash FROM sessions WHERE user_id=%s AND csrf=%s '
                   'AND device_id IS NOT DISTINCT FROM %s FOR UPDATE',
                   (actor['id'], actor['csrf'], actor.get('device_id'))).fetchall()
    else:
        db.execute('SELECT token_hash FROM desktop_app_logins WHERE user_id=%s AND device_id=%s '
                   'AND session_hash IN (SELECT token_hash FROM sessions WHERE csrf=%s) FOR UPDATE',
                   (actor['id'], actor['device_id'], actor['csrf'])).fetchall()








def test_actual_http_task_response_busy_has_retry_header_and_no_partial_task_or_event(published):
    env, _, _, _ = published
    owner = env[0]
    actor = principal(owner)
    before = payload()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            hold(blocker, actor, 'session')
            response = pool.submit(owner.post, '/api/tasks', json={
                'prompt': 'No partial response while authority is Busy', 'idempotency_key': 'busy-once',
            }).result(timeout=8)  # the native owner waits its short lock budget before it answers busy
            assert response.status_code == 503 and response.headers['Retry-After'] == '1'
            assert 'workspace_id' not in response.text and 'result' not in response.json()
            assert payload() == before
    assert owner.post('/api/tasks', json={'prompt': 'No partial response while authority is Busy',
                                        'idempotency_key': 'busy-once'}).status_code == 200


# Restored after the R26 cleanup: these tests exercise the native owner.







