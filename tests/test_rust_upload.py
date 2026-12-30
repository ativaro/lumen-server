"""Real Rust HTTP uploads are consumed by the shipped Python reader and sync APIs."""
from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import time
from uuid import UUID, uuid4

import httpx
import pytest

from database import connection
from database import DataOwner
from test_auth import account
from test_chat_meetings import livekit as livekit
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_drive_sharing import grant
from test_mobile_scopes import paired_mobile


def send(rust, browser, *, data=b'Upload from Rust\n', name='Grüezi 🪶.txt', fields=None, headers=None):
    return rust.post('/api/files', files={'file': (name, data, 'text/plain')},
                     data=fields or {}, headers=auth(browser) if headers is None else headers, timeout=30)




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


@pytest.mark.parametrize("chunked", [False, True])
def test_default_allows_more_than_ten_gib_but_keeps_the_disk_reserve(destination, request, monkeypatch, chunked):
    import hashlib
    from test_event_read_rule import file

    owner, user, _ = destination
    monkeypatch.delenv("LUMEN_USER_QUOTA_BYTES", raising=False)
    with connection() as db:
        existing = file(db, DataOwner(UUID(str(user["id"]))))
        db.execute("UPDATE files SET size=%s WHERE id=%s", (10 << 30, existing))
    rust = request.getfixturevalue("rust_server")

    def upload(name):
        if not chunked:
            return send(rust, owner, name=name)
        headers = auth(owner)
        base = "/api/drive/uploads/"
        body = {"name": name, "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()}
        begun = rust.post(base + str(uuid4()), json=body, headers=headers)
        # A destination without room refuses a transfer before its first byte.
        if begun.status_code != 200:
            return begun
        path = base + begun.json()["id"]
        rust.put(path, params={"offset": 0}, content=b"one", headers=headers).raise_for_status()
        return rust.post(path + "/finish", headers=headers)

    uploaded = upload("Next.txt")
    assert uploaded.status_code == 200, uploaded.text
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=%s WHERE id='local-data'", (1 << 62,))
    refused = upload("Full.txt")
    assert refused.status_code == 507, refused.text


def test_upload_rejects_bad_digest_retired_scope_and_over_quota(destination, request, monkeypatch):
    owner, user, _ = destination
    monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES','32')
    rust = request.getfixturevalue('rust_server')
    assert send(rust, owner, fields={'sha256':'0'*64}).status_code == 409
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
    from photo_fixtures import ALIASES, FORMATS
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
    # An unsupported name or a declared type outside the registry is not silently accepted.
    for name, declared in (('page.html', 'text/html'), ('photo.heic', 'text/html')):
        refused = rust.post('/api/files',headers=auth(mobile),files={'file':(name,b'synthetic',declared)},data={'photos':'true'})
        assert refused.status_code == 422, (name, refused.text)
    with connection() as db:
        db.execute('UPDATE photo_libraries SET enabled=false WHERE folder_id=%s',(folder['id'],))
    disabled = rust.post('/api/files',headers=auth(mobile),files={'file':('after.png',b'synthetic','image/png')},data={'photos':'true'})
    assert disabled.status_code == 409, disabled.text


@pytest.mark.parametrize('destination',[pytest.param('s3-in-process', id='s3')],indirect=True)
def test_disconnected_upload_keeps_publication_fence_and_exact_retry(destination, request, monkeypatch):
    import socket
    import threading
    import time
    from urllib.parse import urlsplit
    from moto.s3.responses import S3Response
    from native_worker import collect_deleted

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


def slow_request(kind, owner, request):
    if kind == "notes":
        from test_project_sync import paired
        native, _ = paired(owner, ["notes"])
        return "POST", "/bridge/notes/assets/" + "0" * 64, {"Authorization": native.headers["Authorization"]}
    if kind == "photos":
        from test_photo_locked import config
        owner.post("/api/photos/locked", json=config()).raise_for_status()
        return "PUT", f"/api/photos/locked/assets/{uuid4()}", {**auth(owner), "Content-Type": "application/octet-stream"}
    if kind == "audio":
        return "POST", f"/api/media/recordings?name=Test.wav&request_id={uuid4()}", {**auth(owner), "Content-Type": "audio/wav"}
    if kind == "pdf":
        return "POST", "/api/translate/pdf?mode=correct", {
            **auth(owner), "Content-Type": "application/pdf", "X-Lumen-Operation": str(uuid4())}
    if kind == "attachment":
        from test_inbox import setup
        mail, _, cfg = setup(request.getfixturevalue("monkeypatch"), request.getfixturevalue("tmp_path"))
        draft = str(uuid4())
        mail.post("/api/inbox/drafts", json=dict(id=draft, account_id=cfg["id"], recipients=["reader@example.test"],
                                                  subject="Test", body="Text")).raise_for_status()
        return "POST", f"/api/inbox/drafts/{draft}/attachments/{uuid4()}?revision=1&size=4096&name=a.txt", auth(mail)
    if kind == "meeting":
        from test_chat_meeting_recording import group, ok, person, record, start, url
        request.getfixturevalue("livekit")
        host = person("Host")
        meeting = ok(start(host, group(host, person("Guest"))))["id"]
        recording, started = record(host, meeting)
        ok(started)
        return "PUT", url(meeting, recording) + "?offset=0", auth(host.client)
    return "POST", "/api/files", {**auth(owner), "Content-Type": "multipart/form-data; boundary=slow"}


@pytest.mark.parametrize("kind", ["files", "notes", "photos", "audio", "pdf", "attachment", "meeting"])
def test_slow_uploads_leave_read_capacity_and_release_slots(destination, request, kind):
    import socket
    from urllib.parse import urlsplit
    owner, _, _ = destination
    other, _ = account()
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    method, path, headers = slow_request(kind, owner, request)
    rust = request.getfixturevalue('rust_server')
    address = urlsplit(str(rust.base_url))
    sockets = []
    try:
        for _ in range(2):
            sock = socket.create_connection((address.hostname, address.port), timeout=3)
            sockets.append(sock)
            lines = {'Host': address.netloc, 'Content-Length': '4096', 'Expect': '100-continue', **headers}
            wire = f'{method} {path} HTTP/1.1\r\n' + ''.join(f'{k}: {v}\r\n' for k, v in lines.items()) + '\r\n'
            sock.sendall(wire.encode())
            # Hyper sends this only once the handler actually polls the body.
            assert sock.recv(1024).startswith(b'HTTP/1.1 100')
            sock.sendall(b'--slow\r\nContent-Disposition: form-data; name="file"; filename="slow.txt"\r\n\r\na'
                         if kind == "files" else b'a')
        assert rust.get('/api/me', headers=auth(owner), timeout=2).status_code == 200
        assert rust.get('/readyz', timeout=2).status_code == 204
        with ThreadPoolExecutor(1) as pool:
            third = pool.submit(send, rust, other, data=b'x' * 20000)
            answer = third.result(timeout=3)
            assert answer.status_code == 200, answer.text
    finally:
        for sock in sockets:
            sock.close()
    assert send(rust, owner, name='After.txt').status_code == 200


def small_tmp(request, monkeypatch, tmp_path):
    """The Rust server with /tmp as Compose gives it: a file system of 256 MiB of its own."""
    folder = tmp_path / "small-tmp"
    folder.mkdir()
    wrap = ['unshare', '--user', '--map-current-user', '--keep-caps', '--mount', 'sh', '-c',
            'mount -t tmpfs -o size=256m,mode=1777 none "$0" && exec "$@"', str(folder)]
    if subprocess.run([*wrap, 'true']).returncode:
        pytest.skip('needs unprivileged user namespaces')
    popen = subprocess.Popen
    monkeypatch.setattr(subprocess, 'Popen', lambda args, *rest, **kw: popen(
        [*wrap, *args] if list(args)[-1:] == ['api'] else args, *rest, **kw))
    rust = request.getfixturevalue('rust_server')
    rust.rust_env['TMPDIR'] = str(folder)
    rust.rust_restart()
    return rust


def slowly(size, pause, first=None):
    """A body that stops on the way: after half of it, or after `first` bytes."""
    first = size // 2 if first is None else first
    yield bytes(first)
    time.sleep(pause)
    yield bytes(size - first)


def attachment(rust, mail, cfg, size, body=None):
    draft = str(uuid4())
    mail.post("/api/inbox/drafts", json=dict(id=draft, account_id=cfg["id"], recipients=["reader@example.test"],
                                             subject="Test", body="Text")).raise_for_status()
    path = f"/api/inbox/drafts/{draft}/attachments/{uuid4()}?revision=1&size={size}&name=a.bin"
    # A length of its own: without one httpx sends a generator in chunks that announce nothing.
    return lambda: rust.post(path, headers={**auth(mail), 'Content-Length': str(size)},
                             content=slowly(size, 1.5) if body is None else body, timeout=60)


def big_file(rust, owner, size):
    build = rust.build_request('POST', '/api/files', headers=auth(owner),
                               files={'file': (f'{uuid4()}.bin', bytes(size), 'application/octet-stream')})
    data = build.read()

    def body():
        yield data[:len(data) // 2]
        # Short: the second sender waits for all of the first within the server's one wait.
        time.sleep(.5)
        yield data[len(data) // 2:]
    return lambda: rust.post('/api/files', headers=build.headers, content=body(), timeout=60)


@pytest.mark.parametrize("way", ["attachments", "files"])
def test_uploads_larger_than_tmp_together_wait_for_each_other(destination, request, monkeypatch, tmp_path, way):
    from test_inbox import setup
    mail, _, cfg = setup(monkeypatch, tmp_path)
    owner, _, _ = destination
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    rust = small_tmp(request, monkeypatch, tmp_path)
    if way == "attachments":
        # Attachments leave 136 MiB free: 120 MiB of the folder are theirs.
        calls = [attachment(rust, mail, cfg, 45 << 20) for _ in range(3)]
    else:
        calls = [big_file(rust, owner, 100 << 20) for _ in range(2)]
    with ThreadPoolExecutor(len(calls)) as pool:
        answers = [sent.result() for sent in [pool.submit(call) for call in calls]]
    assert [answer.status_code for answer in answers] == [200] * len(calls), [answer.text for answer in answers]


def test_room_held_past_the_wait_is_busy_and_never_full(destination, request, monkeypatch, tmp_path):
    from test_inbox import setup
    mail, _, cfg = setup(monkeypatch, tmp_path)
    owner, _, _ = destination
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    rust = small_tmp(request, monkeypatch, tmp_path)
    slow = attachment(rust, mail, cfg, 100 << 20, slowly(100 << 20, 10, first=1 << 20))
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(slow)
        time.sleep(1)
        second = pool.submit(attachment(rust, mail, cfg, 45 << 20, bytes(45 << 20)))
        time.sleep(1)
        # What fits beside the slow one does not stand behind the one that waits.
        small = send(rust, owner, data=b'x' * 20000)
        assert small.status_code == 200 and not second.done(), small.text
        refused = second.result()
        assert refused.status_code == 503 and 'ausgelastet' in refused.text, refused.text
        assert first.result().status_code == 200, first.result().text


def test_ten_people_save_a_file_at_the_same_moment(destination, request):
    owner, _, _ = destination
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    people = [owner] + [account()[0] for _ in range(9)]
    rust = request.getfixturevalue('rust_server')
    disk = 'filesystem:' + str(os.stat(os.environ['LUMEN_DATA']).st_dev)
    with ThreadPoolExecutor(len(people)) as pool:
        with connection() as busy:
            # Another writer holds the disk while all ten arrive: two transfers run, eight stand in line.
            busy.execute('SELECT pg_advisory_lock(hashtextextended(%s,0))', (disk,))
            sent = [pool.submit(send, rust, person, data=b'x' * 5_000_000) for person in people]
            time.sleep(3)  # Longer than the two seconds an ordinary request waits for a lock.
            assert not any(call.done() for call in sent), [call.result().text for call in sent if call.done()]
            busy.execute('SELECT pg_advisory_unlock(hashtextextended(%s,0))', (disk,))
        answers = [call.result() for call in sent]
    assert [answer.status_code for answer in answers] == [200] * 10, [answer.text for answer in answers]


@pytest.mark.parametrize('destination',[pytest.param('s3-in-process', id='s3')],indirect=True)
@pytest.mark.parametrize('collect',[False,True])
@pytest.mark.parametrize('staged',[False,True])
def test_process_kill_during_upload_never_publishes_half_file(destination, request, monkeypatch, collect, staged):
    import concurrent.futures
    import threading
    import httpx
    from moto.s3.responses import S3Response
    from native_worker import collect_deleted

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
