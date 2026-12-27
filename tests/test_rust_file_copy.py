"""Derived files retain exact original bytes and the existing version family."""
import pytest
from uuid import uuid4

from database import connection
from test_auth import account
from test_drive_sharing import grant
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_compose_pdf_jobs import ready as ready
from test_desktop_app_tasks import environment as environment
from test_drive_document_actions import source


@pytest.mark.parametrize('destination',['local','filesystem','s3'],indirect=True)
def test_restore_native_versions_and_python_readback(destination,request):
    owner, user, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'",(target['id'],))
        db.execute('UPDATE storage_targets SET encryption_enabled=true,reserve_bytes=0,reserve_percent=0 WHERE id=%s',(target['id'],))
    first = owner.post('/api/files',files={'file':('Original.txt',b'original','text/plain')}).json()
    current = owner.post('/api/files',data={'replaces':first['id']},files={'file':('Original.txt',b'changed','text/plain')}).json()
    folder = owner.post('/api/file-folders',json={'name':'Restored versions'}).json()
    current = owner.patch('/api/files/'+current['id'],json={'name':'New name.txt','revision':1,'folder_id':folder['id']}).json()
    rust = request.getfixturevalue('rust_server')
    restored = rust.post('/api/files/'+first['id']+'/restore',headers=auth(owner),params={'replaces':current['id']})
    assert restored.status_code == 200, restored.text
    result = restored.json()
    assert result['version'] == 3 and result['family'] == first['family']
    assert result['name'] == current['name'] and result['folder_id'] == folder['id']
    assert result['sha256'] == first['sha256'] and result['size'] == len(b'original')
    assert result == owner.get('/api/files/'+result['id']).json()
    assert owner.get('/api/files/'+result['id']+'/content').content == b'original'
    assert owner.get('/api/files/'+current['id']+'/content').content == b'changed'
    assert rust.post('/api/files/'+first['id']+'/restore',headers=auth(owner),params={'replaces':current['id']}).status_code == 404
    back = owner.post('/api/files/'+current['id']+'/restore',params={'replaces':result['id']})
    assert back.status_code == 200, back.text
    assert back.json()['version'] == 4 and back.json()['family'] == first['family']
    assert owner.get('/api/files/'+back.json()['id']+'/content').content == b'changed'


def test_restore_shares_mobile_revocation_and_integrity(destination,request):
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    owner, user, phone, device = paired_mobile()
    reader, person = account()
    first = owner.post('/api/files',files={'file':('Mobile.txt',b'original')}).json()
    current = owner.post('/api/files',data={'replaces':first['id']},files={'file':('Mobile.txt',b'changed')}).json()
    other = owner.post('/api/files',files={'file':('Other.txt',b'unrelated')}).json()
    share = grant(owner,current,person,role='reader')
    rust = request.getfixturevalue('rust_server')
    path = '/api/files/'+first['id']+'/restore'
    assert rust.post(path,headers=auth(owner),params={'replaces':other['id']}).status_code == 409
    assert rust.post(path,headers=auth(reader),params={'replaces':current['id']}).status_code == 403
    owner.post('/api/drive/shares/file/'+current['id'],json={'email':person['email'],'revision':1,'role':'editor','share_id':share['id']}).raise_for_status()
    response = rust.post(path,headers=auth(reader),params={'replaces':current['id']})
    assert response.status_code == 200, response.text
    current = response.json()
    with connection() as db:
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',('0'*64,first['id']))
    assert rust.post(path,headers=auth(owner),params={'replaces':current['id']}).status_code == 409
    with connection() as db:
        db.execute('UPDATE files SET sha256=%s WHERE id=%s',(first['sha256'],first['id']))
    permissions = '/api/devices/'+device+'/data-access'
    owner.put(permissions,json={'areas':['drive'],'revision':owner.get(permissions).json()['revision']}).raise_for_status()
    response = rust.post(path,headers=auth(phone),params={'replaces':current['id']})
    assert response.status_code == 200, response.text
    current = response.json()
    owner.put(permissions,json={'areas':['notes'],'revision':owner.get(permissions).json()['revision']}).raise_for_status()
    assert rust.post(path,headers=auth(phone),params={'replaces':current['id']}).status_code == 403
    owner.patch('/api/files/'+current['id'],json={'name':current['name'],'revision':current['revision'],'trashed':True}).raise_for_status()
    assert rust.post(path,headers=auth(owner),params={'replaces':current['id']}).status_code == 409


def test_restore_obeys_quota_before_temporary_copy(destination,request,monkeypatch):
    owner, user, _ = destination
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    first = owner.post('/api/files',files={'file':('Quota.txt',b'original')}).json()
    current = owner.post('/api/files',data={'replaces':first['id']},files={'file':('Quota.txt',b'changed')}).json()
    rust = request.getfixturevalue('rust_server')
    rust.rust_env['LUMEN_USER_QUOTA_BYTES'] = '15'
    rust.rust_restart()
    response = rust.post('/api/files/'+first['id']+'/restore',headers=auth(owner),params={'replaces':current['id']})
    assert response.status_code == 413, response.text
    assert owner.get('/api/files/'+current['id']).json()['current']
    assert len(owner.get('/api/files/'+current['id']+'/versions').json()) == 2


def test_copy_exact_bytes_destination_replay_and_forged_receipt(ready,request):
    owner = ready['owner']
    file = source(ready)
    folder = owner.post('/api/file-folders',json={'name':'Copies'}).json()
    body = {'operation_id':str(uuid4()),'name':'Copy.pdf','revision':1,'folder_id':folder['id']}
    rust = request.getfixturevalue('rust_server')
    path = '/api/files/'+str(file['id'])+'/copy'
    response = rust.post(path,headers=auth(owner),json=body)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['id'] == body['operation_id'] and saved['saved_from'] == str(file['id'])
    assert saved['folder_id'] == folder['id'] and saved['sha256'] == file['sha256']
    assert owner.get('/api/files/'+saved['id']+'/content').content == ready['raw']
    assert rust.post(path,headers=auth(owner),json=body).json() == saved
    assert owner.post(path,json=body).json() == saved
    assert rust.post(path,headers=auth(owner),json={**body,'name':'Other.pdf'}).status_code == 409
    assert rust.post(path,headers=auth(owner),json={**body,'folder_id':None}).status_code == 409
    with connection() as db:
        db.execute('UPDATE storage_objects SET sha256=%s WHERE target_id=%s AND key=%s',('0'*64,saved['storage_target'],saved['id']))
    assert rust.post(path,headers=auth(owner),json=body).status_code == 409


def test_copy_readonly_share_is_independent_after_revocation(ready,request):
    owner = ready['owner']
    reader, person = account()
    file = source(ready)
    share = grant(owner,file,person)
    path = '/api/files/'+str(file['id'])+'/copy'
    body = {'operation_id':str(uuid4()),'name':'My copy.pdf','revision':1}
    rust = request.getfixturevalue('rust_server')
    response = rust.post(path,headers=auth(reader),json=body)
    assert response.status_code == 200, response.text
    assert response.json() == reader.post(path,json=body).json()
    assert reader.get('/api/files/'+body['operation_id']+'/content').content == ready['raw']
    assert owner.get('/api/files/'+body['operation_id']).status_code == 404
    owner.delete('/api/drive/shares/file/'+str(file['id'])+'/'+share['id'],params={'revision':1}).raise_for_status()
    assert rust.post(path,headers=auth(reader),json=body).status_code == 404
    assert reader.get('/api/files/'+body['operation_id']+'/content').content == ready['raw']


def test_a_copy_stays_local_where_drive_does(ready,request):
    owner = ready['owner']
    file = source(ready)
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
        db.execute("UPDATE storage_classes SET target_id='local-data' WHERE name='data'")
    rust = request.getfixturevalue('rust_server')
    path = '/api/files/'+str(file['id'])+'/copy'
    body = {'operation_id':str(uuid4()),'name':'Local.pdf','revision':1}
    response = rust.post(path,headers=auth(owner),json=body)
    assert response.status_code == 200, response.text
    assert response.json()['storage_target'] == 'local-data'
    assert rust.post(path,headers=auth(owner),json=body).json() == response.json()
    assert owner.get('/api/files/'+body['operation_id']+'/content').content == ready['raw']


@pytest.mark.parametrize('fault',['hash','too_large','no_scratch','processing_busy'])
def test_copy_storage_integrity_capacity_and_processing_guards(ready,request,monkeypatch,fault):
    owner = ready['owner']
    file = source(ready)
    path = '/api/files/'+str(file['id'])+'/copy'
    body = {'operation_id':str(uuid4()),'name':'Not published.pdf','revision':1}
    if fault=='no_scratch':
        monkeypatch.delenv('LUMEN_COMPOSE_SCRATCH')
        owner.get('/api/me').raise_for_status()  # a routed request: the running native owner follows
    with connection() as db:
        if fault=='hash':
            db.execute('UPDATE files SET sha256=%s WHERE id=%s',('0'*64,file['id']))
        elif fault=='too_large':
            db.execute('UPDATE files SET size=%s WHERE id=%s',(512*1024**2+1,file['id']))
    rust = request.getfixturevalue('rust_server')
    with connection() as db:
        if fault=='processing_busy':
            for key in (86249070,86249071):
                db.execute('SELECT pg_advisory_xact_lock(%s)',(key,))
        result = rust.post(path,headers=auth(owner),json=body)
    assert result.status_code == {'hash':409,'too_large':413,'no_scratch':503,'processing_busy':503}[fault], result.text
    assert owner.get('/api/files/'+body['operation_id']).status_code == 404


def test_copy_stale_source_foreign_folder_and_name_collision(ready,request):
    owner = ready['owner']
    stranger, _ = account()
    file = source(ready)
    private = stranger.post('/api/file-folders',json={'name':'Private'}).json()
    path = '/api/files/'+str(file['id'])+'/copy'
    body = {'operation_id':str(uuid4()),'name':'My copy.pdf','revision':1}
    rust = request.getfixturevalue('rust_server')
    assert rust.post(path,headers=auth(owner),json={**body,'revision':2}).status_code == 409
    assert rust.post(path,headers=auth(owner),json={**body,'folder_id':private['id']}).status_code == 404
    assert rust.post(path,headers=auth(owner),json={**body,'name':file['name']}).status_code == 409
    assert owner.get('/api/files/'+str(file['id'])+'/content').content == ready['raw']


def test_copy_into_a_folder_asks_only_that_folder_for_the_name(ready,request):
    owner = ready['owner']
    file = source(ready)
    folder = owner.post('/api/file-folders',json={'name':'Tax'}).json()
    path = '/api/files/'+str(file['id'])+'/copy'
    # The name is taken at the top, by the original itself, and free in the folder.
    body = {'operation_id':str(uuid4()),'name':file['name'],'revision':1,'folder_id':folder['id']}
    rust = request.getfixturevalue('rust_server')
    response = rust.post(path,headers=auth(owner),json=body)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['folder_id'] == folder['id'] and saved['name'] == file['name']
    assert rust.post(path,headers=auth(owner),json=body).json() == saved
    # Now it is taken there: nothing is added and nothing replaced.
    again = rust.post(path,headers=auth(owner),json={**body,'operation_id':str(uuid4())})
    assert again.status_code == 409 and 'existiert bereits' in again.json()['detail'], again.text
    named = [f['id'] for f in owner.get('/api/files').json() if f['name'] == file['name']]
    assert sorted(named) == sorted([str(file['id']),saved['id']])
    assert owner.get('/api/files/'+saved['id']+'/content').content == ready['raw']
