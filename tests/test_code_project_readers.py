"""Actual issued credentials and PostgreSQL locks; synthetic private result fixtures."""
import hashlib
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server import code_project_results as results, code_project_storage as snapshots
from test_auth import account
from test_code_project_runs import case, start, running, native_device, grant_native, wait_origin_lock
from test_mobile_login import phone


def publish(case):
    run = start(case); running(run)
    files = {'main.py': 'value=2\n'}
    digest = hashlib.sha256(snapshots.encode(files)).hexdigest()
    def receipt(operation, code):
        output = 'Synthetic reader-fixture receipt: ' + operation
        return dict(operation=operation, exit_code=code, output=output,
                    output_sha256=hashlib.sha256(output.encode()).hexdigest(),
                    before_sha256=run['base_snapshot']['sha256'], after_sha256=digest,
                    duration_ms=1, profile='coding-offline-single-process/1')
    diff, test = receipt('diff', 1), receipt('test_python', 0)
    # Setup uses the real private finalizer; this is not the full publication qualification.
    with connection(case[1]['id']) as db:
        value = results.finalize(db, run['task_id'], run['generation'], files, diff, test)
    return case, run, value, files, diff, test


@pytest.fixture
def saved(case):
    return publish(case)


def credential(case, channel, areas=('code', 'artifacts'), application='code'):
    owner, user = case[:2]
    if channel == 'browser':
        return owner, owner.get('/api/me').json()['user'], None
    if channel == 'mobile':
        client = phone()
        response = client.post('/api/auth/mobile/password', json={
            'email': user['email'], 'password': 'a sufficiently long test phrase'})
        response.raise_for_status()
        client.headers['X-Lumen-CSRF'] = response.json()['csrf']
        profile = client.get('/api/me').json()['user']
        grant_native(owner, profile['device_id'], list(areas))
        return client, client.get('/api/me').json()['user'], response.json()['revoke_token']
    device = native_device(owner, list(areas))
    if channel == 'native':
        from server.devices import token_user
        profile = token_user(device['token'])
        assert not {'csrf', 'device_kind', 'desktop_app'} & profile.keys()
        return TestClient(app, headers={'Authorization': 'Bearer ' + device['token']}), profile, None
    verifier = secrets.token_urlsafe(32)
    native = TestClient(app, headers={'Authorization': 'Bearer ' + device['token']})
    ticket = native.post('/bridge/apps/session-ticket', json={
        'challenge': hashlib.sha256(verifier.encode()).hexdigest(), 'app': application})
    ticket.raise_for_status()
    client = phone()
    response = client.post('/api/auth/desktop/exchange', json={
        'ticket': ticket.json()['ticket'], 'verifier': verifier,
        'user_id': str(user['id']), 'device_id': device['id'], 'app': application})
    response.raise_for_status()
    client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    profile = client.get('/api/me').json()['user']
    assert profile['desktop_app'] == application and profile['capabilities'] == [application]
    return client, profile, None


def latest(saved, user):
    case = saved[0]
    with connection(user['id']) as db:
        return results.latest(db, case[4]['id'], case[4]['revision'], user)


def state(db):
    return db.execute("SELECT current_role role,lumen_uid()::text actor,current_setting('lumen.reader_probe',true) probe").fetchone()


def expiry(db, user, delay=0):
    return db.execute("UPDATE sessions SET expires=clock_timestamp()+(%s * interval '1 second') WHERE user_id=%s AND csrf=%s RETURNING expires",
                      (delay, user['id'], user['csrf'])).fetchone()['expires']


def elapsed(db, deadline):
    until = time.monotonic() + 4
    while time.monotonic() < until:
        if db.execute('SELECT clock_timestamp()>%s AS expired', (deadline,)).fetchone()['expired']:
            return
        time.sleep(.01)
    raise AssertionError('Actual session deadline not reached')


def test_latest_native_missing_code_does_not_return_real_result(saved):
    _, user, _ = credential(saved[0], 'native')
    grant_native(saved[0][0], user['device_id'], ['artifacts'])
    with pytest.raises(HTTPException) as denied:
        latest(saved, user)
    assert denied.value.status_code == 403


def test_latest_expired_exact_browser_does_not_return_real_result(saved):
    _, user, _ = credential(saved[0], 'browser')
    with connection() as db:
        expiry(db, user, -1)
    with pytest.raises(HTTPException) as denied:
        latest(saved, user)
    assert denied.value.status_code == 403


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'native', 'code'])
@pytest.mark.parametrize('result', [False, True], ids=['source-code-only', 'result-code-artifacts'])
def test_current_reader_uses_real_channel_without_tasks(saved, channel, result):
    client, user, _ = credential(saved[0], channel, ['code', 'artifacts'] if result else ['code'])
    if channel != 'browser':
        assert 'tasks' not in user['capabilities']
    with connection(user['id']) as db:
        before = state(db)
        results.current_reader(db, user, result=result)
        assert state(db) == before
    if result:
        assert latest(saved, user)['files'] == saved[3]
    if channel == 'code':
        assert user['capabilities'] == ['code']
        assert client.get('/api/files/' + saved[2]['artifact_id']).status_code == 403


@pytest.mark.parametrize('channel', ['mobile', 'native', 'code'])
@pytest.mark.parametrize('loss', ['code', 'artifacts', 'revoked', 'foreign', 'kind'])
def test_sql_device_authority_is_current_and_owned(saved, channel, loss):
    _, user, _ = credential(saved[0], channel)
    with connection() as db:
        if loss in ('code', 'artifacts'):
            db.execute('UPDATE devices SET capabilities=array_remove(capabilities,%s) WHERE id=%s', (loss, user['device_id']))
        elif loss == 'revoked':
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (user['device_id'],))
        elif loss == 'foreign':
            db.execute('UPDATE devices SET user_id=%s WHERE id=%s', (saved[0][3]['id'], user['device_id']))
        else:
            db.execute("UPDATE devices SET kind=%s WHERE id=%s", ('desktop' if channel == 'mobile' else 'mobile', user['device_id']))
    with connection(user['id']) as db:
        before = state(db)
        with pytest.raises(HTTPException) as denied:
            results.current_reader(db, user, result=True)
        assert denied.value.status_code == 403 and state(db) == before


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'code'])
@pytest.mark.parametrize('loss', ['expired', 'deleted'])
def test_exact_session_required_even_with_another_live_session(saved, channel, loss):
    from server.identity import new_session
    _, user, _ = credential(saved[0], channel)
    with connection() as db:
        token, other_csrf = new_session(db, user['id'])
        if channel == 'mobile':
            db.execute('UPDATE sessions SET device_id=%s WHERE csrf=%s', (user['device_id'], other_csrf))
        if loss == 'expired':
            expiry(db, user, -1)
        else:
            db.execute('DELETE FROM sessions WHERE user_id=%s AND csrf=%s', (user['id'], user['csrf']))
        assert db.execute('SELECT 1 FROM sessions WHERE csrf=%s AND expires>clock_timestamp()', (other_csrf,)).fetchone()
    with pytest.raises(HTTPException) as denied:
        latest(saved, user)
    assert denied.value.status_code == 403


@pytest.mark.parametrize('change', ['origin', 'revision', 'wrong-app', 'inactive'])
def test_code_sql121_denial_restores_actor_and_usable_transaction(saved, monkeypatch, change):
    _, user, _ = credential(saved[0], 'code')
    if change == 'origin':
        monkeypatch.setenv('LUMEN_ORIGIN', 'https://foreign.invalid')
    else:
        with connection() as db:
            if change == 'revision':
                db.execute('UPDATE desktop_app_logins SET permissions_revision=permissions_revision+1 WHERE device_id=%s', (user['device_id'],))
            elif change == 'wrong-app':
                db.execute("UPDATE desktop_app_logins SET app='notes' WHERE device_id=%s", (user['device_id'],))
            else:
                db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
    with connection(user['id']) as db:
        db.execute("SELECT set_config('lumen.reader_probe','unchanged',true)")
        before = state(db)
        with pytest.raises(HTTPException) as denied:
            results.current_reader(db, user, result=True)
        assert denied.value.status_code == 403 and state(db) == before
        assert db.execute('SELECT 1 AS usable').fetchone()['usable'] == 1


@pytest.mark.parametrize('change', ['id-only', 'empty-csrf', 'device-null', 'browser-kind', 'native-id-device', 'native-kind', 'native-csrf', 'app-only', 'wrong-app'])
def test_partial_or_mixed_principal_is_not_reclassified(saved, change):
    _, browser, _ = credential(saved[0], 'browser')
    _, native, _ = credential(saved[0], 'native')
    users = {
        'id-only': {'id': browser['id']},
        'empty-csrf': dict(browser, csrf=''),
        'device-null': dict(browser, device_id=None),
        'browser-kind': dict(browser, device_kind='mobile'),
        'native-id-device': {'id': native['id'], 'device_id': native['device_id']},
        'native-kind': dict(native, device_kind='desktop'),
        'native-csrf': dict(native, csrf=''),
        'app-only': dict(native, desktop_app='code'),
        'wrong-app': dict(browser, desktop_app='notes'),
    }
    with connection(browser['id']) as db:
        before = state(db)
        with pytest.raises(HTTPException) as denied:
            results.current_reader(db, users[change])
        assert denied.value.status_code == 403 and state(db) == before


def test_borrowed_actor_role_uid_and_real_wrong_app_are_rejected(saved):
    _, user, _ = credential(saved[0], 'browser')
    for actor in (None, saved[0][3]['id']):
        with connection(actor) as db:
            before = state(db)
            with pytest.raises(HTTPException) as denied:
                results.current_reader(db, user)
            assert denied.value.status_code == 403 and state(db) == before
    _, notes, _ = credential(saved[0], 'code', ['notes', 'code', 'artifacts'], application='notes')
    with pytest.raises(HTTPException) as denied:
        latest(saved, notes)
    assert denied.value.status_code == 403


@pytest.mark.parametrize('method,path', [('GET', '/api/code-library/{identity}/coding-source'),
                                       ('POST', '/api/code-library/{identity}/coding-source'),
                                       ('GET', '/api/code-library/{identity}/coding-result')])
def test_real_code_cookie_new_paths_remain_http403(saved, method, path):
    from fastapi import FastAPI, Depends
    from server.auth import current_user
    client, _, _ = credential(saved[0], 'code')
    probe = FastAPI()
    def unopened(user=Depends(current_user)):
        raise AssertionError('The unchanged Code whitelist must deny before this test-only route')
    probe.add_api_route(path, unopened, methods=[method])
    isolated = TestClient(probe, headers={'Origin': 'http://testserver'}, cookies=client.cookies)
    response = isolated.request(method, path.replace('{identity}', saved[0][4]['id']), headers={'X-Lumen-CSRF': client.headers['X-Lumen-CSRF']})
    assert response.status_code == 403


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'code'])
def test_latest_rechecks_expiry_after_actual_entry_wait(saved, channel):
    _, user, _ = credential(saved[0], channel)
    with connection() as db:
        deadline = expiry(db, user, .6)
    def attempt():
        try:
            latest(saved, user)
            return 200
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE', (saved[0][4]['id'],))
            pending = pool.submit(attempt)
            observed = wait_origin_lock(blocker.info.backend_pid, pending)
            observed_at = blocker.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            assert observed_at < deadline
            elapsed(blocker, deadline)
            expired_at = blocker.execute('SELECT clock_timestamp() AS at').fetchone()['at']
            assert not pending.done()
        assert pending.result(timeout=5) == 403
    print({'current_reader': channel, 'deadline': str(deadline), 'observed_wait': str(observed_at),
           'expired_while_blocked': str(expired_at), 'actual_entry_wait': bool(observed), 'outcome': 403})


@pytest.mark.parametrize('phase', ['object-read', 'dto-ready'])
@pytest.mark.parametrize('channel', ['browser', 'mobile', 'code'])
def test_latest_rechecks_after_actual_object_bytes_and_dto(saved, monkeypatch, channel, phase):
    from server import storage
    _, user, _ = credential(saved[0], channel)
    with connection() as db:
        deadline = expiry(db, user, .3)
    with connection(user['id']) as db:
        if phase == 'dto-ready':
            original = results.read
            def read(*args):
                value = original(*args)
                assert value['files'] == saved[3]
                elapsed(db, deadline)
                return value
            monkeypatch.setattr(results, 'read', read)
        else:
            original = storage.Objects.open
            @contextmanager
            def opened(store, key):
                with original(store, key) as source:
                    if key != saved[2]['artifact_id']:
                        yield source
                    else:
                        class ActualBytes:
                            def read(self, count):
                                value = source.read(count)
                                assert json.loads(value)['state'] == 'completed'
                                elapsed(db, deadline)
                                return value
                        yield ActualBytes()
            monkeypatch.setattr(storage.Objects, 'open', opened)
        with pytest.raises(HTTPException) as denied:
            results.latest(db, saved[0][4]['id'], saved[0][4]['revision'], user)
        assert denied.value.status_code == 403


def authority(db, user, resource, mode):
    queries = {
        'user': ('SELECT id FROM users WHERE id=%s', (user['id'],)),
        'device': ('SELECT id FROM devices WHERE id=%s', (user.get('device_id'),)),
        'session': ('SELECT token_hash FROM sessions WHERE user_id=%s AND csrf=%s', (user['id'], user.get('csrf'))),
        'login': ('''SELECT a.token_hash FROM desktop_app_logins a JOIN sessions s ON s.token_hash=a.session_hash
                     WHERE s.user_id=%s AND s.csrf=%s''', (user['id'], user.get('csrf'))),
    }
    query, args = queries[resource]
    action, _, option = mode.partition(' ')
    clause = ' FOR ' + action + (' OF a' if resource == 'login' else '') + (' ' + option if option else '')
    return db.execute(query + clause, args).fetchone()


@pytest.mark.parametrize('resource', ['user', 'device', 'session', 'login'])
def test_all_code_authorities_nowait_and_partial_rollback_leave_outer_actor_usable(saved, resource):
    _, user, _ = credential(saved[0], 'code')
    order = ['user', 'device', 'session', 'login']
    with connection() as blocker:
        assert authority(blocker, user, resource, 'UPDATE')
        with connection(user['id']) as db:
            db.execute("SET LOCAL statement_timeout='1s'")
            db.execute("SELECT set_config('lumen.reader_probe','unchanged',true)")
            before = state(db)
            started = time.monotonic()
            with pytest.raises(HTTPException) as denied:
                results.current_reader(db, user, result=True)
            assert denied.value.status_code == 503 and time.monotonic() - started < 1
            assert state(db) == before and db.execute('SELECT 1 AS usable').fetchone()['usable'] == 1
            # All earlier successful locks belonged to the rolled-back attempt, not the outer actor.
            with connection() as observer:
                observer.execute("SET LOCAL lock_timeout='500ms'")
                for prior in order[:order.index(resource)]:
                    assert authority(observer, user, prior, 'UPDATE NOWAIT')
    assert latest(saved, user)['files'] == saved[3]


@pytest.mark.parametrize('resource', ['user', 'device', 'session', 'login'])
def test_success_retains_each_code_authority_until_outer_commit(saved, resource):
    _, user, _ = credential(saved[0], 'code')
    def update():
        with connection() as writer:
            assert authority(writer, user, resource, 'UPDATE')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(user['id']) as db:
            results.current_reader(db, user, result=True)
            pending = pool.submit(update)
            wait_origin_lock(db.info.backend_pid, pending)
            assert not pending.done()
            assert results.latest(db, saved[0][4]['id'], 1, user)['files'] == saved[3]
        pending.result(timeout=5)


def actual_writer(saved, operation):
    case = saved[0]
    if operation == 'enrol':
        client, user, _ = credential(case, 'browser')
        return user, lambda: client.post('/api/auth/mobile/enrol').status_code, 'user'
    client, user, receipt = credential(case, 'mobile')
    if operation == 'revoke':
        return user, lambda: phone().post('/api/auth/mobile/revoke', json={'token': receipt}).status_code, 'device'
    from server.identity import digest
    code = secrets.token_hex(12).upper()
    with connection() as db:
        db.execute('INSERT INTO recovery_codes VALUES(%s,%s)', (user['id'], digest(code)))
    body = {'email': user['email'], 'code': code, 'password': 'synthetic replacement passphrase'}
    return user, lambda: phone().post('/api/auth/recover', json=body).status_code, 'session'


@pytest.mark.parametrize('operation', ['revoke', 'enrol', 'recover'])
def test_real_writer_first_reader_fails_busy_without_inversion_or_partial_locks(saved, operation):
    user, write, held = actual_writer(saved, operation)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            # SHARE lets the new reader reach the writer's earlier incompatible authority.
            assert authority(blocker, user, held, 'SHARE')
            pending = pool.submit(write)
            wait_origin_lock(blocker.info.backend_pid, pending)
            with connection(user['id']) as db:
                db.execute("SET LOCAL statement_timeout='1s'")
                db.execute("SELECT set_config('lumen.reader_probe','unchanged',true)")
                before = state(db)
                started = time.monotonic()
                with pytest.raises(HTTPException) as denied:
                    results.current_reader(db, user, result=True)
                assert denied.value.status_code == 503 and time.monotonic() - started < 1
                assert state(db) == before
                with connection() as observer:
                    waiting = observer.execute('''SELECT pg_blocking_pids(pid) blockers FROM pg_stat_activity
                        WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))''', (blocker.info.backend_pid,)).fetchone()
                    assert waiting and db.info.backend_pid not in waiting['blockers']
                assert not pending.done()
        assert pending.result(timeout=5) == 200
    with pytest.raises(HTTPException) as denied:
        latest(saved, user)
    assert denied.value.status_code == 403


@pytest.mark.parametrize('operation', ['revoke', 'enrol', 'recover'])
def test_real_reader_first_writer_waits_then_next_request_denies(saved, operation):
    user, write, _ = actual_writer(saved, operation)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(user['id']) as db:
            results.current_reader(db, user, result=True)
            pending = pool.submit(write)
            wait_origin_lock(db.info.backend_pid, pending)
            assert results.latest(db, saved[0][4]['id'], 1, user)['files'] == saved[3]
            assert not pending.done()
        assert pending.result(timeout=5) == 200
    with pytest.raises(HTTPException) as denied:
        latest(saved, user)
    assert denied.value.status_code == 403


@pytest.mark.parametrize('channel', ['browser', 'mobile', 'native', 'code'])
def test_successful_reader_retains_real_logout_or_grant_withdrawal(saved, channel):
    client, user, _ = credential(saved[0], channel)
    def withdraw():
        if channel == 'native':
            grant_native(saved[0][0], user['device_id'], ['artifacts'])
            return 200
        return client.post('/api/auth/logout').status_code
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection(user['id']) as db:
            results.current_reader(db, user, result=True)
            pending = pool.submit(withdraw)
            wait_origin_lock(db.info.backend_pid, pending)
            assert not pending.done()
        assert pending.result(timeout=5) == 200
    with pytest.raises(HTTPException) as denied:
        latest(saved, user)
    assert denied.value.status_code == 403


def test_current_native_reader_cannot_restore_revoked_original_publication(case):
    from server.devices import token_user
    device = native_device(case[0], ['code', 'tasks', 'artifacts'])
    original = token_user(device['token'])
    local = (case[0], original, *case[2:])
    value = publish(local)
    grant_native(case[0], device['id'], ['code', 'artifacts'])
    current = token_user(device['token'])
    assert 'tasks' not in current['capabilities']
    # A current read grant does not restore the run's original permission revision.
    with pytest.raises(HTTPException) as denied:
        latest(value, current)
    assert denied.value.status_code == 403
    with connection(current['id']) as db:
        with pytest.raises(HTTPException) as denied:
            results.finalize(db, value[1]['task_id'], value[1]['generation'], value[3], value[4], value[5])
        assert denied.value.status_code == 403


@pytest.mark.parametrize('mode,status', [('foreign', 404), ('archived', 409), ('revision', 409)])
def test_latest_keeps_private_entry_and_revision_semantics(saved, mode, status):
    _, user, _ = credential(saved[0], 'browser')
    revision = 1
    if mode == 'foreign':
        user = saved[0][2].get('/api/me').json()['user']
    elif mode == 'archived':
        with connection() as db:
            db.execute('UPDATE code_library SET archived=true WHERE id=%s', (saved[0][4]['id'],))
    else:
        revision = 2
    with connection(user['id']) as db:
        with pytest.raises(HTTPException) as denied:
            results.latest(db, saved[0][4]['id'], revision, user)
        assert denied.value.status_code == status


def test_latest_denies_missing_code_before_held_entry_lock(saved):
    _, user, _ = credential(saved[0], 'native')
    grant_native(saved[0][0], user['device_id'], ['artifacts'])
    def attempt():
        try:
            latest(saved, user)
            return 200
        except HTTPException as error:
            return error.status_code
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM code_library WHERE id=%s FOR UPDATE', (saved[0][4]['id'],))
            pending = pool.submit(attempt)
            try:
                outcome = pending.result(timeout=1)
            finally:
                blocker.rollback()
    assert outcome == 403
