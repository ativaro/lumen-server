"""Paired Notes reuse verified immutable objects and fence live note/device grants."""
import hashlib
from uuid import uuid4
import pytest

from database import connection
from test_account_sync import share
from test_auth import account
from test_project_sync import paired
from test_rust_api import rust_server as rust_server
from test_rust_content import destination as destination


@pytest.fixture
def notes_assets(monkeypatch, tmp_path, request):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    return request.getfixturevalue('rust_server')


def test_native_note_asset_upload_replay_bytes_and_ranges(notes_assets):
    rust = notes_assets
    owner, _ = account()
    native, _ = paired(owner, ['notes'])
    raw = b'Actual attachment bytes\n'
    checksum = hashlib.sha256(raw).hexdigest()
    path = '/bridge/notes/assets/'+checksum
    response = rust.post(path, headers=dict(native.headers), content=raw)
    assert response.status_code == 200, response.text
    assert response.json() == native.post(path, content=raw).json()
    assert 'can_write' not in response.json()
    assert rust.post(path, headers=dict(native.headers), content=raw).json() == response.json()
    assert rust.post(path, headers=dict(native.headers), content=b'Wrong bytes').status_code == 409
    downloaded = rust.get(path, headers=dict(native.headers))
    assert downloaded.status_code == 200 and downloaded.content == raw
    assert downloaded.headers['etag'] == native.get(path).headers['etag']
    part = rust.get(path, headers={**dict(native.headers), 'Range': 'bytes=2-7'})
    assert part.status_code == 206 and part.content == raw[2:8]
    assert not {'data_owner','owner_user_id','owner_project_id'} & response.json().keys()
    with connection() as db:
        row = db.execute('SELECT purpose,storage_target FROM files WHERE id=%s', (response.json()['id'],)).fetchone()
        app_data = db.execute("SELECT target_id FROM storage_classes WHERE name='app_data'").fetchone()['target_id']
        assert row == {'purpose': 'note_asset', 'storage_target': app_data}


def test_native_assets_keep_existing_ids_and_note_scope(notes_assets):
    rust = notes_assets
    owner, user = account()
    member, person = account()
    foreign, _ = account()
    note = owner.post('/api/documents', json={'title': 'Shared', 'body': 'Source'}).json()
    shared = share(user, person, 'editor')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared, note['id']))
    native, _ = paired(member, ['notes'])
    raw = b'Existing bytes with a retained identity'
    checksum = hashlib.sha256(raw).hexdigest()
    from file_fixtures import immutable_file
    identity = uuid4()
    immutable_file(identity, shared, person, 'Notizanhang-'+checksum, raw, purpose='note_asset')
    path = '/bridge/notes/assets/'+checksum
    response = rust.post(path, headers=dict(native.headers), params={'note': note['id']}, content=raw)
    assert response.status_code == 200, response.text
    assert response.json()['id'] == str(identity)
    assert rust.get(path, headers=dict(native.headers), params={'note': note['id']}).content == raw
    hidden, _ = paired(foreign, ['notes'])
    assert rust.get(path, headers=dict(hidden.headers)).status_code == 404
    assert rust.post(path, headers=dict(hidden.headers), params={'note': note['id']}, content=raw).status_code == 404
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (shared.project_id, person['id']))
    assert rust.get(path, headers=dict(native.headers), params={'note': note['id']}).content == raw
    assert rust.post(path, headers=dict(native.headers), params={'note': note['id']}, content=raw).status_code == 403
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, person['id']))
    assert rust.get(path, headers=dict(native.headers), params={'note': note['id']}).status_code == 404


def test_native_note_asset_limits_empty_and_capability(notes_assets):
    rust = notes_assets
    owner, _ = account()
    native, device = paired(owner, ['notes'])
    path = '/bridge/notes/assets/'+hashlib.sha256(b'').hexdigest()
    empty = rust.post(path, headers=dict(native.headers), content=b'')
    assert empty.status_code == 200 and empty.json()['size'] == 0
    assert rust.get(path, headers=dict(native.headers)).content == b''
    assert rust.get('/bridge/notes/assets/invalid', headers=dict(native.headers)).status_code == 422
    assert rust.post(path, headers=dict(native.headers), content=b'x'*(16*1024*1024+1), timeout=10).status_code == 413
    assert rust.get(path).status_code == 401
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
    assert rust.get(path, headers=dict(native.headers)).status_code == 403


@pytest.mark.parametrize('destination', [pytest.param('s3-in-process', id='s3')], indirect=True)
def test_asset_replay_releases_grant_while_verifying_storage(destination, request, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from moto.s3.responses import S3Response
    owner, _, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (target['id'],))
    native, device = paired(owner, ['notes'])
    raw = b'Actual replay bytes'
    path = '/bridge/notes/assets/'+hashlib.sha256(raw).hexdigest()
    original_file = native.post(path, content=raw).json()
    arrived, release = Event(), Event()
    original = S3Response._key_response_get
    def pause(self, query, key_name):
        value = original(self, query, key_name)
        if key_name.endswith(original_file['id']):
            arrived.set()
            assert release.wait(8)
        return value
    monkeypatch.setattr(S3Response, '_key_response_get', pause)
    rust = request.getfixturevalue('rust_server')
    with ThreadPoolExecutor(max_workers=1) as pool:
        replay = pool.submit(rust.post, path, headers=dict(native.headers), content=raw, timeout=12)
        try:
            assert arrived.wait(4)
            with connection() as db:
                db.execute("SET LOCAL lock_timeout='300ms'")
                db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
        finally:
            release.set()
        response = replay.result(timeout=8)
    assert response.status_code == 403, response.text
    assert owner.get('/api/files/'+original_file['id']+'/content').content == raw


def test_note_asset_upload_rechecks_device_after_slow_body(notes_assets):
    import socket
    rust = notes_assets
    owner, user = account()
    native, device = paired(owner, ['notes'])
    raw = b'Actual body remains private until fully received'
    checksum = hashlib.sha256(raw).hexdigest()
    path = '/bridge/notes/assets/'+checksum
    stream = socket.create_connection((rust.base_url.host, rust.base_url.port), timeout=3)
    try:
        stream.sendall((f'POST {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: {native.headers["Authorization"]}\r\nContent-Length: {len(raw)}\r\nExpect: 100-continue\r\nConnection: close\r\n\r\n').encode())
        assert stream.recv(4096).startswith(b'HTTP/1.1 100 Continue')
        stream.sendall(raw[:1])
        with connection() as db:
            db.execute("SET LOCAL lock_timeout='300ms'")
            db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
        stream.sendall(raw[1:])
        assert stream.recv(4096).startswith(b'HTTP/1.1 403')
    finally:
        stream.close()
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE sha256=%s AND data_owner=%s", (checksum,user['data_owner'])).fetchone()


@pytest.mark.parametrize('destination', [pytest.param('s3-in-process', id='s3')], indirect=True)
def test_note_asset_download_rechecks_parent_after_storage_io(destination, request, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import httpx
    from moto.s3.responses import S3Response
    owner, _, target = destination
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (target['id'],))
    native, _ = paired(owner, ['notes'])
    note = owner.post('/api/documents', json={'title': 'Attached', 'body': 'Actual source'}).json()
    raw = b'Actual protected attachment'*1000
    path = '/bridge/notes/assets/'+hashlib.sha256(raw).hexdigest()
    asset = native.post(path, params={'note': note['id']}, content=raw).json()
    arrived, release = Event(), Event()
    original = S3Response._key_response_get
    def pause(self, query, key_name):
        value = original(self, query, key_name)
        if key_name.endswith(asset['id']):
            arrived.set()
            assert release.wait(8)
        return value
    monkeypatch.setattr(S3Response, '_key_response_get', pause)
    rust = request.getfixturevalue('rust_server')
    def download():
        try:
            with rust.stream('GET', path, headers=dict(native.headers), params={'note': note['id']}, timeout=12) as response:
                if response.status_code >= 400:
                    return b''
                return b''.join(response.iter_bytes())
        except httpx.HTTPError:
            return b''
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(download)
        try:
            assert arrived.wait(4)
            assert owner.delete('/api/documents/'+note['id'], params={'revision': note['revision']}).status_code == 200
        finally:
            release.set()
        assert result.result(timeout=8) == b''
    assert rust.get(path, headers=dict(native.headers), params={'note': note['id']}).status_code == 404
