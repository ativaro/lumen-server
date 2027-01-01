"""Native Drive mutations keep the shipped version, scope and replay contracts."""
from uuid import uuid4

import pytest

from database import connection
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


def discard(owner, row):
    response = owner.patch('/api/files/'+row['id'], json=edit_body(row, trashed=True))
    assert response.status_code == 200, response.text
    return response.json()


def test_confirm_trash_only_current_family_and_all_versions(editing):
    owner, _, rust = editing
    first = owner.post('/api/files',files={'file':('first.txt',b'first')}).json()
    second = owner.post('/api/files',files={'file':('first.txt',b'second')},data={'replaces':first['id']}).json()
    discard(owner, second)
    keep = discard(owner, owner.post('/api/files',files={'file':('keep.txt',b'keep')}).json())
    path = '/api/drive/trash'
    def post(body):
        return rust.post(path,headers=auth(owner),json=body)
    for invalid in [{},{'files':[]},{'all':True,'files':[second['id']]},{'files':[second['id']]*2}]:
        assert post(invalid).status_code in (400,422)
    assert post({'files':[first['id']]}).status_code == 409
    body = {'files':[second['id']]}
    before = post(body)
    assert before.status_code == 200, before.text
    assert before.json()['files'] == [{'id':second['id'],'name':'first.txt','versions':2}]
    token = before.json()['confirmation']
    for other in [{'files':[keep['id']]},{'all':True}]:
        assert post(dict(other,confirmation=token)).status_code == 409
    confirmed = dict(body,confirmation=token)
    result = post(confirmed)
    assert result.status_code == 200, result.text
    assert post(confirmed).status_code == 409
    with connection() as db:
        for row in (first,second):
            assert not db.execute("SELECT 1 FROM files WHERE id=%s",(row['id'],)).fetchone()
            assert db.execute("SELECT 1 FROM storage_gc WHERE key=%s",(row['id'],)).fetchone()
        assert db.execute("SELECT 1 FROM files WHERE id=%s",(keep['id'],)).fetchone()


def test_trash_browser_scope_and_stale_or_foreign_selection(editing):
    owner, user, rust = editing
    visitor, who = account()
    device, _ = paired(owner,['drive'])
    f = owner.post('/api/files',files={'file':('personal.txt',b'synthetic')}).json()
    share = grant(owner,f,who,role='editor')
    f = discard(owner, f)
    path = '/api/drive/trash'
    body = {'files':[f['id']]}
    view = rust.get('/api/drive/browse?scope=trash',headers=auth(owner)).json()
    assert view['can_empty'] and view['items'][0]['can_purge']
    assert rust.post(path,headers={'Cookie':auth(owner)['Cookie'],'Origin':'http://testserver'},json=body).status_code == 403
    assert rust.post(path,headers=dict(device.headers),json=body).status_code in (401,403)
    assert rust.post('/bridge/drive/trash',headers=dict(device.headers),json=body).status_code in (404,405)
    foreign = rust.post(path,headers=auth(visitor),json=body)
    assert foreign.status_code == 409 and 'personal' not in foreign.text
    preview = rust.post(path,headers=auth(owner),json=body).json()
    assert preview['shares'] == 1
    with connection() as db:
        db.execute('DELETE FROM drive_shares WHERE id=%s',(share['id'],))
    confirm = dict(body,confirmation=preview['confirmation'])
    assert rust.post(path,headers=auth(owner),json=confirm).status_code == 409
    preview = rust.post(path,headers=auth(owner),json=body).json()
    restored = owner.patch('/api/files/'+f['id'],json=edit_body(f,trashed=False)).json()
    discard(owner,restored)
    assert rust.post(path,headers=auth(owner),json=dict(body,confirmation=preview['confirmation'])).status_code == 409
    assert owner.get('/api/files/'+f['id']).status_code == 200


def test_trash_folder_only_new_inventory_and_retired_folder_id(editing):
    owner, user, rust = editing
    other, _ = account()
    device, _ = paired(owner,['drive'])
    headers = auth(owner)
    folder = owner.post('/api/file-folders',json={'name':'Archive'}).json()
    owner.patch('/api/file-folders/'+folder['id'],json={'name':folder['name'],'revision':1,'trashed':True}).raise_for_status()
    assert rust.get('/api/drive/browse?scope=trash',headers=headers).json()['can_empty']
    def inventory():
        return rust.get('/bridge/drive/inventory',headers=dict(device.headers)).json()['cursor']
    def changes(cursor):
        return rust.get('/bridge/drive/changes',headers=dict(device.headers),params={'cursor':cursor})
    cursor = inventory()
    def empty(**kw):
        return rust.post('/api/drive/trash',headers=headers,json={'all':True,**kw})
    preview = empty().json()
    assert preview['folders']==['Archive'] and preview['files']==[]
    with connection() as db:
        db.execute("INSERT INTO events(data_owner,kind,payload) SELECT %s,'file.updated','{}' FROM generate_series(1,211)",(user['data_owner'],))
    assert empty(confirmation=preview['confirmation']).status_code == 200
    assert changes(cursor).status_code == 409
    assert changes(inventory()).status_code == 200
    for client in (other,owner):
        assert rust.post('/api/file-folders',headers=auth(client),json={'name':'New','id':folder['id']}).status_code == 409


def test_trash_all_pages_filter_change_references_and_rollback(editing):
    from test_drive_sharing import create
    owner, user, rust = editing
    _, reader = account()
    ids = [str(create(user, 'test-%03d.txt'%n)['id']) for n in range(101)]
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE data_owner=%s",(user['data_owner'],))
    headers = auth(owner)
    path = '/api/drive/trash'
    def empty(**kw):
        return rust.post(path,headers=headers,json={'all':True,**kw})
    page = rust.get('/api/drive/browse?scope=trash&filter=images',headers=headers).json()
    assert page['can_empty'] and not page['items']
    assert rust.get('/api/drive/browse?scope=trash',headers=headers).json()['next_offset']==100
    preview = empty().json()
    assert len(preview['files'])==101
    extra = discard(owner,owner.post('/api/files',files={'file':('late.txt',b'late')}).json())
    assert empty(confirmation=preview['confirmation']).status_code==409
    token = empty().json()['confirmation']
    with connection() as db:
        db.execute("INSERT INTO reader_marks(id,data_owner,author_id,file_id,page,quote,note) VALUES(gen_random_uuid(),%s,%s,%s,1,'test','private')",
                   (reader['data_owner'],reader['id'],ids[1]))
    assert empty(confirmation=token).status_code==409
    with connection() as db:
        assert db.execute('DELETE FROM reader_marks WHERE file_id=%s RETURNING id',(ids[1],)).fetchone()
    live = owner.post('/api/files',files={'file':('live.txt',b'live')}).json()
    with connection() as db:
        db.execute('UPDATE files SET saved_from=%s WHERE id=%s',(extra['id'],live['id']))
    assert empty(confirmation=token).status_code==409
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files WHERE trashed').fetchone()['n']==102
        assert not db.execute("SELECT 1 FROM events WHERE kind='file.purged'").fetchone()
        db.execute('UPDATE files SET saved_from=NULL WHERE id=%s',(live['id'],))
    result = empty(confirmation=token)
    assert result.status_code==200,result.text
    assert owner.get('/api/files/'+live['id']+'/content').content==b'live'


def test_trash_upload_replays_do_not_revive_after_gc(editing):
    from test_rust_upload import send
    from native_worker import collect_deleted
    owner, _, rust = editing
    fields={'request_id':str(uuid4())}
    f = send(rust,owner,fields=fields).json()
    discard(owner,f)
    def empty(**kw):
        return rust.post('/api/drive/trash',headers=auth(owner),json={'all':True,**kw})
    assert empty(confirmation=empty().json()['confirmation']).status_code == 200
    for phase in ('queued','collected'):
        if phase=='collected':
            assert collect_deleted() >= 1
        assert send(rust,owner,fields=fields).status_code==409
        assert send(rust,owner,fields=fields,data=b'new').status_code==409
    assert owner.get('/api/files/'+f['id']).status_code==404


def test_trash_preserves_scoped_content_and_parent_share(editing):
    from test_account_assistant_context import legacy_content
    from file_fixtures import immutable_file
    owner, user, rust = editing
    reader, who = account()
    headers = auth(owner)
    project, _ = legacy_content(user)
    protected = immutable_file(uuid4(),project,user,'project.txt',b'project',mime='text/plain')
    photos=owner.post('/api/file-folders',json={'name':'Photos'}).json()
    owner.put('/api/photos/settings',json={'enabled':True,'folder_id':photos['id']}).raise_for_status()
    child=owner.post('/api/file-folders',json={'name':'Photos child','parent_id':photos['id']}).json()
    picture=owner.post('/api/files',data={'folder':child['id']},files={'file':('Picture.txt',b'synthetic','image/jpeg')}).json()
    app=owner.post('/api/files',files={'file':('other.txt',b'context')}).json()
    with connection() as db:
        db.execute("UPDATE files SET purpose='context' WHERE id=%s",(app['id'],))
        db.execute("UPDATE files SET trashed=true WHERE author_id=%s",(user['id'],))
        db.execute("UPDATE file_folders SET trashed=true WHERE id=%s",(child['id'],))
    share_folder=owner.post('/api/file-folders',json={'name':'Folder'}).json()
    inherited=grant(owner,share_folder,who,kind='folder')
    row=owner.post('/api/files',data={'folder':share_folder['id']},files={'file':('direct.txt',b'shared')}).json()
    direct=grant(owner,row,who)
    for browser in (owner,reader):
        rust.put('/api/files/'+row['id']+'/favorite',headers=auth(browser),json={'favorite':True}).raise_for_status()
    device, _ = paired(reader,['drive'])
    cursor=device.get('/bridge/drive/inventory').json()['cursor']
    discard(owner,row)
    path='/api/drive/trash'
    for item in (picture,app):
        assert 'id' in item, item
        assert rust.post(path,headers=headers,json={'files':[str(item['id'])]}).status_code==409
    preview=rust.post(path,headers=headers,json={'all':True}).json()
    # The trash of a project one manages empties with one's own, and its entry names the project.
    assert {r['id']:r.get('project') for r in preview['files']}=={row['id']:None,str(protected['id']):'Projekt „Shared source project“'}
    assert preview['folders']==[] and preview['shares']==1
    with connection() as db:
        db.execute("""INSERT INTO document_preparations(file_id,version,reader,state)
                      VALUES(%s,1,3,'complete') ON CONFLICT DO NOTHING""",(row['id'],))
        db.execute("""INSERT INTO document_sections(file_id,offset_start,payload)
                      VALUES(%s,0,'{"text":"synthetic"}')""",(row['id'],))
    result=rust.post(path,headers=headers,json={'all':True,'confirmation':preview['confirmation']})
    assert result.status_code==200,result.text
    assert device.get('/bridge/drive/changes',params={'cursor':cursor}).status_code==409
    assert reader.get('/api/files/'+row['id']+'/content').status_code==404
    with connection() as db:
        assert db.execute('SELECT 1 FROM drive_shares WHERE id=%s',(inherited['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM drive_shares WHERE id=%s',(direct['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM document_sections WHERE file_id=%s',(row['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM document_preparations WHERE file_id=%s',(row['id'],)).fetchone()
        assert not db.execute('SELECT 1 FROM file_favorites WHERE user_id=%s AND family=%s',(user['id'],row['family'])).fetchone()
        assert db.execute('SELECT 1 FROM file_favorites WHERE user_id=%s AND family=%s',(who['id'],row['family'])).fetchone()
        assert db.execute('SELECT count(*) n FROM files WHERE trashed AND author_id=%s',(user['id'],)).fetchone()['n']==2


def test_trash_concurrent_mark_and_competing_confirmation(editing):
    from concurrent.futures import ThreadPoolExecutor
    from test_immutable_file_publication import wait_blocked
    owner, user, rust = editing
    row=discard(owner,owner.post('/api/files',files={'file':('locked.txt',b'locked')}).json())
    path='/api/drive/trash'
    headers=auth(owner)
    token=rust.post(path,headers=headers,json={'all':True}).json()['confirmation']
    with ThreadPoolExecutor(max_workers=2) as pool:
        body={'all':True,'confirmation':token}
        with connection() as db:
            db.execute("INSERT INTO reader_marks(id,data_owner,author_id,file_id,page,quote,note) VALUES(gen_random_uuid(),%s,%s,%s,1,'test','private')",
                       (user['data_owner'],user['id'],row['id']))
            pending=pool.submit(rust.post,path,headers=headers,json=body)
            assert 'FOR UPDATE' in wait_blocked(db.info.backend_pid,pending)
        assert pending.result(timeout=6).status_code==409
        with connection() as db:
            assert db.execute('DELETE FROM reader_marks WHERE file_id=%s RETURNING id',(row['id'],)).fetchone()
        competing=[pool.submit(rust.post,path,headers=headers,json=body) for _ in range(2)]
        assert sorted(p.result(timeout=6).status_code for p in competing)==[200,409]


def test_trash_staged_replay_mobile_and_storage_collection(destination,request,monkeypatch):
    from hashlib import sha256
    from native_worker import collect_deleted
    owner, user, _ = destination
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_BYTES','0')
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_PERCENT','0')
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    rust=request.getfixturevalue('rust_server')
    web, _, phone, device=paired_mobile()
    rights='/api/devices/'+device+'/data-access'
    web.put(rights,json={'areas':['drive'],'revision':web.get(rights).json()['revision']}).raise_for_status()
    # The phone is the person: with the right for Drive it is heard, here with an empty trash.
    assert rust.post('/api/drive/trash',headers=auth(phone),json={'all':True}).status_code==409
    headers=auth(owner)
    start='/api/drive/uploads/'+str(uuid4())
    body={'name':'staged.txt','size':6,'mime':'text/plain','sha256':sha256(b'staged').hexdigest()}
    response=rust.post(start,headers=headers,json=body)
    assert response.status_code==200,response.text
    path='/api/drive/uploads/'+response.json()['id']
    rust.put(path,headers=headers,params={'offset':0},content=b'sta').raise_for_status()
    assert rust.post(start,headers=headers,json=body).json()['offset']==3
    rust.put(path,headers=headers,params={'offset':3},content=b'ged').raise_for_status()
    uploaded=rust.post(path+'/finish',headers=headers)
    assert uploaded.status_code==200,uploaded.text
    discard(owner,uploaded.json())
    for i in range(11):
        discard(owner,owner.post('/api/files',files={'file':(str(i)+'.txt',b'batch')}).json())
    trash='/api/drive/trash'
    token=rust.post(trash,headers=headers,json={'all':True}).json()['confirmation']
    assert rust.post(trash,headers=headers,json={'all':True,'confirmation':token}).status_code==200
    assert rust.post(path+'/finish',headers=headers).status_code==404
    assert collect_deleted()==10
    assert collect_deleted()==2
    assert collect_deleted()==0
    assert rust.post(path+'/finish',headers=headers).status_code==404
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE author_id=%s",(user['id'],)).fetchone()
        assert not db.execute("SELECT 1 FROM storage_gc WHERE target_id='local-data'").fetchone()


def test_trash_gc_preserves_another_live_reference(editing):
    from native_worker import collect_deleted
    owner, user, rust=editing
    first=owner.post('/api/files',files={'file':('kept.txt',b'shared')}).json()
    other=str(uuid4())
    with connection() as db:
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,storage_target,storage_key,trashed)
            SELECT %s,%s,data_owner,author_id,'other.txt',mime,size,sha256,storage_target,coalesce(storage_key,id::text),true
            FROM files WHERE id=%s""",(other,other,first['id']))
    headers=auth(owner)
    def empty(**kw):
        return rust.post('/api/drive/trash',headers=headers,json={'all':True,**kw})
    assert empty(confirmation=empty().json()['confirmation']).status_code==200
    assert collect_deleted()==1
    assert owner.get('/api/files/'+first['id']+'/content').content==b'shared'
    with connection() as db:
        assert db.execute("SELECT 1 FROM storage_objects WHERE key=%s",(first['id'],)).fetchone()


def test_trash_retired_folder_id_waiting_on_another_account(editing):
    from concurrent.futures import ThreadPoolExecutor
    from test_immutable_file_publication import wait_blocked
    owner, user, rust = editing
    other, _ = account()
    path = '/api/file-folders'
    folder = owner.post(path,json={'name':'Old'}).json()
    identity = folder['id']
    owner.patch(path+'/'+identity,json={'name':'Old','revision':1,'trashed':True}).raise_for_status()
    headers = auth(other)
    # The foreign INSERT starts before the deleting transaction commits.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute("""WITH removed AS (DELETE FROM file_folders WHERE id=%s AND trashed RETURNING id,data_owner)
                          INSERT INTO events(data_owner,kind,payload)
                          SELECT data_owner,'folder.purged',jsonb_build_object('id',id) FROM removed""",(identity,))
            retry = pool.submit(rust.post,path,headers=headers,json={'name':'New','id':identity})
            assert 'INSERT INTO file_folders' in wait_blocked(db.info.backend_pid,retry)
        assert retry.result(timeout=6).status_code == 409
    with connection() as db:
        assert not db.execute("SELECT 1 FROM file_folders WHERE id=%s",(identity,)).fetchone()


@pytest.mark.parametrize('destination',['filesystem'],indirect=True)
def test_trash_offline_target_defers_only_collection(destination,request,tmp_path):
    from test_rust_content import stored
    from native_worker import collect_deleted
    owner, user, target = destination
    rust = request.getfixturevalue('rust_server')
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    row = stored(user,target,b'not yet removed',False)
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s",(row['id'],))
    body = {'files':[str(row['id'])]}
    path = '/api/drive/trash'
    token = rust.post(path,headers=auth(owner),json=body).json()['confirmation']
    marker = tmp_path/'volume'/'.lumen-storage'
    absent = tmp_path/'detached'
    marker.rename(absent)
    try:
        assert rust.post(path,headers=auth(owner),json=dict(body,confirmation=token)).status_code==200
        assert owner.get('/api/files/'+str(row['id'])).status_code == 404
        assert collect_deleted() == 0
        with connection() as db:
            assert db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s',
                              (target['id'],row['storage_key'])).fetchone()
    finally:
        absent.rename(marker)
    assert collect_deleted() == 1
    assert collect_deleted() == 0


def test_trash_inventory_change_between_pages_and_publication_conflict(editing):
    from test_drive_sharing import create
    from native_worker import collect_deleted
    owner, user, rust = editing
    device, _ = paired(owner,['drive'])
    row = create(user,'retired.txt')
    create(user,'live.txt')
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s",(row['id'],))
    inventory = '/bridge/drive/inventory'
    first = device.get(inventory,params={'limit':1}).json()
    assert first['next']
    body = {'files':[str(row['id'])]}
    trash = '/api/drive/trash'
    body['confirmation'] = rust.post(trash,headers=auth(owner),json=body).json()['confirmation']
    with connection() as db:
        db.execute("INSERT INTO storage_gc(target_id,key) VALUES(%s,%s)",(row['storage_target'],str(row['id'])))
    assert rust.post(trash,headers=auth(owner),json=body).status_code == 409
    assert collect_deleted() == 1
    assert owner.get('/api/files/'+str(row['id'])+'/content').content == b'Shared content'
    assert rust.post(trash,headers=auth(owner),json=body).status_code == 200
    second = device.get(inventory,params={'after':first['next']}).json()
    assert device.get('/bridge/drive/changes',params={'cursor':first['cursor']}).status_code==409
    assert device.get('/bridge/drive/changes',params={'cursor':second['cursor']}).status_code==200
    assert [r['name'] for r in device.get(inventory).json()['items']]==['live.txt']


def test_device_confirms_only_own_purged_versions_and_folders_at_cursor(editing):
    owner, _, rust = editing
    device, _ = paired(owner, ['drive'])
    other, _ = account()
    foreign, _ = paired(other, ['drive'])
    route = '/bridge/drive/changes'

    def cursor(client):
        return rust.get('/bridge/drive/inventory', headers=dict(client.headers)).json()['cursor']

    def check(client, body):
        return rust.post(route, headers=dict(client.headers), json=body)

    folder = owner.post('/api/file-folders', json={'name':'Obsolete'}).json()
    owner.patch('/api/file-folders/'+folder['id'], json={'name':folder['name'],'revision':1,'trashed':True}).raise_for_status()
    one = owner.post('/api/files', files={'file':('one.txt',b'one')}).json()
    two = owner.post('/api/files', files={'file':('one.txt',b'two')}, data={'replaces':one['id']}).json()
    discard(owner, two)
    live = owner.post('/api/files', files={'file':('live.txt',b'live')}).json()
    previous = cursor(device)
    query = dict(files=[one['id'],two['id'],live['id'],folder['id']], folders=[folder['id'],one['id']])
    preview = owner.post('/api/drive/trash',json={'all':True}).json()
    owner.post('/api/drive/trash',json={'all':True,'confirmation':preview['confirmation']}).raise_for_status()
    assert check(device, dict(query, cursor=previous)).status_code == 409
    current = cursor(device)
    probe = dict(query, cursor=current)
    response = check(device, probe)
    assert response.status_code == 200, response.text
    assert response.json() == dict(cursor=current,files=sorted([one['id'],two['id']]),folders=[folder['id']])
    assert response.headers['cache-control'] == 'no-store'
    assert check(device,probe).json() == response.json()
    other_cursor = cursor(foreign)
    assert check(foreign, dict(query, cursor=other_cursor)).json() == dict(cursor=other_cursor, files=[],folders=[])
    assert check(foreign,probe).status_code == 409
    restricted, _ = paired(owner, [])
    assert check(restricted,probe).status_code == 403
    assert rust.post(route, headers=auth(owner), json=probe).status_code in (401,403)
    assert rust.post(route, json=probe).status_code in (401,403)
    prefix = current.rsplit(':',1)[0]+':'
    assert check(device,dict(query,cursor=prefix+'0')).json()['files'] == []
    for value in ('-1','9999999999999999',''):
        assert check(device,dict(query,cursor=prefix+value)).status_code == 409
    for change in ({'files':[],'folders':[]},{'files':[one['id']]*2},{'files':['?']},
                   {'files':[str(uuid4()) for _ in range(257)]},{'extra':True}):
        assert check(device,dict(probe,**change)).status_code in (400,422)
