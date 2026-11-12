from test_auth import account
from test_mobile_login import phone, start
from uuid import UUID, uuid4
import pytest
from server.db import connection
from server.data_ownership import DataOwner


@pytest.fixture
def mobile_storage(monkeypatch, tmp_path):
    """Tiny disposable upload storage, independent of the development disk reserve."""
    from server.db import migrate
    migrate()
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    with connection() as db:
        old = db.execute("SELECT budget_bytes,reserve_bytes,reserve_percent FROM storage_targets WHERE id='local-data'").fetchone()
        db.execute("UPDATE storage_targets SET budget_bytes=1048576,reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    try:
        yield
    finally:
        with connection() as db:
            db.execute("UPDATE storage_targets SET budget_bytes=%s,reserve_bytes=%s,reserve_percent=%s WHERE id='local-data'", (old['budget_bytes'],old['reserve_bytes'],old['reserve_percent']))


def paired_mobile():
    owner, user = account()
    ticket, body = start(owner)
    mobile = phone()
    assert mobile.post('/api/auth/mobile/claim', json=body).status_code == 200
    assert owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).status_code == 200
    response = mobile.post('/api/auth/mobile/exchange', json=body)
    assert response.status_code == 200
    mobile.headers['X-Lumen-CSRF'] = response.json()['csrf']
    return owner, user, mobile, ticket['id']


def test_mobile_is_a_retained_device_with_revocable_area_grants():
    owner, user, mobile, identity = paired_mobile()
    profile = mobile.get('/api/me').json()['user']
    assert profile.get('device_id') == identity
    device = next(d for d in owner.get('/api/devices').json() if d['id'] == identity)
    assert device['kind'] == 'mobile' and 'desktop' not in device['capabilities']
    path = '/api/devices/' + identity + '/data-access'
    current = owner.get(path).json()
    assert owner.put(path, json={'areas': ['notes'], 'revision': current['revision']}).status_code == 200
    assert mobile.get('/api/documents').status_code == 200
    for route in ['/api/devices', '/api/auth/mobile/sessions', '/api/vault/personal/versions', '/api/drive/inventory', '/api/search?q=xy']:
        assert mobile.get(route).status_code == 403, route
    retired = str(uuid4())
    for route in ['/api/drive/inventory?workspace='+retired, '/api/search?workspace='+retired+'&q=x']:
        response = mobile.get(route)
        assert response.status_code == 410 and set(response.json()) == {'detail'}, response.text
    assert owner.delete('/api/auth/mobile/sessions/' + identity).status_code == 200
    assert mobile.get('/api/me').status_code == 401
    assert next(d for d in owner.get('/api/devices').json() if d['id'] == identity)['revoked']


def test_mobile_password_login_is_bound_without_changing_browser_login():
    owner, user = account()
    mobile = phone()
    r = mobile.post('/api/auth/mobile/password', json={'email':user['email'], 'password':'a sufficiently long test phrase'})
    assert r.status_code == 200, r.text
    assert mobile.get('/api/me').json()['user']['device_id']
    assert 'device_id' not in owner.get('/api/me').json()['user']


def test_notes_only_rejects_memory_creation_and_indirect_context():
    owner, user, mobile, identity = paired_mobile()
    path = '/api/devices/' + identity + '/data-access'
    owner.put(path, json={'areas':['notes','tasks'], 'revision':owner.get(path).json()['revision']})
    payload = {'title':'Private memory', 'body':'synthetic', 'kind':'memory'}
    assert mobile.post('/api/documents', json={**payload, 'workspace_id':str(uuid4())}).status_code == 422
    assert mobile.post('/api/documents', json=payload).status_code == 403
    memory = owner.post('/api/documents', json=payload).json()
    assert mobile.get('/api/documents/'+memory['id']).status_code == 403
    assert mobile.get('/api/documents/not-a-uuid').status_code == 404
    request = dict(prompt='Summarize',kind='assistant',idempotency_key=str(uuid4()),context_ids=[memory['id']])
    assert mobile.post('/api/tasks',json=request).status_code == 403
    assert mobile.put(path,json={'areas':['notes','drive'],'revision':2}).status_code == 403
    assert owner.put('/api/devices/'+identity+'/permissions',json={'capabilities':['desktop']}).status_code == 422


def test_mobile_note_retry_is_safe_after_lost_response_and_later_edit():
    owner, user, mobile, _ = paired_mobile()
    payload = dict( title='Once',body='one',operation_id=str(uuid4()))
    first = mobile.post('/api/documents',json=payload)
    assert first.status_code == 200, first.text
    note = first.json()
    assert mobile.post('/api/documents',json=payload).json()['id'] == note['id']
    changed = {**payload, 'body':'different'}
    assert mobile.post('/api/documents',json=changed).status_code == 409
    edit = dict(revision=note['revision'],title='Once',body='two',operation_id=str(uuid4()))
    second = mobile.patch('/api/documents/'+note['id'],json=edit).json()
    assert second['body'] == 'two'
    assert owner.patch('/api/documents/'+note['id'],json=dict(revision=second['revision'],title='Once',body='three')).status_code == 200
    retry = mobile.patch('/api/documents/'+note['id'],json=edit)
    assert retry.status_code == 200 and retry.json()['body'] == 'three'
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Once'").fetchone()['n'] == 1


def test_revoke_receipt_only_revokes_its_own_session():
    owner, user, mobile, identity = paired_mobile()
    token = mobile.post('/api/auth/mobile/revocation', json={}).json()['revoke_token']
    other = phone()
    assert other.post('/api/auth/mobile/password', json={'email':user['email'], 'password':'a sufficiently long test phrase'}).status_code == 200
    receipt = phone()
    receipt.cookies.set('lumen_session', token)
    assert receipt.get('/api/me').status_code == 401
    for _ in range(2):
        assert receipt.post('/api/auth/mobile/revoke', json={'token':token}).status_code == 200
    assert mobile.get('/api/me').status_code == 401
    assert other.get('/api/me').status_code == 200
    assert owner.get('/api/me').status_code == 200


def test_upload_retry_after_new_mobile_login_is_same_file(mobile_storage):
    owner, user, mobile, identity = paired_mobile()
    payload = {'request_id':str(uuid4())}
    first = mobile.post('/api/files', data=payload, files={'file':('once.txt',b'one','text/plain')})
    assert first.status_code == 200, first.text
    owner.delete('/api/auth/mobile/sessions/'+identity)
    new = phone()
    login = new.post('/api/auth/mobile/password', json={'email':user['email'], 'password':'a sufficiently long test phrase'})
    new.headers['X-Lumen-CSRF'] = login.json()['csrf']
    retry = new.post('/api/files', data=payload, files={'file':('once.txt',b'one','text/plain')})
    assert retry.status_code == 200, retry.text
    assert retry.json()['id'] == first.json()['id']


def test_mobile_ai_catalogue_and_expired_session_fail_closed():
    import pytest
    from fastapi import HTTPException
    from server import assistant_tools, mobile_devices
    owner, user, mobile, identity = paired_mobile()
    path = '/api/devices/'+identity+'/data-access'
    owner.put(path,json={'areas':['notes','tasks'], 'revision':owner.get(path).json()['revision']})
    task = dict(actor_id=user['id'], data_owner=DataOwner(user['id']),tool_device_id=identity)
    names = {tool['name'] for tool in assistant_tools.catalogue(task)}
    assert 'lumen_notes_read' in names and 'lumen_weather_forecast' in names
    assert not names & {'lumen_memory_read','lumen_vault_entries','lumen_files_search','lumen_devices_list','lumen_projects_list'}
    with connection() as db:
        db.execute("UPDATE sessions SET expires=now()-interval '1 minute' WHERE device_id=%s", (identity,))
    with pytest.raises(RuntimeError):
        mobile_devices.task_scope(task)
    with pytest.raises(HTTPException):
        with connection(user['id']) as db:
            mobile_devices.lock(db, dict(id=user['id'],device_id=identity,device_kind='mobile'), 'notes')
    assert next(d for d in owner.get('/api/devices').json() if d['id']==identity)['revoked']


def test_drive_does_not_leak_photo_area_or_foreign_account(mobile_storage):
    from test_photos import upload
    owner, user, mobile, identity = paired_mobile()
    photo = upload(owner,DataOwner(user['id']))
    other, stranger = account()
    path = '/api/devices/'+identity+'/data-access'
    owner.put(path,json={'areas':['drive'], 'revision':owner.get(path).json()['revision']})
    inventory = mobile.get('/api/drive/inventory')
    assert inventory.status_code == 200
    assert inventory.json()['items'] == [] and inventory.json()['folders'] == []
    browse = mobile.get('/api/drive/browse')
    assert browse.status_code == 200 and browse.json()['items'] == [] and browse.json()['folders'] == []
    assert mobile.get('/api/files/'+photo['id']+'/content').status_code == 403
    assert mobile.get('/api/drive/inventory',params={'workspace':str(uuid4())}).status_code == 410
    foreign = upload(other, DataOwner(stranger['id']))
    assert mobile.get('/api/files/'+foreign['id']+'/content').status_code == 404
    assert mobile.post('/api/files',data={'folder':photo['folder_id']},files={'file':('secret.png',b'x','image/png')}).status_code == 403


def test_revoked_during_upload_cannot_commit(monkeypatch, mobile_storage):
    from fastapi import HTTPException
    from server import files, mobile_devices
    from server.storage import Objects, target
    from server.drive_uploads import identity as upload_identity
    owner, user, mobile, identity = paired_mobile()
    request_id = uuid4()
    actor = dict(id=user['id'],device_kind='mobile',device_id=UUID(identity))
    file_id = upload_identity(actor, DataOwner(user['id']), request_id)
    run = files.run_in_threadpool
    lock = mobile_devices.lock
    phases = []

    async def revoke_after_staging(publish, source):
        # Auth and body staging finished; publish has not acquired its device row lock.
        assert publish.__name__ == 'publish'
        source.seek(0)
        assert source.read() == b'test'
        source.seek(0)
        phases.append('staged')
        assert owner.delete('/api/auth/mobile/sessions/'+identity).status_code == 200
        phases.append('revoked')
        return await run(publish, source)

    def original_guard(db, actor, area):
        assert phases == ['staged', 'revoked']
        assert str(actor['device_id']) == identity and area == 'drive'
        phases.append('guard')
        return lock(db, actor, area)

    monkeypatch.setattr(files, 'run_in_threadpool', revoke_after_staging)
    monkeypatch.setattr(mobile_devices, 'lock', original_guard)
    monkeypatch.setattr(Objects, 'put', lambda *args: pytest.fail('Revoked upload reached object publication'))
    result = mobile.post('/api/files',data={'request_id':str(request_id)},files={'file':('revoke.txt',b'test','text/plain')})
    assert result.status_code == 403, result.text
    assert phases == ['staged', 'revoked', 'guard']
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM files WHERE name='revoke.txt'").fetchone()
        assert not db.execute('SELECT 1 FROM files WHERE id=%s', (file_id,)).fetchone()
    with pytest.raises(HTTPException) as error:
        Objects(target(category='data')).open(str(file_id))
    assert error.value.status_code == 404


def test_mobile_publish_lock_orders_commit_before_waiting_revocation(monkeypatch, mobile_storage):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic
    from server import mobile_devices
    from server.storage import Objects
    owner, user, mobile, identity = paired_mobile()
    written, release = Event(), Event()
    put, lock = Objects.put, mobile_devices.lock
    publishers = []

    def capture_guard(db, actor, area):
        lock(db, actor, area)
        if str(actor.get('device_id')) == identity:
            publishers.append(db.info.backend_pid)

    def hold_after_put(store, key, source):
        put(store, key, source)
        written.set()
        assert release.wait(5)

    monkeypatch.setattr(mobile_devices, 'lock', capture_guard)
    monkeypatch.setattr(Objects, 'put', hold_after_put)
    with ThreadPoolExecutor(max_workers=2) as pool:
        upload = pool.submit(mobile.post, '/api/files', data={'request_id':str(uuid4())},
                             files={'file':('ordered.txt',b'keep','text/plain')})
        try:
            assert written.wait(5) and len(publishers) == 1
            revoke = pool.submit(owner.delete, '/api/auth/mobile/sessions/'+identity)
            deadline = monotonic() + 4
            blocked = None
            while monotonic() < deadline:
                with connection() as db:
                    blocked = db.execute("""SELECT pid FROM pg_stat_activity
                        WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))
                        AND query LIKE 'UPDATE devices SET revoked=true%%'""", (publishers[0],)).fetchone()
                if blocked:
                    break
                release.wait(0.01)
            assert blocked and not revoke.done(), 'Revocation must wait for the acquired publish lock'
            with connection(user['id']) as db:
                assert not db.execute("SELECT 1 FROM files WHERE name='ordered.txt'").fetchone()
            with connection() as db:
                assert not db.execute('SELECT revoked FROM devices WHERE id=%s', (UUID(identity),)).fetchone()['revoked']
        finally:
            release.set()
        result = upload.result(timeout=5)
        revoked = revoke.result(timeout=5)
    assert result.status_code == 200, result.text
    assert revoked.status_code == 200, revoked.text
    assert owner.get('/api/files/'+result.json()['id']+'/content').content == b'keep'
    assert next(d for d in owner.get('/api/devices').json() if d['id']==identity)['revoked']
    assert mobile.get('/api/me').status_code == 401
    assert mobile.post('/api/files',files={'file':('after-revoke.txt',b'no','text/plain')}).status_code == 401
    with connection(user['id']) as db:
        assert not db.execute("SELECT 1 FROM files WHERE name='after-revoke.txt'").fetchone()


def test_failed_mobile_bind_does_not_leave_browser_session():
    owner, user = account()
    with connection() as db:
        db.execute("INSERT INTO devices(id,user_id,name,token_hash) SELECT gen_random_uuid(),%s,'synthetic',gen_random_uuid()::text FROM generate_series(1,20)",(user['id'],))
        count = db.execute('SELECT count(*) n FROM sessions WHERE user_id=%s',(user['id'],)).fetchone()['n']
    mobile = phone()
    assert mobile.post('/api/auth/mobile/password',json={'email':user['email'],'password':'a sufficiently long test phrase'}).status_code == 409
    assert mobile.get('/api/me').status_code == 401
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM sessions WHERE user_id=%s',(user['id'],)).fetchone()['n'] == count


def test_parallel_mobile_upload_retries_cannot_delete_committed_blob(monkeypatch, mobile_storage):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from server.storage import Objects
    owner, user, mobile, _ = paired_mobile()
    written, release = Event(), Event()
    put = Objects.put
    def slow_put(store,key,source):
        put(store,key,source); written.set()
        assert release.wait(10)
    monkeypatch.setattr(Objects,'put',slow_put)
    def send():
        client = phone()
        client.cookies.update(mobile.cookies); client.headers.update(mobile.headers)
        return client.post('/api/files',data=payload,files={'file':('parallel.txt',b'keep','text/plain')})
    payload = {'request_id':str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send)
        try:
            assert written.wait(10)
            assert pool.submit(send).result(timeout=10).status_code == 503
        finally:
            release.set()
        response = first.result(timeout=10)
    assert response.status_code == 200, response.text
    assert send().json()['id'] == response.json()['id']
    assert mobile.get('/api/files/'+response.json()['id']+'/content').content == b'keep'


def test_legacy_qr_session_migration_preserves_identity_and_expires_safely():
    from pathlib import Path
    owner, user = account()
    identity = uuid4()
    with connection() as db:
        db.execute('UPDATE sessions SET mobile_id=%s WHERE user_id=%s', (identity,user['id']))
        sql = Path(__file__).parents[1].joinpath('server/migrations/103_mobile_device_scopes.sql').read_text()
        db.execute(sql[sql.index('INSERT INTO devices'):sql.index('CREATE FUNCTION')])
        device = db.execute('SELECT * FROM devices WHERE id=%s', (identity,)).fetchone()
        session = db.execute('SELECT * FROM sessions WHERE user_id=%s', (user['id'],)).fetchone()
        assert device['kind']=='mobile' and not device['revoked'] and 'desktop' not in device['capabilities']
        assert session['device_id']==identity and device['token_hash'].startswith('mobile-session:')
    assert owner.get('/api/me').json()['user']['device_id'] == str(identity)
    assert owner.get('/api/devices').status_code == 403


def test_mobile_learning_respects_memory_grant_and_live_withdrawal(monkeypatch):
    from server.memory_learner import learn
    from test_memory_learner import completed, submit
    owner, user, mobile, identity = paired_mobile()
    prefs = owner.get('/api/memory/preferences').json()
    owner.put('/api/memory/preferences',json=dict(prefs,enabled=True,learn=True))
    calls=[]
    def respond(task,context,check):
        check();calls.append(True)
        return submit(task,[])
    monkeypatch.setattr('server.engine.respond',respond)
    task=completed(mobile,user,'A synthetic observation')
    learn(task)
    assert len(calls)==1
    path='/api/devices/'+identity+'/data-access'
    def withdraw(task,context,check):
        owner.put(path,json={'areas':['tasks','notes'],'revision':owner.get(path).json()['revision']})
        check()
    monkeypatch.setattr('server.engine.respond',withdraw)
    task=completed(mobile,user,'Synthetic withdrawal')
    learn(task)
    with connection() as db:
        assert db.execute('SELECT memory_learning FROM tasks WHERE id=%s',(task['id'],)).fetchone()['memory_learning']=='failed'
    learn(completed(mobile,user,'No memory grant'))
    assert len(calls)==1
