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

@pytest.mark.parametrize('channel,area,row', MATRIX)
@pytest.mark.parametrize('operation', ['check', 'read'])
def test_each_actual_authority_row_is_busy_without_output_or_adoption(readers, channel, area, row, operation):
    _, task, actors = readers
    actor = actors[channel]
    before = payload()

    def attempt():
        with connection(actor['id']) as db:
            return call(db, task, actor, operation, area)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            hold(blocker, actor, row)
            started = monotonic()
            future = pool.submit(attempt)
            with pytest.raises(HTTPException) as busy:
                future.result(timeout=2)
            elapsed = monotonic() - started
            assert busy.value.status_code == 503 and busy.value.headers == {'Retry-After': '1'}
            assert elapsed < 2 and payload() == before
    with connection(actor['id']) as db:
        if channel == 'legacy' and operation == 'read':
            with pytest.raises(HTTPException) as denied:
                call(db, task, actor, operation, area)
            assert denied.value.status_code == 403
        else:
            assert call(db, task, actor, operation, area) is (None if operation == 'check' else True)
    assert payload() == before
    evidence(f'matrix-{operation}-{channel}-{area}-{row}.json', {'elapsed_seconds': elapsed, 'status': 503,
             'authority_row': row, 'channel': channel, 'area': area, 'payload_unchanged': True})



@pytest.mark.parametrize('channel,row', [('browser', 'session'), ('mobile', 'session'), ('compose', 'login')])
@pytest.mark.parametrize('operation', ['check', 'read'])
def test_busy_savepoint_restores_usable_actor_and_releases_partial_authority(readers, channel, row, operation):
    _, task, actors = readers
    actor = actors[channel]
    busy_seen, finish = Event(), Event()

    def borrower():
        with connection(actor['id']) as db:
            before = db.execute('SELECT current_role role,lumen_uid() actor').fetchone()
            with pytest.raises(HTTPException) as busy:
                call(db, task, actor, operation, 'artifacts')
            assert busy.value.status_code == 503
            after = db.execute('SELECT current_role role,lumen_uid() actor,1 AS usable').fetchone()
            assert after['role'] == before['role'] == 'lumen_app' and after['actor'] == before['actor']
            assert after['usable'] == 1
            busy_seen.set()
            assert finish.wait(5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with connection() as blocker:
                hold(blocker, actor, row)
                future = pool.submit(borrower)
                assert busy_seen.wait(3)
                with connection() as probe:
                    assert probe.execute('SELECT id FROM users WHERE id=%s FOR UPDATE NOWAIT', (actor['id'],)).fetchone()
                    if actor.get('device_id'):
                        assert probe.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE NOWAIT', (actor['device_id'],)).fetchone()
        finally:
            finish.set()
        future.result(timeout=5)



@pytest.mark.parametrize('channel', ['browser', 'mobile', 'compose'])
@pytest.mark.parametrize('operation', ['check', 'read'])
def test_duplicate_csrf_identity_rows_are_all_prelocked(readers, channel, operation):
    from accounts import new_session
    from database import digest
    _, task, actors = readers
    actor = actors[channel]
    # CSRF is NOT UNIQUE. A legal duplicate identity is a DB edge fixture, not a QR claim.
    with connection() as db:
        token, _ = new_session(db, actor['id'])
        extra = digest(token)
        db.execute('UPDATE sessions SET csrf=%s,device_id=%s WHERE token_hash=%s',
                   (actor['csrf'], actor.get('device_id'), extra))
        if channel == 'compose':
            db.execute('''INSERT INTO desktop_app_logins(token_hash,user_id,device_id,challenge,origin,permissions_revision,app,consumed,session_hash)
                SELECT %s,user_id,device_id,challenge,origin,permissions_revision,app,true,%s
                FROM desktop_app_logins WHERE session_hash IN (SELECT token_hash FROM sessions WHERE csrf=%s) LIMIT 1''',
                       (digest(str(uuid4())), extra, actor['csrf']))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            if channel == 'compose':
                blocker.execute('SELECT token_hash FROM desktop_app_logins WHERE session_hash=%s FOR UPDATE', (extra,))
            else:
                blocker.execute('SELECT token_hash FROM sessions WHERE token_hash=%s FOR UPDATE', (extra,))

            def reader():
                with connection(actor['id']) as db:
                    return call(db, task, actor, operation, 'artifacts')

            with pytest.raises(HTTPException) as busy:
                pool.submit(reader).result(timeout=2)
            assert busy.value.status_code == 503
    with connection(actor['id']) as db:
        assert call(db, task, actor, operation, 'artifacts') is (None if operation == 'check' else True)
