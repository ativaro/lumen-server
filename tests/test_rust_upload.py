"""Real Rust HTTP uploads are consumed by the shipped Python reader and sync APIs."""
from uuid import UUID, uuid4

import pytest

from server.db import connection
from server.data_ownership import DataOwner
from server.files import upload_fingerprint
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_drive_sharing import grant
from test_mobile_scopes import paired_mobile


def send(rust, browser, *, data=b'Upload from Rust\n', name='Grüezi 🪶.txt', fields=None, headers=None):
    return rust.post('/api/files', files={'file': (name, data, 'text/plain')},
                     data=fields or {}, headers=auth(browser) if headers is None else headers, timeout=30)


@pytest.mark.parametrize('destination', ['local', 'filesystem', 's3'], indirect=True)
def test_upload_readback_receipt_retry_and_versions(destination, request):
    owner, user, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'", (target['id'],))
        db.execute("UPDATE storage_targets SET encryption_enabled=true,reserve_bytes=0,reserve_percent=0 WHERE id=%s", (target['id'],))
    rust = request.getfixturevalue('rust_server')
    intent = str(uuid4())
    fields = {'request_id': intent}
    uploaded = send(rust, owner, fields=fields)
    assert uploaded.status_code == 200, uploaded.text
    row = uploaded.json()
    assert row['can_write'] and row['version'] == 1
    assert not {'data_owner', 'owner_user_id', 'owner_project_id'} & row.keys()
    assert owner.get(f"/api/files/{row['id']}/content").content == b'Upload from Rust\n'
    assert owner.get(f"/api/files/{row['id']}").json() == row
    assert row['upload_fingerprint'] == upload_fingerprint(DataOwner(user['id']), row['name'], None, None, None, row['sha256'])
    assert send(rust, owner, fields=fields).json() == row
    assert send(rust, owner, data=b'conflict', fields=fields).status_code == 409
    assert send(rust, owner).status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s", (row['id'],)).fetchone()['n'] == 1
        assert not db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (row['id'],)).fetchone()
    bad = send(rust, owner, data=b'new', fields={'replaces': row['id'], 'expected_revision': 99})
    assert bad.status_code == 409, bad.text
    changed = send(rust, owner, data=b'new', fields={'replaces': row['id'], 'expected_revision': row['revision']})
    assert changed.status_code == 200, changed.text
    new = changed.json()
    assert new['version'] == 2 and new['family'] == row['family']
    assert owner.get(f"/api/files/{new['id']}/content").content == b'new'
    assert owner.get(f"/api/files/{row['id']}/content").content == b'Upload from Rust\n'


def test_upload_auth_isolation_share_and_revocation(destination, request):
    owner, user, _ = destination
    other, recipient = account()
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    folder = owner.post('/api/file-folders', json={'name':'Shared'}).json()
    private = owner.post('/api/file-folders', json={'name':'Private'}).json()
    rust = request.getfixturevalue('rust_server')
    assert send(rust, owner, headers={'Origin':'http://testserver'}).status_code == 401
    assert send(rust, owner, headers={**auth(owner), 'Origin':'http://untrusted.invalid'}).status_code == 403
    assert send(rust, owner, headers={**auth(owner), 'X-Lumen-CSRF':'wrong'}).status_code == 403
    assert send(rust, other, fields={'folder':private['id']}).status_code == 404
    share = grant(owner, folder, recipient, kind='folder', role='editor')
    result = send(rust, other, fields={'folder':folder['id']})
    assert result.status_code == 200, result.text
    item = result.json()
    assert owner.get(f"/api/files/{item['id']}/content").status_code == 200
    owner.delete(f"/api/drive/shares/folder/{folder['id']}/{share['id']}",params={'revision':folder['revision']}).raise_for_status()
    assert send(rust, other, name='After.txt', fields={'folder':folder['id']}).status_code == 404
    _, own = account()
    with connection() as db:
        assert not db.execute('SELECT 1 FROM files WHERE author_id=%s', (own['id'],)).fetchone()


def test_upload_rejects_bad_digest_retired_scope_and_over_quota(destination, request, monkeypatch):
    owner, user, _ = destination
    monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES','32')
    rust = request.getfixturevalue('rust_server')
    assert send(rust, owner, fields={'sha256':'0'*64}).status_code == 409
    assert send(rust, owner, fields={'workspace':str(uuid4())}).status_code == 410
    assert send(rust, owner, data=b'x'*33).status_code == 413
    assert send(rust, owner, name='..').status_code == 422
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files WHERE author_id=%s', (user['id'],)).fetchone()['n'] == 0


def test_mobile_upload_is_bound_to_current_device_areas(destination, request):
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    owner, user, mobile, identity = paired_mobile()
    path = f'/api/devices/{identity}/data-access'
    current = owner.get(path).json()
    owner.put(path,json={'areas':['drive'],'revision':current['revision']}).raise_for_status()
    rust = request.getfixturevalue('rust_server')
    intent = str(uuid4())
    result = send(rust,mobile,fields={'request_id':intent})
    assert result.status_code == 200, result.text
    assert result.json()['id'] == str(__import__('uuid').uuid5(UUID(str(user['id'])),f"{user['id']}:{intent}"))
    assert send(rust,mobile,fields={'request_id':intent}).json() == result.json()
    owner.put(path,json={'areas':['notes'],'revision':owner.get(path).json()['revision']}).raise_for_status()
    assert send(rust,mobile).status_code == 403
    owner.delete('/api/auth/mobile/sessions/'+identity).raise_for_status()
    assert send(rust,mobile).status_code == 401


def test_file_only_editor_can_replace_without_parent_access(destination, request):
    owner, user, _ = destination
    editor, other = account()
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    folder = owner.post('/api/file-folders',json={'name':'Private parent'}).json()
    first = owner.post('/api/files',files={'file':('Shared.txt',b'old','text/plain')},data={'folder':folder['id']}).json()
    grant(owner, first, other, role='editor')
    assert not editor.get('/api/file-folders').json()
    rust = request.getfixturevalue('rust_server')
    response = send(rust,editor,name='Shared.txt',data=b'new',fields={'replaces':first['id'],'expected_revision':first['revision']})
    assert response.status_code == 200, response.text
    assert response.json()['folder_id'] == folder['id'] and response.json()['version'] == 2
    assert send(rust,editor,name='Unrelated.txt',fields={'folder':folder['id']}).status_code == 404


def test_photos_registry_mobile_scope_and_library_change(destination, request):
    from server.photo_formats import FORMATS, ALIASES
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('photos','local-data') ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id")
    owner, user, mobile, device = paired_mobile()
    folder = owner.post('/api/file-folders',json={'name':'Photos'}).json()
    library = owner.put('/api/photos/settings',json={'enabled':True,'folder_id':folder['id']})
    assert library.status_code == 200, library.text
    access = f'/api/devices/{device}/data-access'
    owner.put(access,json={'areas':['photos'],'revision':owner.get(access).json()['revision']}).raise_for_status()
    rust = request.getfixturevalue('rust_server')
    assert send(rust,mobile).status_code == 403
    for i,(ext,mime) in enumerate(FORMATS.items()):
        actual = next((alias for alias, target in ALIASES.items() if target==mime), 'application/octet-stream')
        response = rust.post('/api/files', headers=auth(mobile), files={'file':(f'format-{i}{ext}',b'synthetic-format-input',actual)}, data={'photos':'true'})
        assert response.status_code == 200, response.text
        assert response.json()['mime'] == mime and response.json()['folder_id'] == folder['id']
    incompatible = rust.post('/api/files',headers=auth(mobile),files={'file':('wrong.png',b'synthetic','image/jpeg')},data={'photos':'true'})
    assert incompatible.status_code == 422, incompatible.text
    with connection() as db:
        db.execute('UPDATE photo_libraries SET enabled=false WHERE folder_id=%s',(folder['id'],))
    disabled = rust.post('/api/files',headers=auth(mobile),files={'file':('after.png',b'synthetic','image/png')},data={'photos':'true'})
    assert disabled.status_code == 409, disabled.text


@pytest.mark.parametrize('destination',['s3'],indirect=True)
def test_disconnected_upload_keeps_publication_fence_and_exact_retry(destination, request, monkeypatch):
    import socket
    import threading
    import time
    from urllib.parse import urlsplit
    from moto.s3.responses import S3Response
    from server.storage import collect_deleted

    owner, user, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'",(target['id'],))
    arrived, release = threading.Event(), threading.Event()
    original = S3Response._key_response_put

    def delayed(self, query, key_name):
        arrived.set()
        assert release.wait(8), 'Storage barrier timed out'
        return original(self,query,key_name)

    monkeypatch.setattr(S3Response,'_key_response_put',delayed)
    rust = request.getfixturevalue('rust_server')
    intent = str(uuid4())
    build = rust.build_request('POST','/api/files',headers=auth(owner),files={'file':('Disconnected.txt',b'once','text/plain')},data={'request_id':intent})
    body = build.read()
    address = urlsplit(str(rust.base_url))
    sock = socket.create_connection((address.hostname,address.port),timeout=3)
    try:
        wire = b'POST /api/files HTTP/1.1\r\n' + b''.join(k+b': '+v+b'\r\n' for k,v in build.headers.raw) + b'\r\n' + body
        sock.sendall(wire)
        assert arrived.wait(5), 'Rust did not start object publication'
        sock.shutdown(socket.SHUT_RDWR)
        sock.close()
        with connection() as db:
            marker = db.execute('SELECT * FROM storage_gc WHERE target_id=%s',(target['id'],)).fetchone()
            assert marker
            assert not db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s FOR UPDATE SKIP LOCKED',(target['id'],)).fetchone()
        collect_deleted()
        with connection() as db:
            assert db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s',(target['id'],)).fetchone()
        release.set()
        deadline = time.monotonic()+6
        while True:
            with connection() as db:
                saved = db.execute('SELECT * FROM files WHERE id=%s',(marker['key'],)).fetchone()
            if saved:
                break
            assert time.monotonic()<deadline, 'Owned upload did not finish'
            time.sleep(.02)
        retry = send(rust,owner,name='Disconnected.txt',data=b'once',fields={'request_id':intent})
        assert retry.status_code == 200 and retry.json()['id']==str(saved['id']),retry.text
        assert owner.get(f"/api/files/{saved['id']}/content").content==b'once'
        with connection() as db:
            assert not db.execute('SELECT 1 FROM storage_gc WHERE key=%s',(marker['key'],)).fetchone()
            assert db.execute("SELECT count(*) n FROM events WHERE payload->>'id'=%s AND kind='file.created'",(marker['key'],)).fetchone()['n']==1
    finally:
        release.set()
        sock.close()


def test_slow_uploads_leave_read_capacity_and_release_slots(destination, request):
    import socket
    import time
    from urllib.parse import urlsplit
    owner, _, _ = destination
    rust = request.getfixturevalue('rust_server')
    address = urlsplit(str(rust.base_url))
    sockets=[]
    try:
        for _ in range(2):
            sock=socket.create_connection((address.hostname,address.port),timeout=3)
            sockets.append(sock)
            lines = {'Host':address.netloc,'Content-Type':'multipart/form-data; boundary=slow','Content-Length':'4096',**auth(owner)}
            wire='POST /api/files HTTP/1.1\r\n'+''.join(f'{k}: {v}\r\n' for k,v in lines.items())+'\r\n--slow\r\nContent-Disposition: form-data; name="file"; filename="slow.txt"\r\n\r\na'
            sock.sendall(wire.encode())
        deadline=time.monotonic()+3
        while rust.post('/api/files',json={},headers=auth(owner)).status_code != 503:
            assert time.monotonic()<deadline, 'Upload capacity was not bounded'
            time.sleep(.01)
        assert rust.get('/api/me',headers=auth(owner),timeout=2).status_code==200
        assert rust.get('/readyz',timeout=2).status_code==204
    finally:
        for sock in sockets:
            sock.close()
    deadline=time.monotonic()+3
    while (response:=rust.post('/api/files',json={},headers=auth(owner))).status_code==503:
        assert time.monotonic()<deadline, 'Cancelled upload held its slot'
        time.sleep(.01)
    assert response.status_code==422


@pytest.mark.parametrize('destination',['s3'],indirect=True)
@pytest.mark.parametrize('collect',[False,True])
@pytest.mark.parametrize('staged',[False,True])
def test_process_kill_during_upload_never_publishes_half_file(destination, request, monkeypatch, collect, staged):
    import concurrent.futures
    import threading
    import httpx
    from moto.s3.responses import S3Response
    from server.storage import collect_deleted

    owner, user, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'",(target['id'],))
    arrived, release, stored = threading.Event(), threading.Event(), threading.Event()
    original = S3Response._key_response_put

    def delayed(self, query, key_name):
        arrived.set()
        assert release.wait(8)
        result = original(self,query,key_name)
        stored.set()
        return result

    monkeypatch.setattr(S3Response,'_key_response_put',delayed)
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_BYTES','0')
    monkeypatch.setenv('LUMEN_DRIVE_STAGE_RESERVE_PERCENT','0')
    rust = request.getfixturevalue('rust_server')
    intent = str(uuid4())
    stage_path = None
    if staged:
        import hashlib
        body = {'name':'Crash.txt','size':14,'mime':'text/plain','sha256':hashlib.sha256(b'complete bytes').hexdigest()}
        begin=rust.post('/api/drive/uploads/'+intent,headers=auth(owner),json=body)
        assert begin.status_code==200,begin.text
        stage_path='/api/drive/uploads/'+begin.json()['id']
        assert rust.put(stage_path,headers=auth(owner),params={'offset':0},content=b'complete bytes').status_code==200
    def attempt():
        return rust.post(stage_path+'/finish',headers=auth(owner),timeout=30) if staged else send(rust,owner,name='Crash.txt',data=b'complete bytes',fields={'request_id':intent})
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future=executor.submit(attempt)
        try:
            assert arrived.wait(5)
            before,after=rust.rust_restart()
            assert before!=after
            with pytest.raises(httpx.HTTPError):
                future.result(timeout=3)
            with connection() as db:
                assert db.execute('SELECT count(*) n FROM files WHERE author_id=%s',(user['id'],)).fetchone()['n']==0
                marker=db.execute('SELECT * FROM storage_gc WHERE target_id=%s FOR UPDATE NOWAIT',(target['id'],)).fetchone()
                assert marker, 'Crash must leave a committed cleanup marker'
            release.set()
            assert stored.wait(3)
            if collect:
                collect_deleted()
            if staged:
                status=rust.get(stage_path,headers=auth(owner)).json()
                assert status['offset']==14 and not status['completed']
            retry=attempt()
            assert retry.status_code==200,retry.text
            row=retry.json()
            assert row['id']==marker['key'] and row['version']==1
            assert owner.get(f"/api/files/{row['id']}/content").content==b'complete bytes'
            with connection() as db:
                assert db.execute('SELECT count(*) n FROM files WHERE author_id=%s',(user['id'],)).fetchone()['n']==1
                assert db.execute("SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s",(row['id'],)).fetchone()['n']==1
        finally:
            release.set()


def test_bridge_upload_identity_replay_and_device_revocation(destination, request):
    from hashlib import sha256
    from uuid import uuid5
    from test_project_sync import paired
    owner,user,_=destination
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    native,device=paired(owner,['drive'])
    second,_=paired(owner,['drive'])
    denied,_=paired(owner,['notes'])
    rust=request.getfixturevalue('rust_server')
    intent=str(uuid4())
    fields={'request_id':intent,'sha256':sha256(b'Native bytes').hexdigest()}
    files={'file':('Native.txt',b'Native bytes','text/plain')}
    path='/bridge/drive/upload'
    assert rust.post(path,files=files,data=fields,headers=auth(owner)).status_code==401
    assert rust.post(path,files=files,data=fields,headers=dict(denied.headers)).status_code==403
    assert rust.post(path,files=files,data={},headers=dict(native.headers)).status_code==422
    first=rust.post(path,files=files,data=fields,headers=dict(native.headers))
    assert first.status_code==200,first.text
    row=first.json()
    assert row['id']==str(uuid5(UUID(device['id']),f"{user['id']}:{intent}"))
    assert native.post(path,files=files,data=fields).json()==row
    assert rust.post(path,files=files,data=fields,headers=dict(native.headers)).json()==row
    assert rust.post(path,files=files,data=fields,headers=dict(second.headers)).status_code==409
    assert native.get(f"/bridge/drive/files/{row['id']}/content").content==b'Native bytes'
    assert rust.post(path,files=files,data={**fields,'replaces':row['id']},headers=dict(native.headers)).status_code==422
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s',(device['id'],))
    assert rust.post(path,files=files,data=fields,headers=dict(native.headers)).status_code==401
