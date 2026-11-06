"""Native Drive mutations keep the shipped version, scope and replay contracts."""
from uuid import uuid4

import pytest

from server.db import connection
from test_auth import account
from test_project_sync import paired
from test_drive_sharing import grant
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination


@pytest.fixture
def editing(destination, request):
    owner, user, _ = destination
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    return owner, user, request.getfixturevalue('rust_server')


def edit_body(row, **values):
    return {**{key:row[key] for key in ('name','revision','folder_id','trashed')}, **values}


@pytest.mark.parametrize('bridge', [False, True])
def test_family_move_trash_restore_favorites_and_conflicts(editing, bridge):
    owner, user, rust = editing
    client, _ = paired(owner, ['drive']) if bridge else (owner, None)
    headers = dict(client.headers) if bridge else auth(owner)
    base = '/bridge/drive/files/' if bridge else '/api/files/'
    method = 'POST' if bridge else 'PATCH'
    folder = owner.post('/api/file-folders',json={'name':'Destination'}).json()
    first = owner.post('/api/files',files={'file':('First.txt',b'first','text/plain')}).json()
    second = owner.post('/api/files',files={'file':('First.txt',b'second','text/plain')},data={'replaces':first['id']}).json()
    response = rust.request(method,base+second['id'],headers=headers,json=edit_body(second,name='Renamed.txt',folder_id=folder['id']))
    assert response.status_code == 200, response.text
    moved = response.json()
    assert moved == owner.get('/api/files/'+second['id']).json()
    assert moved['revision'] == second['revision']+1 and moved['family'] == first['family']
    versions = owner.get('/api/files/'+moved['id']+'/versions').json()
    assert {row['name'] for row in versions} == {'Renamed.txt'}
    assert {row['folder_id'] for row in versions} == {folder['id']}
    assert owner.get('/api/files/'+first['id']+'/content').content == b'first'
    assert rust.request(method,base+second['id'],headers=headers,json=edit_body(second,name='Stale.txt')).status_code == 409
    trashed = rust.request(method,base+moved['id'],headers=headers,json=edit_body(moved,trashed=True)).json()
    assert trashed['trashed'] and not owner.get('/api/files').json()
    replay = rust.request(method,base+moved['id'],headers=headers,json=edit_body(moved,trashed=True))
    if bridge:
        assert replay.status_code == 200, replay.text
        assert replay.json()['revision'] == trashed['revision']
        assert replay.json() == client.post(base+moved['id'],json=edit_body(moved,trashed=True)).json()
    else:
        assert replay.status_code == 409
    replacement = owner.post('/api/files',data={'folder':folder['id']},files={'file':('Renamed.txt',b'new')}).json()
    assert rust.request(method,base+moved['id'],headers=headers,json=edit_body(trashed,trashed=False)).status_code == 409
    restored = rust.request(method,base+moved['id'],headers=headers,json=edit_body(trashed,trashed=False,name='Recovered.txt'))
    assert restored.status_code == 200, restored.text
    reader, person = account()
    share = grant(owner,restored.json(),person,role='reader')
    favorite = '/api/files/'+moved['id']+'/favorite'
    assert rust.put(favorite,headers=auth(reader),json={'favorite':True}).json() == {'favorite':True}
    assert next(r for r in reader.get('/api/files').json() if r['id']==moved['id'])['favorite']
    assert not next(r for r in owner.get('/api/files').json() if r['id']==moved['id'])['favorite']
    assert rust.put(favorite,headers=auth(reader),json={'favorite':False}).json() == {'favorite':False}
    assert rust.patch('/api/files/'+moved['id'],headers=auth(reader),json=edit_body(restored.json(),name='Denied.txt')).status_code == 403
    owner.delete('/api/drive/shares/file/'+moved['id']+'/'+share['id'],params={'revision':restored.json()['revision']}).raise_for_status()
    assert rust.put(favorite,headers=auth(reader),json={'favorite':True}).status_code == 404
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='file.trashed' AND payload->>'family'=%s",(moved['family'],)).fetchone()['n'] == 1
        assert db.execute("SELECT 1 FROM files WHERE id=%s",(replacement['id'],)).fetchone()


@pytest.mark.parametrize('bridge', [False, True])
def test_folder_create_edit_replay_tree_conflicts_and_python_readback(editing, bridge):
    owner, _, rust = editing
    client, _ = paired(owner,['drive']) if bridge else (owner,None)
    headers = dict(client.headers) if bridge else auth(owner)
    base = '/bridge/drive/folders' if bridge else '/api/file-folders'
    method = 'POST' if bridge else 'PATCH'
    def create(name, parent=None, identity=None):
        return rust.post(base,headers=headers,json={'id':identity or str(uuid4()),'name':name,'parent_id':parent})
    root = create(' Root ').json()
    assert root['name'] == 'Root' and root['revision'] == 1
    assert create('Root',identity=root['id']).json() == root
    assert create('Conflicting',identity=root['id']).status_code == 409
    assert create('Root').status_code == 409
    child = create('Child',root['id']).json()
    for body in ({'name':'Root','revision':1,'parent_id':child['id']}, {'name':'Root','revision':1,'trashed':True}):
        assert rust.request(method,base+'/'+root['id'],headers=headers,json=body).status_code == 409
    changes = {'name':'Moved','revision':1,'parent_id':None}
    result = rust.request(method,base+'/'+child['id'],headers=headers,json=changes)
    assert result.status_code == 200, result.text
    assert result.json() == client.request(method,base+'/'+child['id'],json=changes).json()
    assert rust.request(method,base+'/'+child['id'],headers=headers,json=changes).json() == result.json()
    assert rust.request(method,base+'/'+child['id'],headers=headers,json={**changes,'name':'Stale'}).status_code == 409
    item = owner.post('/api/files',data={'folder':child['id']},files={'file':('Inside.txt',b'body')}).json()
    body = {**changes,'revision':2,'trashed':True}
    assert rust.request(method,base+'/'+child['id'],headers=headers,json=body).status_code == 409
    owner.patch('/api/files/'+item['id'],json=edit_body(item,trashed=True)).raise_for_status()
    deleted = rust.request(method,base+'/'+child['id'],headers=headers,json=body)
    assert deleted.status_code == 200, deleted.text
    assert create('No child',child['id']).status_code == 404
    assert rust.patch('/api/files/'+item['id'],headers=auth(owner),json=edit_body(owner.get('/api/files/'+item['id']).json(),trashed=False)).status_code == 404
    assert rust.request(method,base+'/'+child['id'],headers=headers,json={**body,'revision':3,'trashed':False}).status_code == 200


def test_scoped_editors_do_not_gain_parent_sibling_or_root_access(editing):
    owner, _, rust = editing
    editor, person = account()
    private = owner.post('/api/file-folders',json={'name':'Private'}).json()
    shared = owner.post('/api/file-folders',json={'name':'Shared','parent_id':private['id']}).json()
    grant(owner,shared,person,kind='folder',role='editor')
    response = rust.patch('/api/file-folders/'+shared['id'],headers=auth(editor),json={'name':'Renamed','parent_id':private['id'],'revision':1})
    assert response.status_code == 200, response.text
    child = rust.post('/api/file-folders',headers=auth(editor),json={'name':'Child','parent_id':shared['id']})
    assert child.status_code == 200, child.text
    assert rust.post('/api/file-folders',headers=auth(editor),json={'name':'Denied','parent_id':private['id']}).status_code == 404
    body = {'name':'Escape','parent_id':None,'revision':2}
    assert rust.patch('/api/file-folders/'+shared['id'],headers=auth(editor),json=body).status_code == 403
    file = owner.post('/api/files',files={'file':('Only.txt',b'one')},data={'folder':private['id']}).json()
    grant(owner,file,person,role='editor')
    renamed = rust.patch('/api/files/'+file['id'],headers=auth(editor),json=edit_body(file,name='Changed.txt'))
    assert renamed.status_code == 200, renamed.text
    assert rust.patch('/api/files/'+file['id'],headers=auth(editor),json=edit_body(renamed.json(),folder_id=None)).status_code == 403
    assert rust.post('/api/file-folders',headers=auth(editor),json={'id':private['id'],'name':'Private'}).status_code == 409


def test_folder_depth_limit_includes_moved_descendants(editing):
    owner, user, rust = editing
    ids = [uuid4() for _ in range(32)]
    with connection() as db:
        for i,key in enumerate(ids):
            db.execute('INSERT INTO file_folders(id,data_owner,name,parent_id) VALUES(%s,%s,%s,%s)',(key,user['data_owner'],str(i),ids[i-1] if i else None))
    assert rust.post('/api/file-folders',headers=auth(owner),json={'name':'Too deep','parent_id':str(ids[-1])}).status_code == 413
    root = owner.post('/api/file-folders',json={'name':'Moving root'}).json()
    owner.post('/api/file-folders',json={'name':'Nested','parent_id':root['id']}).raise_for_status()
    body = {'name':root['name'],'parent_id':str(ids[-2]),'revision':1}
    assert rust.patch('/api/file-folders/'+root['id'],headers=auth(owner),json=body).status_code == 413
    assert rust.patch('/api/file-folders/'+root['id'],headers=auth(owner),json={**body,'parent_id':str(ids[-3])}).status_code == 200


def test_mobile_object_grants_and_session_validation(editing):
    _, _, rust = editing
    owner, user, mobile, device = paired_mobile()
    file = owner.post('/api/files',files={'file':('Phone.txt',b'phone')}).json()
    permissions = '/api/devices/'+device+'/data-access'
    owner.put(permissions,json={'areas':['drive'],'revision':owner.get(permissions).json()['revision']}).raise_for_status()
    path = '/api/files/'+file['id']
    body = edit_body(file,name='Mobile.txt')
    result = rust.patch(path,headers=auth(mobile),json=body)
    assert result.status_code == 200, result.text
    assert result.json() == owner.get(path).json()
    assert rust.put(path+'/favorite',headers=auth(mobile),json={'favorite':True}).status_code == 200
    created=rust.post('/api/file-folders',headers=auth(mobile),json={'name':'Mobile folder'})
    assert created.status_code == 200, created.text
    assert created.json() == mobile.post('/api/file-folders',json={'id':created.json()['id'],'name':'Mobile folder'}).json()
    for headers in ({**auth(owner),'Origin':'https://wrong.invalid'}, {**auth(owner),'X-Lumen-CSRF':'wrong'}):
        assert rust.patch(path,headers=headers,json=edit_body(result.json(),name='Bad')).status_code == 403
    owner.put(permissions,json={'areas':['notes'],'revision':owner.get(permissions).json()['revision']}).raise_for_status()
    assert rust.post('/api/file-folders',headers=auth(mobile),json={'name':'Denied'}).status_code == 403
    assert rust.patch(path,headers=auth(mobile),json=edit_body(result.json(),name='Denied')).status_code == 403
    stranger, _ = account()
    assert rust.patch(path,headers=auth(stranger),json=body).status_code == 404
    for body in (edit_body(result.json(),name='../bad'), edit_body(result.json(),revision=0),edit_body(result.json(),unexpected=True)):
        assert rust.patch(path,headers=auth(owner),json=body).status_code == 422


def test_failure_rolls_back_metadata_and_event_together(editing):
    owner, _, rust = editing
    file = owner.post('/api/files',files={'file':('Atomic.txt',b'keep')}).json()
    with connection() as db:
        db.execute("CREATE FUNCTION test_edit_fail() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN IF NEW.kind='file.updated' THEN RAISE EXCEPTION 'synthetic write fault'; END IF; RETURN NEW; END$$")
        db.execute('CREATE TRIGGER test_edit_fault BEFORE INSERT ON events FOR EACH ROW EXECUTE FUNCTION test_edit_fail()')
    try:
        assert rust.patch('/api/files/'+file['id'],headers=auth(owner),json=edit_body(file,name='Failed.txt')).status_code == 503
        assert owner.get('/api/files/'+file['id']).json() == file
    finally:
        with connection() as db:
            db.execute('DROP TRIGGER test_edit_fault ON events')
            db.execute('DROP FUNCTION test_edit_fail()')
    assert rust.patch('/api/files/'+file['id'],headers=auth(owner),json=edit_body(file,name='Succeeded.txt')).status_code == 200


def test_concurrent_edits_and_revocation_during_owner_wait(editing):
    from concurrent.futures import ThreadPoolExecutor
    from test_immutable_file_publication import wait_blocked

    owner, user, rust = editing
    file = owner.post('/api/files',files={'file':('Concurrent.txt',b'keep')}).json()
    path = '/api/files/'+file['id']
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(rust.patch,path,headers=auth(owner),json=edit_body(file,name=name)) for name in ('First.txt','Second.txt')]
        results = [future.result(timeout=5) for future in attempts]
    assert sorted(response.status_code for response in results) == [200,409]
    current = owner.get(path).json()
    editor, person = account()
    share = grant(owner,current,person,role='editor')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(str(user['data_owner']),))
            pending = pool.submit(rust.patch,path,headers=auth(editor),json=edit_body(current,name='Revoked.txt'))
            assert 'pg_advisory_xact_lock' in wait_blocked(db.info.backend_pid,pending)
            # Even a revocation outside the API's owner fence is observed after waiting.
            with connection() as revoke:
                revoke.execute('DELETE FROM drive_shares WHERE id=%s',(share['id'],))
        assert pending.result(timeout=5).status_code == 404
    assert owner.get(path).json() == current


def test_mobile_photos_scope_native_revocation_and_embedded_app_denial(editing):
    from test_desktop_app_session import connect

    _, _, rust = editing
    owner, _, mobile, device = paired_mobile()
    folder = owner.post('/api/file-folders',json={'name':'Pictures'}).json()
    owner.put('/api/photos/settings',json={'enabled':True,'folder_id':folder['id']}).raise_for_status()
    file = owner.post('/api/files',data={'folder':folder['id']},files={'file':('Picture.txt',b'body')}).json()
    permissions = '/api/devices/'+device+'/data-access'
    owner.put(permissions,json={'areas':['drive'],'revision':owner.get(permissions).json()['revision']}).raise_for_status()
    assert rust.patch('/api/files/'+file['id'],headers=auth(mobile),json=edit_body(file,name='No photos.txt')).status_code == 403
    assert rust.patch('/api/file-folders/'+folder['id'],headers=auth(mobile),json={'name':'No photos','revision':1}).status_code == 403
    owner.put(permissions,json={'areas':['drive','photos'],'revision':owner.get(permissions).json()['revision']}).raise_for_status()
    assert rust.patch('/api/file-folders/'+folder['id'],headers=auth(mobile),json={'name':'Updated pictures','revision':1}).status_code == 200
    client, native = paired(owner,['drive'])
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s',(native['id'],))
    assert rust.post('/bridge/drive/files/'+file['id'],headers=dict(client.headers),json=edit_body(file,name='Denied')).status_code == 401
    _, _, _, _, desktop, _, _ = connect()
    assert rust.post('/api/file-folders',headers=auth(desktop),json={'name':'Denied'}).status_code == 403
    assert rust.patch('/api/files/'+file['id'],headers=auth(desktop),json=edit_body(file,name='Denied')).status_code == 403


def test_folder_count_bound_and_application_file_guard(editing):
    owner, user, rust = editing
    with connection() as db:
        db.execute("INSERT INTO file_folders(id,data_owner,name) SELECT gen_random_uuid(),%s,'Folder '||i FROM generate_series(1,10000) i",(user['data_owner'],))
    assert rust.post('/api/file-folders',headers=auth(owner),json={'name':'Over limit'}).status_code == 413
    file = owner.post('/api/files',files={'file':('App.txt',b'app')}).json()
    with connection() as db:
        db.execute("UPDATE files SET purpose='context' WHERE id=%s",(file['id'],))
    assert rust.patch('/api/files/'+file['id'],headers=auth(owner),json=edit_body(file,name='Denied')).status_code == 409
    assert rust.put('/api/files/'+file['id']+'/favorite',headers=auth(owner),json={'favorite':True}).status_code == 409
