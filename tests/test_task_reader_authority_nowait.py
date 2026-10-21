"""Issued credentials, real authority locks and the actual Mobile revoke route."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from fastapi import HTTPException
from server import desktop_app_tasks as bound
from server.db import connection
from server.devices import token_user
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


def test_actual_mobile_revoke_returns_busy_before_revoke_gate_is_released(published, monkeypatch):
    env, task, identity, data = published
    mobile, actor, token = mobile_session(env)
    with connection(actor['id']) as db:
        assert bound.read_result(db, task['id'], actor) is True
    before = payload()
    locked, release, reader_started = Event(), Event(), Event()
    pids = {}
    real_execute = psycopg.Connection.execute
    query = 'SELECT device_id FROM sessions WHERE revoke_hash=%s FOR UPDATE'

    def executing(db, statement, *args, **kwargs):
        cursor = real_execute(db, statement, *args, **kwargs)
        if statement == query:
            pids['revoke'] = db.info.backend_pid
            locked.set()
            assert release.wait(8)
        return cursor

    monkeypatch.setattr(psycopg.Connection, 'execute', executing)

    def reader():
        with connection(actor['id']) as db:
            pids['reader'] = db.info.backend_pid
            reader_started.set()
            return bound.read_result(db, task['id'], actor)

    def observed():
        with connection() as db:
            return db.execute('SELECT pid,pg_blocking_pids(pid) blockers,wait_event_type,wait_event '
                              'FROM pg_stat_activity WHERE pid=ANY(%s) ORDER BY pid', (list(pids.values()),)).fetchall()

    first = second = None
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            first = pool.submit(mobile.post, '/api/auth/mobile/revoke', json={'token': token})
            assert locked.wait(5), 'Actual issued-token route must hold its real Session-U'
            second = pool.submit(reader)
            assert reader_started.wait(5)
            deadline = monotonic() + 1
            while not second.done() and monotonic() < deadline:
                sleep(0.01)
            completed_before_release = second.done()
            initial = observed()
            release.set()
            cycle = []
            deadline = monotonic() + 1
            while not first.done() and not second.done() and monotonic() < deadline:
                cycle = observed()
                if all(any(row['pid'] == pid and other in row['blockers'] for row in cycle)
                       for pid, other in [(pids['reader'], pids['revoke']), (pids['revoke'], pids['reader'])]):
                    break
                sleep(0.01)
            reader_outcome, revoke_outcome = outcome(second), outcome(first)
            me = mobile.get('/api/me').status_code
            with pytest.raises(HTTPException) as stale:
                with connection(actor['id']) as db:
                    bound.read_result(db, task['id'], actor)
            unchanged = payload() == before
            evidence('issued-mobile-revoke.json', {
                'pids': pids, 'completed_before_revoke_release': completed_before_release,
                'initial_blockers': initial, 'cycle_observed': cycle, 'reader': reader_outcome,
                'revoke': revoke_outcome, 'me_after_revoke': me,
                'stale_principal': stale.value.status_code, 'payload_unchanged': unchanged,
                'published_file': str(identity), 'published_size': len(data),
                'real_statement': query, 'auth_or_guard_replaced': False,
            })
            assert revoke_outcome == {'status': 200} and me == 401 and stale.value.status_code == 403
            assert unchanged
            assert completed_before_release and reader_outcome == {'status': 503, 'headers': {'Retry-After': '1'}}, reader_outcome
        finally:
            release.set()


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


def call(db, task, actor, operation, area):
    return (bound.check_reader(db, actor, area=area) if operation == 'check'
            else bound.read_result(db, task['id'], actor, area=area))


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
            }).result(timeout=2)
            assert response.status_code == 503 and response.headers['Retry-After'] == '1'
            assert 'workspace_id' not in response.text and 'result' not in response.json()
            assert payload() == before
    assert owner.post('/api/tasks', json={'prompt': 'No partial response while authority is Busy',
                                        'idempotency_key': 'busy-once'}).status_code == 200


@pytest.mark.parametrize('writer', ['revoke', 'enrol', 'recover'])
def test_successful_reader_retains_authority_until_real_opposing_writer_finishes(published, writer):
    env, task, _, _ = published
    owner = env[0]
    if writer == 'revoke':
        client, actor, token = mobile_session(env)
        path, body = '/api/auth/mobile/revoke', {'token': token}
    elif writer == 'enrol':
        client, actor = owner, principal(owner)
        path, body = '/api/auth/mobile/enrol', {}
    else:
        import pyotp
        password = 'a sufficiently long test phrase'
        secret = owner.post('/api/security/totp/start', json={'password': password}).json()['secret']
        code = owner.post('/api/security/totp/activate', json={'password': password, 'code': pyotp.TOTP(secret).now()})
        code.raise_for_status()
        client, actor = phone(), principal(owner)
        path, body = '/api/auth/recover', {'email': env[1]['email'], 'code': code.json()['recovery_codes'][0],
                                         'password': 'A new synthetic recovery password'}
    before = payload()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(actor['id']) as db:
            assert bound.read_result(db, task['id'], actor) is True
            future = pool.submit(client.post, path, json=body)
            wait_blocked(db.info.backend_pid, future)
            assert not future.done()
        assert future.result(timeout=5).status_code == 200
    with pytest.raises(HTTPException) as denied:
        with connection(actor['id']) as db:
            bound.read_result(db, task['id'], actor)
    assert denied.value.status_code == 403 and payload() == before


@pytest.mark.parametrize('writer', ['enrol', 'recover'])
def test_real_reverse_order_writer_preheld_authority_causes_busy_then_preserves_recovery(published, monkeypatch, writer):
    env, task, _, _ = published
    owner = env[0]
    actor = principal(owner)
    if writer == 'enrol':
        client, path, body = owner, '/api/auth/mobile/enrol', {}
        query = 'SELECT device_id FROM sessions WHERE csrf=%s AND user_id=%s FOR UPDATE'
    else:
        import pyotp
        password = 'a sufficiently long test phrase'
        secret = owner.post('/api/security/totp/start', json={'password': password}).json()['secret']
        activated = owner.post('/api/security/totp/activate', json={'password': password, 'code': pyotp.TOTP(secret).now()})
        activated.raise_for_status()
        client, path = phone(), '/api/auth/recover'
        body = {'email': env[1]['email'], 'code': activated.json()['recovery_codes'][0],
                'password': 'Another synthetic recovery password'}
        query = 'SELECT id FROM users WHERE email=%s AND active FOR UPDATE'
    entered, release = Event(), Event()
    execute = psycopg.Connection.execute

    def pause_after_actual_lock(db, statement, *args, **kwargs):
        cursor = execute(db, statement, *args, **kwargs)
        if statement == query:
            entered.set()
            assert release.wait(5)
        return cursor

    monkeypatch.setattr(psycopg.Connection, 'execute', pause_after_actual_lock)
    before = payload()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(client.post, path, json=body)
        try:
            assert entered.wait(3)

            def reader():
                with connection(actor['id']) as db:
                    return bound.read_result(db, task['id'], actor)

            with pytest.raises(HTTPException) as busy:
                pool.submit(reader).result(timeout=2)
            assert busy.value.status_code == 503 and not future.done()
        finally:
            release.set()
        assert future.result(timeout=5).status_code == 200
    with pytest.raises(HTTPException) as denied:
        with connection(actor['id']) as db:
            bound.read_result(db, task['id'], actor)
    assert denied.value.status_code == 403 and payload() == before
    if writer == 'enrol':
        current = principal(owner)
        assert current['device_kind'] == 'mobile'
        with connection(current['id']) as db:
            assert bound.read_result(db, task['id'], current) is True


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'compose'])
@pytest.mark.parametrize('operation', ['check', 'read'])
def test_duplicate_csrf_identity_rows_are_all_prelocked(readers, channel, operation):
    from server.identity import new_session, digest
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


@pytest.mark.parametrize('channel,validator', [('compose', 'lumen_lock_desktop_session'), ('mobile', 'lumen_lock_mobile'), ('native', 'lumen_lock_desktop_device')])
def test_actual_original_validator_is_called_and_its_locks_are_retained(readers, channel, validator):
    _, _, actors = readers
    actor = actors[channel]
    with connection() as db:
        db.execute("SET LOCAL track_functions='all'")
        db.execute('SET LOCAL ROLE lumen_app')
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(actor['id']),))
        bound.check_reader(db, actor)
        # Reentrant validator rows remain held after the wrapper's normal savepoint.
        with connection() as probe:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                with probe.transaction():
                    probe.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE NOWAIT', (actor['device_id'],))
    with connection() as db:
        db.execute('SELECT pg_stat_clear_snapshot()')
        row = db.execute('SELECT calls FROM pg_stat_user_functions WHERE funcname=%s', (validator,)).fetchone()
    assert row and row['calls'] > 0, 'Real unchanged validator invocation must be observable'


def test_native_artifacts_only_does_not_gain_tasks_and_legacy_cannot_adopt_bound_task(readers):
    _, task, actors = readers
    actor = actors['native-artifacts']
    assert 'device_kind' not in actor and 'csrf' not in actor and actor['capabilities'] == ['artifacts']
    before = payload()
    with connection(actor['id']) as db:
        assert bound.read_result(db, task['id'], actor, area='artifacts') is True
        for denied_actor, area in [(actor, 'tasks'), (actors['legacy'], 'artifacts')]:
            with pytest.raises(HTTPException) as denied:
                bound.read_result(db, task['id'], denied_actor, area=area)
            assert denied.value.status_code == 403
            assert db.execute('SELECT current_role role,lumen_uid() actor').fetchone()['role'] == 'lumen_app'
    assert payload() == before


def test_fresh128_function_signature_security_and_real_execute_privileges(environment):
    actor = principal(environment[0])
    with connection() as db:
        row = db.execute("""SELECT p.oid,p.prosecdef,p.proconfig,pg_get_userbyid(p.proowner) owner,
            pg_get_function_identity_arguments(p.oid) arguments,pg_get_function_result(p.oid) result,
            has_function_privilege('lumen_app',p.oid,'EXECUTE') app,
            EXISTS(SELECT 1 FROM aclexplode(p.proacl) x WHERE x.grantee=0 AND x.privilege_type='EXECUTE') public
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='public' AND p.proname='lumen_lock_task_result_reader'""").fetchone()
        assert row['prosecdef'] and row['result'] == 'void' and row['owner'] == 'lumen'
        assert row['app'] and not row['public'] and row['proconfig'] == ['search_path=public, pg_temp']
        assert row['arguments'] == 'expected_origin text, reader_kind text, reader_device uuid, reader_csrf text, reader_area text'
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version='128_task_result_reader_nowait.sql'").fetchone()
        role = sql.Identifier('reader_probe_' + uuid4().hex)
        db.execute(sql.SQL('CREATE ROLE {}').format(role))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with db.transaction():
                db.execute(sql.SQL('SET LOCAL ROLE {}').format(role))
                db.execute("SELECT lumen_lock_task_result_reader('http://testserver','legacy',NULL,NULL,'artifacts')")
        db.execute(sql.SQL('DROP ROLE {}').format(role))
    with connection(actor['id']) as db:
        bound.check_reader(db, actor)
