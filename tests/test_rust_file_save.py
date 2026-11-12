"""Native app-result saves preserve reader authority and independent user copies."""
import hashlib
import io
from uuid import uuid4

import pytest
from server import files
from server.data_ownership import DataOwner
from server.db import connection
from test_result_artifact_saves import source as source, copy_row, native_environment
from test_desktop_app_tasks import environment as environment
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_compose_pdf_jobs import ready as ready


def test_bound_save_and_receipt_keep_user_changes(source,rust_server):
    result = rust_server.post(source.path,headers=auth(source.owner))
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved['id'] == str(source.copy) and saved['sha256'] == hashlib.sha256(source.data).hexdigest()
    assert source.owner.get('/api/files/'+saved['id']+'/content').content == source.data
    assert source.owner.post(source.path,json={}).json() == saved
    source.owner.patch('/api/files/'+saved['id'],json={'name':'My name.md','revision':1,'trashed':True}).raise_for_status()
    before = copy_row(source)
    assert rust_server.post(source.path,headers=auth(source.owner)).json() == source.owner.get('/api/files/'+saved['id']).json()
    assert copy_row(source) == before
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s",(str(source.copy),)).fetchone()['n']==1
        db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s",(source.task['id'],))
    assert rust_server.post(source.path,headers=auth(source.owner)).status_code == 403


def test_bound_save_exact_size_and_unbound_app_large_file(source,rust_server):
    _,identity = source.publish(b'B'*(2*1024**2))
    response = rust_server.post('/api/files/'+str(identity)+'/save',headers=auth(source.owner))
    assert response.status_code == 200, response.text
    assert response.json()['size'] == 2*1024**2
    data = b'Unbound app data\n'*140000
    original = files.immutable_file(uuid4(),DataOwner(source.user['id']),{'id':source.user['id']},'Large app',data,purpose='context')
    response = rust_server.post('/api/files/'+str(original['id'])+'/save',headers=auth(source.owner))
    assert response.status_code == 200, response.text
    assert source.owner.get('/api/files/'+response.json()['id']+'/content').content == data
    assert rust_server.post('/api/files/'+response.json()['id']+'/save',headers=auth(source.owner)).json() == response.json()


@pytest.mark.parametrize('fault',['hash','owner_busy','wrong_receipt','wrong_reservation','name_collision','other_unique'])
def test_save_publication_guards(source,rust_server,fault):
    if fault in ('wrong_receipt','other_unique','name_collision'):
        original = files.immutable_file(uuid4(),DataOwner(source.user['id']),{'id':source.user['id']},source.row['name'] if fault=='name_collision' else 'Other',b'keep')
        with connection() as db:
            if fault=='wrong_receipt':
                db.execute('UPDATE files SET id=%s WHERE id=%s',(source.copy,original['id']))
            elif fault=='other_unique':
                db.execute('UPDATE files SET family=%s WHERE id=%s',(source.copy,original['id']))
    if fault=='hash':
        with connection() as db:
            db.execute('UPDATE files SET sha256=%s WHERE id=%s',('0'*64,source.identity))
    if fault=='wrong_reservation':
        files.Objects(files.storage_target(category='data')).put(str(source.copy),io.BytesIO(b'keep reserved'))
    with connection() as db:
        if fault=='owner_busy':
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(DataOwner(source.user['id'])),))
        result = rust_server.post(source.path,headers=auth(source.owner))
    assert result.status_code == {'owner_busy':503,'name_collision':200}.get(fault,409), result.text
    if fault=='name_collision':
        assert ' · '+str(source.copy)[:8] in result.json()['name']
        assert source.owner.get('/api/files/'+result.json()['id']+'/content').content == source.data
    elif fault!='wrong_receipt':
        assert copy_row(source) is None


@pytest.mark.parametrize('destination',['s3'],indirect=True)
@pytest.mark.parametrize('change',['logout','name','proof','target_expiry'])
def test_save_rechecks_real_reader_after_storage_io(source,destination,request,monkeypatch,change):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from moto.s3.responses import S3Response
    from test_result_artifact_saves import wait_expired
    _,_,target = destination
    arrived,release = Event(),Event()
    if change=='target_expiry':
        with connection() as db:
            db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'",(target['id'],))
        method = '_key_response_put'
        key = str(source.copy)
    else:
        files.Objects(target).put(str(source.identity),io.BytesIO(source.data))
        with connection() as db:
            db.execute('UPDATE files SET storage_target=%s,storage_key=NULL WHERE id=%s',(target['id'],source.identity))
        method = '_key_response_get'
        key = str(source.identity)
    native_environment(request.getfixturevalue('rust_server'))
    original = getattr(S3Response,method)
    def pause(self,query,key_name):
        value=original(self,query,key_name)
        if key_name.endswith(key):
            arrived.set()
            assert release.wait(8)
        return value
    monkeypatch.setattr(S3Response,method,pause)
    rust = request.getfixturevalue('rust_server')
    if change=='target_expiry':
        with connection() as db:
            expiry=db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s RETURNING expires",(source.owner.headers['X-Lumen-CSRF'],)).fetchone()['expires']
    with ThreadPoolExecutor(max_workers=1) as pool:
        saving=pool.submit(rust.post,source.path,headers=auth(source.owner),timeout=12)
        try:
            assert arrived.wait(4)
            if change=='logout':
                source.owner.post('/api/auth/logout').raise_for_status()
            elif change=='target_expiry':
                wait_expired(expiry)
            else:
                with connection() as db:
                    if change=='name':
                        db.execute("UPDATE files SET name='Other.md' WHERE id=%s",(source.identity,))
                    else:
                        db.execute('DELETE FROM desktop_app_tasks WHERE task_id=%s',(source.task['id'],))
        finally:
            release.set()
        result=saving.result(timeout=8)
    assert result.status_code == (403 if change in ('logout','target_expiry') else 409),result.text
    assert copy_row(source) is None


def test_pdf_save_uses_bounded_external_snapshot(ready,request):
    from server import compose_pdf_jobs
    from test_compose_pdf_jobs import create
    task=create(ready)
    with connection(ready['user']['id']) as db:
        proof=compose_pdf_jobs.read(db,task['id'],ready['actor'])
    path='/api/files/'+str(proof['input_id'])+'/save'
    rust=request.getfixturevalue('rust_server')
    with connection() as db:
        db.execute('SELECT pg_advisory_xact_lock(86249067),pg_advisory_xact_lock(86249068)')
        assert rust.post(path,headers=auth(ready['owner'])).status_code==503
    result=rust.post(path,headers=auth(ready['owner']))
    assert result.status_code==200,result.text
    assert ready['owner'].get('/api/files/'+result.json()['id']+'/content').content==ready['raw']
    assert ready['owner'].post(path,json={}).json()==result.json()


@pytest.mark.parametrize('limit',['existing','new'])
def test_save_quota_rejects_before_any_publication(source,request,monkeypatch,limit):
    with connection() as db:
        size=db.execute('SELECT sum(size) n FROM files WHERE data_owner=%s',(DataOwner(source.user['id']),)).fetchone()['n']
    monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES',str(0 if limit=='existing' else size))
    rust=native_environment(request.getfixturevalue('rust_server'))
    response=rust.post(source.path,headers=auth(source.owner))
    assert response.status_code==413,response.text
    assert copy_row(source) is None
    with connection() as db:
        assert db.execute('SELECT 1 FROM storage_objects WHERE key=%s',(str(source.copy),)).fetchone() is None


def test_save_uses_mobile_result_grant_and_denies_desktop_app(source,rust_server):
    from test_mobile_login import phone
    mobile=phone()
    response=mobile.post('/api/auth/mobile/password',json={'email':source.user['email'],'password':'a sufficiently long test phrase'})
    assert response.status_code==200,response.text
    mobile.headers['X-Lumen-CSRF']=response.json()['csrf']
    device=mobile.get('/api/me').json()['user']['device_id']
    access='/api/devices/'+device+'/data-access'
    source.owner.put(access,json={'areas':['drive'],'revision':source.owner.get(access).json()['revision']}).raise_for_status()
    assert rust_server.post(source.path,headers=auth(mobile)).status_code==403
    source.owner.put(access,json={'areas':['artifacts'],'revision':source.owner.get(access).json()['revision']}).raise_for_status()
    response=rust_server.post(source.path,headers=auth(mobile))
    assert response.status_code==200,response.text
    assert response.json()==source.owner.get('/api/files/'+str(source.copy)).json()
    assert rust_server.post(source.path,headers=auth(source.env[4])).status_code==403
    source.owner.delete('/api/auth/mobile/sessions/'+device).raise_for_status()
    assert rust_server.post(source.path,headers=auth(mobile)).status_code==401
