"""Exact published Compose bytes under a real current reader, without route activation."""
import asyncio
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request
from server import files, file_ranges
from server.app import app
from server.db import connection
from server.data_ownership import DataOwner
from server.devices import token_user
from test_auth import account
from test_desktop_app_tasks import environment as environment, queued
from test_desktop_app_scopes import app_client
from test_desktop_compose_pause import principal, wait_blocked, expose_corrupt_bound_row


@pytest.fixture
def published(environment, monkeypatch, tmp_path, request):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    from test_result_artifact_saves import native_environment
    native_environment(request.getfixturevalue('rust_server'))  # devices2: /bridge/artifacts is native
    task, _ = queued(environment)
    data = ('Current published result: Grüezi 世界\n' * 10000).encode()
    with connection(environment[1]['id']) as db:
        task = db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *",
                          (data.decode(), task['id'])).fetchone()
        identity = files.result_artifact(db, task, data.decode())
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (identity, task['id']))
    return environment, task, identity, data


def grant(environment, areas, device=None):
    owner = environment[0]
    path = '/api/devices/' + (device or environment[2])['id'] + '/data-access'
    owner.put(path, json=dict(areas=areas, revision=owner.get(path).json()['revision'])).raise_for_status()


def snapshot():
    with connection() as db:
        return {table: db.execute('SELECT to_jsonb(r) value FROM ' + table + ' r ORDER BY to_jsonb(r)::text').fetchall()
                for table in ('tasks', 'outbox', 'desktop_app_tasks', 'desktop_app_task_inserts',
                              'files', 'events', 'storage_objects', 'storage_gc')}


def request(headers=()):
    return Request({'type':'http', 'method':'GET', 'headers':[(k.encode(), v.encode()) for k,v in headers]})


def consume(response):
    async def read():
        return b''.join([chunk async for chunk in response.body_iterator])
    return asyncio.run(read())


@pytest.mark.parametrize('reader', ['browser', 'fresh-compose', 'second-compose', 'native-artifacts'])
def test_current_real_readers_receive_same_exact_result_without_rebinding(published, reader):
    env, task, identity, data = published
    if reader == 'browser':
        actor = principal(env[0])
        with connection() as db:
            db.execute('DELETE FROM sessions WHERE csrf=%s', (principal(env[4])['csrf'],))
    elif reader == 'native-artifacts':
        grant(env, ['artifacts'])
        actor = token_user(env[2]['token'])
    else:
        device, native = env[2], env[3]
        if reader == 'second-compose':
            device = env[0].post('/api/devices', json=dict(name='Lumen separate reader')).json()
            grant(env, ['translate'], device)
            native = TestClient(app, headers={'Authorization':'Bearer ' + device['token']})
        client = app_client(native, env[1], device, 'compose')
        actor = principal(client)
        assert client.get('/api/files/' + str(identity) + '/content').status_code == 403
    before = snapshot()
    row = files.metadata(identity, actor)
    assert row['id'] == identity and row['purpose'] == 'task_result' and row['version'] == 1
    assert not {'session_hash', 'contract_hash', 'desktop_app_tasks'} & row.keys()
    assert consume(files.download(identity, user=actor, request=request())) == data
    assert snapshot() == before


@pytest.mark.parametrize('reader', ['browser', 'native'])
def test_real_http_ranges_etag_no_store_and_if_range(published, reader):
    env, _, identity, data = published
    if reader == 'native':
        grant(env, ['artifacts'])
    client = env[0] if reader == 'browser' else env[3]
    path = ('/api/files/' + str(identity) + '/content' if reader == 'browser'
            else '/bridge/artifacts/' + str(identity))
    etag = '"' + hashlib.sha256(data).hexdigest() + '"'
    for value, expected in [('bytes=7-19', data[7:20]), ('bytes=-11', data[-11:]), ('bytes=370000-', data[370000:])]:
        response = client.get(path, headers={'Range':value, 'If-Range':etag})
        assert response.status_code == 206 and response.content == expected
        assert response.headers['etag'] == etag and response.headers['cache-control'] == 'no-store'
    full = client.get(path, headers={'Range':'bytes=7-19', 'If-Range':'"other"'})
    assert full.status_code == 200 and full.content == data
    invalid = client.get(path, headers={'Range':'bytes=99999999-'})
    assert invalid.status_code == 416 and invalid.headers['content-range'] == 'bytes */' + str(len(data))


@pytest.mark.parametrize('handler', [files.file_record, files.metadata, files.file_access, files.activity, files.versions, files.download])
def test_wrong_real_app_cannot_read_result_through_any_file_handler(published, handler):
    env, _, identity, _ = published
    grant(env, ['translate', 'notes'])
    actor = principal(app_client(env[3], env[1], env[2], 'notes'))
    with pytest.raises(HTTPException) as error:
        handler(identity, user=actor)
    assert error.value.status_code == 403


@pytest.mark.parametrize('change', ['session', 'expiry', 'grant', 'revoked'])
def test_current_reader_loss_denies_before_headers_or_range_size(published, change):
    env, _, identity, _ = published
    actor = principal(env[4])
    if change == 'grant':
        grant(env, [])
    else:
        with connection() as db:
            if change == 'session': db.execute('DELETE FROM sessions WHERE csrf=%s', (actor['csrf'],))
            elif change == 'expiry': db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (actor['csrf'],))
            else: db.execute('UPDATE devices SET revoked=true WHERE id=%s', (actor['device_id'],))
    before = snapshot()
    with pytest.raises(HTTPException) as error:
        files.download(identity, user=actor, request=request([('range','bytes=99999999-')]))
    assert error.value.status_code == 403 and 'Content-Range' not in (error.value.headers or {})
    assert snapshot() == before


def test_foreign_editor_never_inherits_private_result_read_rights(published):
    env, task, identity, _ = published
    stranger, person = account()
    assert env[0].get('/api/files/' + str(identity) + '/content').status_code == 200
    assert stranger.get('/api/files/' + str(identity)).status_code == 404
    scope = expose_corrupt_bound_row(task, env[1], person)
    with connection() as db:
        db.execute('UPDATE files SET data_owner=%s WHERE id=%s', (scope, identity))
    with connection(person['id']) as db:
        assert db.execute('SELECT id FROM files WHERE id=%s', (identity,)).fetchone()
    before = snapshot()
    response = stranger.get('/api/files/' + str(identity) + '/content')
    assert response.status_code == 403 and snapshot() == before


@pytest.mark.parametrize('field,value', [('family',uuid4()), ('purpose','user'), ('version',2),
                                      ('current',False), ('trashed',True), ('sha256','0'*64),
                                      ('size',1), ('mime','text/plain'), ('author_id',uuid4())])
def test_bound_result_file_contract_is_checked_before_metadata(published, field, value):
    env, _, identity, _ = published
    if field == 'author_id':
        _, person = account(); value = person['id']
    from psycopg import sql
    with connection() as db:
        db.execute(sql.SQL('UPDATE files SET {}=%s WHERE id=%s').format(sql.Identifier(field)), (value, identity))
    with pytest.raises(HTTPException) as error:
        files.metadata(identity, principal(env[0]))
    assert error.value.status_code in (403,404,409)


@pytest.mark.parametrize('change', ['generation', 'mapping', 'replacement', 'proof'])
def test_task_provenance_and_exact_artifact_pointer_never_fall_back(published, change):
    env, task, identity, _ = published
    if change == 'replacement':
        replacement=files.immutable_file(uuid4(),task['data_owner'],principal(env[0]),'Lumen other file',b'Other file','text/markdown')
    with connection() as db:
        if change == 'generation': db.execute('UPDATE tasks SET generation=2 WHERE id=%s', (task['id'],))
        elif change == 'mapping': db.execute('UPDATE tasks SET artifact_id=NULL WHERE id=%s', (task['id'],))
        elif change == 'replacement': db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (replacement['id'],task['id']))
        else: db.execute("UPDATE desktop_app_tasks SET origin='https://wrong.invalid' WHERE task_id=%s", (task['id'],))
    with pytest.raises(HTTPException) as error:
        files.metadata(identity, principal(env[0]))
    assert error.value.status_code in (403,404,409)
    if change == 'replacement':
        with pytest.raises(HTTPException) as error: files.metadata(replacement['id'],principal(env[0]))
        assert error.value.status_code in (403,404,409)


def test_bound_versions_do_not_expand_into_an_unrelated_family_sibling(published):
    env, task, identity, _ = published
    other=files.immutable_file(uuid4(),task['data_owner'],principal(env[0]),'Lumen unrelated file',b'Other version')
    with connection() as db:
        db.execute('UPDATE files SET family=%s,version=2 WHERE id=%s',(identity,other['id']))
    assert [row['id'] for row in files.versions(identity,principal(env[0]))]==[identity]


def test_download_checks_actual_local_bytes_before_releasing_even_a_small_range(published):
    env, _, identity, data = published
    from server.storage import Objects, target
    with connection() as db:
        row = db.execute('SELECT storage_target,coalesce(storage_key,id::text) key FROM files WHERE id=%s', (identity,)).fetchone()
    store = Objects(target(row['storage_target']))
    with store.directory() as directory:
        import os
        fd = os.open(store.key(row['key']), os.O_WRONLY | os.O_TRUNC, dir_fd=directory)
        with os.fdopen(fd,'wb') as output: output.write(b'X' * len(data))
    with pytest.raises(HTTPException) as error:
        files.download(identity, user=principal(env[0]), request=request([('range','bytes=0-3')]))
    assert error.value.status_code == 409


@pytest.mark.parametrize('change', ['expiry', 'acl'])
def test_real_file_row_wait_rechecks_before_payload(published, change):
    env, _, identity, _ = published
    actor = principal(env[4])
    if change == 'expiry':
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s", (actor['csrf'],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM files WHERE id=%s FOR UPDATE', (identity,))
            attempt = pool.submit(files.metadata, identity, actor)
            wait_blocked(blocker.info.backend_pid, attempt)
            if change == 'expiry': Event().wait(1.05)
            else:
                # Native reader authority locks may already be held; change the actual file ACL via its row.
                _, person = account()
                blocker.execute('UPDATE files SET data_owner=%s WHERE id=%s', (DataOwner(person['id']), identity))
        with pytest.raises(HTTPException) as error: attempt.result(timeout=5)
    assert error.value.status_code in (403,404,409)


def test_real_current_reader_guard_wait_does_not_retain_revoked_grant(published):
    env, _, identity, _ = published
    actor=principal(env[4])
    before=snapshot()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM devices WHERE id=%s FOR UPDATE',(actor['device_id'],))
            attempt=pool.submit(files.metadata,identity,actor)
            # No metadata is released while authority is Busy.
            with pytest.raises(HTTPException) as busy: attempt.result(timeout=2)
            assert busy.value.status_code==503 and snapshot()==before
            blocker.execute("UPDATE devices SET capabilities='{}',permissions_revision=permissions_revision+1 WHERE id=%s",(actor['device_id'],))
        with pytest.raises(HTTPException) as error: files.metadata(identity,actor)
    assert error.value.status_code==403


def test_authorized_read_holds_real_revocation_only_through_short_payload_transaction(published):
    env, _, identity, _ = published
    actor=principal(env[4])
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM files WHERE id=%s FOR UPDATE',(identity,))
            attempt=pool.submit(files.metadata,identity,actor)
            wait_blocked(blocker.info.backend_pid,attempt)
            with connection() as db:
                reader=db.execute('SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid))',(blocker.info.backend_pid,)).fetchone()['pid']
            removal=pool.submit(grant,env,[])
            wait_blocked(reader,removal)
            with connection() as db:
                assert db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND %s=ANY(pg_blocking_pids(pid)) AND wait_event_type='Lock' AND wait_event IN ('transactionid','tuple')",(reader,)).fetchone()
        assert attempt.result(timeout=5)['id']==identity
        removal.result(timeout=5)
    with pytest.raises(HTTPException) as error: files.metadata(identity,actor)
    assert error.value.status_code==403


def test_revocation_is_not_blocked_by_slow_object_io_and_precedes_any_response(published, monkeypatch):
    env, _, identity, _ = published
    actor = principal(env[4]); entered=Event(); release=Event()
    from server.storage import Objects
    original = Objects.open
    opened = []
    class Slow(io.BufferedIOBase):
        def __init__(self, source): self.source=source
        def read(self, count=-1):
            entered.set(); assert release.wait(5)
            return self.source.read(count)
        def seek(self, *args): return self.source.seek(*args)
        def close(self): self.source.close(); super().close()
    def opening(store,key):
        value=Slow(original(store,key)); opened.append(value); return value
    monkeypatch.setattr(Objects, 'open', opening)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt=pool.submit(files.download, identity, False, actor, request())
        try:
            assert entered.wait(3), 'Bound bytes must actually be verified before a response exists'
            grant(env, [])
        finally: release.set()
        with pytest.raises(HTTPException) as error: attempt.result(timeout=5)
    assert error.value.status_code == 403 and all(source.closed for source in opened)


def test_slow_read_after_first_sent_chunk_cannot_release_next_chunk_after_revoke(published, monkeypatch):
    env, _, identity, data = published
    actor=principal(env[4]); waiting=Event(); release=Event(); sent=[]; sources=[]
    original=file_ranges.response
    class Slow:
        def __init__(self, source): self.source=source; self.reads=0
        def seek(self, *args): return self.source.seek(*args)
        def read(self, count):
            self.reads+=1
            if self.reads==2: waiting.set(); assert release.wait(5)
            return self.source.read(count)
        def close(self): self.source.close()
    def response(source,*args,**kwargs):
        slow=Slow(source); sources.append(slow)
        return original(slow,*args,**kwargs)
    monkeypatch.setattr(file_ranges,'response',response)
    output=files.download(identity, user=actor, request=request())
    async def stream():
        async def send(message): sent.append(message)
        async def receive(): raise AssertionError('ASGI2.4 streaming does not read a disconnect task')
        await output({'type':'http','asgi':{'spec_version':'2.4'}},receive,send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        attempt=pool.submit(asyncio.run, stream())
        try:
            assert waiting.wait(3)
            assert sent[0]['type']=='http.response.start' and sent[0]['status']==200
            assert b''.join(m.get('body',b'') for m in sent)==data[:128*1024]
            grant(env, [])
        finally: release.set()
        with pytest.raises(HTTPException) as error: attempt.result(timeout=5)
    assert error.value.status_code==403
    assert b''.join(m.get('body',b'') for m in sent)==data[:128*1024]
    assert all(source.source.closed for source in sources)


def test_existing_legacy_and_previous_handoff_result_files_keep_exact_downloads(published):
    env, _, _, _ = published
    from server.jobs import submit, TaskRequest
    actor=principal(env[0])
    task=submit(TaskRequest(prompt='Legacy assistant', idempotency_key=str(uuid4())), actor)
    with connection(env[1]['id']) as db:
        first=files.result_artifact(db,task,'Legacy generation one')
        db.execute("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)",
                   (uuid4(),task['id'],task['data_owner'],first,str(uuid4()),'a'*64))
        task={**task,'generation':2}
        second=files.result_artifact(db,task,'Legacy generation two')
        db.execute("UPDATE tasks SET artifact_id=%s,generation=2,state='completed',result='Legacy generation two' WHERE id=%s", (second,task['id']))
    assert consume(files.download(first,user=actor,request=request()))==b'Legacy generation one'
    assert consume(files.download(second,user=actor,request=request()))==b'Legacy generation two'


def test_hidden_foreign_bound_pointer_does_not_reclassify_visible_ordinary_file(published):
    env, task, _, _ = published
    actor=principal(env[0])
    visible=files.immutable_file(uuid4(),task['data_owner'],actor,'Lumen visible ordinary file',b'Already visible own bytes')
    assert files.metadata(visible['id'],actor)['purpose']=='user'
    from test_desktop_app_session import paired
    owner, person, device, native=paired()
    foreign=(owner,person,device,native)
    grant(foreign,['translate'])
    client=app_client(native,person,device,'compose')
    hidden,_=queued((*foreign,client,principal(client)))
    with connection() as db:
        # One deliberately corrupt fixture pointer; no public writer/exploit is claimed.
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s',(visible['id'],hidden['id']))
    with connection(actor['id']) as db:
        assert db.execute('SELECT id FROM tasks WHERE id=%s',(hidden['id'],)).fetchone() is None
    before=snapshot()
    with pytest.raises(HTTPException) as error: files.metadata(visible['id'],actor)
    assert error.value.status_code==403 and str(hidden['id']) not in error.value.detail
    assert snapshot()==before


@pytest.mark.parametrize('retained_handoff',[False,True])
def test_legacy_pointer_is_rechecked_after_actual_task_row_wait(published,retained_handoff):
    env, task, _, _ = published
    actor=principal(env[0])
    from server.jobs import submit,TaskRequest
    legacy=submit(TaskRequest(prompt='Legacy pointer fixture',idempotency_key=str(uuid4())),actor)
    with connection(actor['id']) as db:
        old=files.result_artifact(db,legacy,'Old legacy result')
        db.execute("UPDATE tasks SET state='completed',result='Old legacy result',artifact_id=%s WHERE id=%s",(old,legacy['id']))
    other=files.immutable_file(uuid4(),task['data_owner'],actor,'Lumen replacement pointer',b'Replacement')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('SELECT id FROM tasks WHERE id=%s FOR UPDATE',(legacy['id'],))
            attempt=pool.submit(files.metadata,old,actor)
            wait_blocked(blocker.info.backend_pid,attempt)
            if retained_handoff:
                blocker.execute("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)",
                                (uuid4(),legacy['id'],legacy['data_owner'],old,str(uuid4()),'b'*64))
            blocker.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s',(other['id'],legacy['id']))
        if retained_handoff:
            assert attempt.result(timeout=5)['id']==old
        else:
            with pytest.raises(HTTPException) as error: attempt.result(timeout=5)
            assert error.value.status_code in (403,404,409)


def classification_query(query):
    return isinstance(query,str) and 'FROM lumen_file_task_bindings(' in query


def test_id_only_classification_uses_protected_role_and_restores_actual_actor(published,monkeypatch):
    env, task, _, _ = published
    actor=dict(principal(env[0]),role='not_a_database_role',database_role='also_not_a_role',actor_id=uuid4())
    ordinary=files.immutable_file(uuid4(),task['data_owner'],actor,'Lumen classification scope',b'Visible')
    with connection(actor['id']) as db:
        execute=db.execute; captured=[]
        before=execute("SELECT current_role role,session_user login,current_setting('lumen.user_id',true) actor").fetchone()
        def observed(query,params=None,**kwargs):
            if classification_query(query):
                captured.append(execute("SELECT current_role role,current_setting('lumen.user_id',true) actor").fetchone())
            return execute(query,params,**kwargs)
        monkeypatch.setattr(db,'execute',observed)
        row,bound=files._read_file(db,ordinary['id'],actor)
        after=execute("SELECT current_role role,session_user login,current_setting('lumen.user_id',true) actor").fetchone()
        assert row['id']==ordinary['id'] and bound is False
        assert before==after and before['role']=='lumen_app' and before['actor']==str(actor['id'])
        assert captured==[dict(role='lumen_app',actor=str(actor['id']))]
        function=execute("SELECT prosecdef,proconfig,proowner::regrole::text owner FROM pg_proc WHERE oid='lumen_file_task_bindings(uuid)'::regprocedure").fetchone()
        assert function['prosecdef'] and function['owner']==before['login']
        assert 'search_path=public, pg_temp' in function['proconfig']


def test_failed_classification_restores_role_guc_and_outer_transaction(published,monkeypatch):
    env, task, _, _ = published
    actor=principal(env[0])
    ordinary=files.immutable_file(uuid4(),task['data_owner'],actor,'Lumen classification failure',b'Visible')
    from psycopg.errors import DivisionByZero
    with connection(actor['id']) as db:
        execute=db.execute; fail=True
        before=execute("SELECT current_role role,current_setting('lumen.user_id',true) actor").fetchone()
        def failing(query,params=None,**kwargs):
            nonlocal fail
            if fail and classification_query(query):
                fail=False
                return execute('SELECT 1/0')
            return execute(query,params,**kwargs)
        monkeypatch.setattr(db,'execute',failing)
        with pytest.raises(DivisionByZero): files._read_file(db,ordinary['id'],actor)
        assert execute("SELECT current_role role,current_setting('lumen.user_id',true) actor").fetchone()==before
        assert files._read_file(db,ordinary['id'],actor)[0]['id']==ordinary['id']


def test_actual_classification_nonmatches_use_indexes_without_forcing_planner(published,monkeypatch,tmp_path):
    env, task, _, _ = published
    actor=principal(env[0])
    ordinary=files.immutable_file(uuid4(),task['data_owner'],actor,'Lumen index nonmatch',b'Visible')
    history=[(uuid4(),uuid4()) for _ in range(1024)]
    with connection() as db:
        cursor=db.cursor()
        cursor.executemany("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,purpose) VALUES(%s,%s,%s,%s,'text/markdown',0,%s,%s,'task_result')",
                           [(file,task['data_owner'],actor['id'],'Lumen synthetic history '+str(file),hashlib.sha256(b'').hexdigest(),file) for _,file in history])
        cursor.executemany("INSERT INTO tasks(id,conversation_id,data_owner,actor_id,title,prompt,kind,state,idempotency_key,request_hash,artifact_id) VALUES(%s,%s,%s,%s,'Lumen synthetic history','Synthetic artifact index history','summary','completed',%s,%s,%s)",
                           [(job,job,task['data_owner'],actor['id'],str(job),'c'*64,file) for job,file in history])
        cursor.executemany("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)",
                           [(uuid4(),job,task['data_owner'],file,str(job),'d'*64) for job,file in history])
        db.execute('ANALYZE tasks'); db.execute('ANALYZE handoffs')
    queries=[]
    with connection(actor['id']) as db:
        execute=db.execute
        def observed(query,params=None,**kwargs):
            if classification_query(query):
                state=execute("SELECT current_role role,current_setting('lumen.user_id',true) actor").fetchone()
                queries.append((query,params,state))
            return execute(query,params,**kwargs)
        monkeypatch.setattr(db,'execute',observed)
        assert files._read_file(db,ordinary['id'],actor)[0]['id']==ordinary['id']
    import json
    plans=[]
    with connection() as db:
        assert db.execute('SHOW enable_seqscan').fetchone()['enable_seqscan']=='on'
        assert db.execute('SHOW enable_indexscan').fetchone()['enable_indexscan']=='on'
        assert len(queries)==1
        # EXPLAIN the exact stored function body; SECURITY DEFINER is not inlined.
        query=db.execute("SELECT prosrc FROM pg_proc WHERE oid='lumen_file_task_bindings(uuid)'::regprocedure").fetchone()['prosrc']
        query=query.replace('=identity','=%s')
        params=(ordinary['id'],)*query.count('%s')
        plan=db.execute('EXPLAIN (ANALYZE,BUFFERS,FORMAT JSON) '+query,params).fetchone()['QUERY PLAN'][0]
        plans.append(dict(query=query,actual_classification_state=queries[0][2],plan=plan))
    (tmp_path/'classification-query-plans.json').write_text(json.dumps(dict(history_rows=1024,enable_seqscan='on',enable_indexscan='on',plans=plans),indent=2)+'\n')
    def nodes(plan):
        yield plan
        for child in plan.get('Plans',[]): yield from nodes(child)
    tree=list(nodes(plans[0]['plan']['Plan']))
    assert plans[0]['plan']['Plan']['Actual Rows']==0
    for index in ['tasks_artifact_read_idx','handoffs_artifact_read_idx']:
        assert any(node.get('Index Name')==index and node['Actual Loops']>0 for node in tree), plans
    assert not any(node['Node Type']=='Seq Scan' and node['Actual Loops']>0 and node.get('Relation Name') in ('tasks','handoffs') for node in tree)


def test_hidden_bound_handoff_is_not_masked_by_visible_legacy_direct_reference(published):
    env, task, _, _ = published
    actor=principal(env[0])
    from server.jobs import submit,TaskRequest
    visible=files.immutable_file(uuid4(),task['data_owner'],actor,'Lumen mixed reference file',b'Already visible own bytes')
    legacy=submit(TaskRequest(prompt='Visible legacy direct reference',idempotency_key=str(uuid4())),actor)
    from test_desktop_app_session import paired
    owner,person,device,native=paired()
    foreign=(owner,person,device,native)
    grant(foreign,['translate'])
    client=app_client(native,person,device,'compose')
    hidden,_=queued((*foreign,client,principal(client)))
    with connection() as db:
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s',(visible['id'],legacy['id']))
        # Deliberately inconsistent stored relation, not a claim about a public writer.
        db.execute("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)",
                   (uuid4(),hidden['id'],hidden['data_owner'],visible['id'],str(uuid4()),'e'*64))
    with connection(actor['id']) as db:
        assert db.execute('SELECT id FROM tasks WHERE id=%s',(hidden['id'],)).fetchone() is None
        assert db.execute('SELECT task_id FROM handoffs WHERE task_id=%s',(hidden['id'],)).fetchone() is None
    before=snapshot()
    with pytest.raises(HTTPException) as error: files.metadata(visible['id'],actor)
    assert error.value.status_code==404 and str(hidden['id']) not in error.value.detail
    assert snapshot()==before


def test_same_task_in_direct_and_handoff_reference_is_deduplicated(published):
    env,task,identity,data=published
    actor=principal(env[0])
    with connection() as db:
        db.execute("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES(%s,%s,%s,2,'server','server','',%s,%s,%s)",
                   (uuid4(),task['id'],task['data_owner'],identity,str(uuid4()),'f'*64))
    before=snapshot()
    assert files.metadata(identity,actor)['id']==identity
    assert consume(files.download(identity,user=actor,request=request()))==data
    assert snapshot()==before
