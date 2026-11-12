"""Real HTTP/download parity with Python-written objects and isolated storage targets."""
import hashlib
import io
import json
import os
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from server.db import connection
from server.engine import cipher
from server.storage import Objects, RawObjects, target
from test_auth import account
from test_drive_sharing import create, grant, endpoint
from test_project_sync import paired
from test_rust_api import rust_server as rust_server, auth
from test_desktop_app_tasks import environment as environment
from test_desktop_compose_artifact_reads import published as published
from test_compose_pdf_jobs import ready as ready
from test_inbox_tasks import inbox_target as inbox_target


@pytest.fixture
def destination(request, monkeypatch, tmp_path, isolated_database):
    kind = getattr(request, 'param', 'local')
    owner, user = account()
    identity = 'local-data'
    service = None
    if kind == 'filesystem':
        volume = tmp_path/'volume'
        volume.mkdir()
        (volume/'.lumen-storage').write_text('rust-download-fixture')
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps({'test': {'path': str(volume), 'marker': 'rust-download-fixture'}}))
        config = {'root': 'test'}
    elif kind == 's3':
        from urllib.parse import urlsplit
        import boto3
        url = os.getenv('LUMEN_TEST_S3_URL')
        if not url:
            from moto.server import ThreadedMotoServer
            service = ThreadedMotoServer(ip_address='127.0.0.1', port=0, verbose=False)
            service.start()
            host, port = service.get_host_and_port()
            url = f'http://{host}:{port}'
        assert urlsplit(url).hostname == '127.0.0.1', 'Synthetic storage tests require loopback'
        config = dict(endpoint=url, region='us-east-1', bucket='rust-download-'+uuid4().hex, access_key='synthetic-access', secret_key='synthetic-secret', prefix='fixture')
        monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', url)
        with closing(boto3.client('s3', endpoint_url=url, region_name=config['region'], aws_access_key_id=config['access_key'], aws_secret_access_key=config['secret_key'])) as client:
            client.create_bucket(Bucket=config['bucket'])
    if kind != 'local':
        identity = uuid4().hex
        with connection() as db:
            db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'Rust fixture',%s,%s,now(),0,0)", (identity, kind, cipher().encrypt(json.dumps(config).encode()).decode()))
    try:
        yield owner, user, target(identity)
    finally:
        if service:
            service.stop()
        elif kind == 's3':
            with closing(boto3.client('s3', endpoint_url=url, region_name=config['region'], aws_access_key_id=config['access_key'], aws_secret_access_key=config['secret_key'])) as client:
                keys = client.list_objects_v2(Bucket=config['bucket']).get('Contents', [])
                if keys:
                    client.delete_objects(Bucket=config['bucket'], Delete={'Objects': [{'Key': item['Key']} for item in keys]})
                client.delete_bucket(Bucket=config['bucket'])


def stored(user, destination, data, encrypted):
    row = create(user, 'Grüezi résumé.txt')
    key = str(uuid4())
    Objects(destination).put(key, io.BytesIO(data), encrypt=encrypted)
    with connection() as db:
        row = db.execute('UPDATE files SET storage_target=%s,storage_key=%s,size=%s,sha256=%s WHERE id=%s RETURNING *',
                         (destination['id'], key, len(data), hashlib.sha256(data).hexdigest(), row['id'])).fetchone()
    return row


def compare(rust, browser, row, headers=None, preview=False):
    path = f"/api/files/{row['id']}/content" + ('?preview=true' if preview else '')
    expected = browser.get(path, headers=headers or {})
    actual = rust.get(path, headers={**auth(browser), **(headers or {})})
    assert actual.status_code == expected.status_code, (actual.text[:500], expected.text[:500])
    assert actual.content == expected.content
    for key in ('content-length', 'content-range', 'etag', 'accept-ranges', 'content-type', 'content-disposition', 'content-security-policy'):
        assert actual.headers.get(key) == expected.headers.get(key), (key, actual.headers.get(key), expected.headers.get(key))
    assert actual.headers['cache-control'] == 'no-store'
    return actual


@pytest.mark.parametrize('destination', ['local', 'filesystem', 's3'], indirect=True)
@pytest.mark.parametrize('encrypted', [False, True])
@pytest.mark.parametrize('size', [0, 1, 262177])
def test_storage_and_ranges_match_python(destination, request, encrypted, size):
    owner, user, location = destination
    data = bytes(n % 251 for n in range(size))
    row = stored(user, location, data, encrypted)
    rust = request.getfixturevalue('rust_server')
    assert compare(rust, owner, row).content == data
    compare(rust, owner, row, preview=True)
    for value in ('bytes=0-0', 'bytes=65530-65542', 'bytes=65536-', 'bytes=-99', 'bytes=3-999999999999999999999', 'bytes=1-2,5-6', 'bytes=-0', 'bytes=999999999999999999999-'):
        compare(rust, owner, row, {'Range': value})
    compare(rust, owner, row, {'Range': 'bytes=0-2', 'If-Range': '"different"'})
    compare(rust, owner, row, {'Range': 'bytes=0-2', 'If-Range': '"'+row['sha256']+'"'})
    native, _ = paired(owner, ['drive'])
    response = rust.get(f"/bridge/drive/files/{row['id']}/content", headers=dict(native.headers))
    assert response.status_code == 200 and response.content == data, response.text[:500]


@pytest.mark.parametrize('mutation', ['header', 'length', 'first_tag', 'later_tag', 'plain_fallback', 'symlink', 'fifo'])
def test_corrupt_or_special_objects_never_release_unverified_bytes(destination, request, mutation, tmp_path):
    owner, user, location = destination
    data = b'x'*(256*1024)
    row = stored(user, location, data, True)
    raw = Path(__import__('os').environ['LUMEN_DATA'])/'files'/row['storage_key']
    content = bytearray(raw.read_bytes())
    if mutation == 'header':
        content[0] ^= 1
    elif mutation == 'length':
        content.pop()
    elif mutation in ('first_tag', 'later_tag'):
        content[48 if mutation == 'first_tag' else 48+65552] ^= 1
    elif mutation == 'plain_fallback':
        content = bytearray(data)
    elif mutation == 'symlink':
        elsewhere = tmp_path/'private'
        elsewhere.write_bytes(content)
        raw.unlink()
        raw.symlink_to(elsewhere)
    elif mutation == 'fifo':
        raw.unlink()
        __import__('os').mkfifo(raw)
    if mutation not in ('symlink', 'fifo'):
        raw.write_bytes(content)
    rust = request.getfixturevalue('rust_server')
    if mutation == 'later_tag':
        import httpx
        with pytest.raises(httpx.RemoteProtocolError):
            rust.get(f"/api/files/{row['id']}/content", headers=auth(owner))
    else:
        response = rust.get(f"/api/files/{row['id']}/content", headers=auth(owner))
        assert response.status_code == (404 if mutation in ('symlink', 'fifo') else 503), response.text
        assert data[:100] not in response.content


def test_content_shares_native_grants_and_generic_app_limits(destination, request):
    owner, user, location = destination
    row = stored(user, location, b'Only the granted reader', True)
    reader, other = account()
    rust = request.getfixturevalue('rust_server')
    path = f"/api/files/{row['id']}/content"
    assert rust.get(path).status_code == 401
    assert rust.get(path, headers=auth(reader)).status_code == 404
    share = grant(owner, row, other)
    assert compare(rust, reader, row).content == b'Only the granted reader'
    owner.delete(endpoint('file', row['id'])+'/'+share['id'], params={'revision': 1}).raise_for_status()
    assert rust.get(path, headers=auth(reader)).status_code == 404
    native, device = paired(owner, ['drive'])
    bridge = f"/bridge/drive/files/{row['id']}/content"
    assert rust.get(bridge, headers=dict(native.headers)).status_code == 200
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    response = rust.get(bridge, headers=dict(native.headers))
    expected = native.get(bridge)
    assert response.status_code == expected.status_code == 401
    assert rust.head(path, headers=auth(owner)).status_code == 405


def test_bound_compose_content_and_storage_hash(published, request):
    env, task, identity, _ = published
    owner = env[0]
    from test_result_artifact_saves import native_environment
    rust = native_environment(request.getfixturevalue('rust_server'))
    compare(rust, owner, {'id': identity})
    with connection() as db:
        row = db.execute('SELECT * FROM files WHERE id=%s', (identity,)).fetchone()
    with RawObjects(target(row['storage_target'])).directory() as directory:
        import os
        name = RawObjects(target(row['storage_target'])).key(row['storage_key'] or str(identity))
        fd = os.open(name, os.O_WRONLY, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(b'corrupt result')
    response = rust.get(f'/api/files/{identity}/content', headers=auth(owner))
    assert response.status_code in (409, 503)


def test_pdf_input_uses_shared_slots_and_external_snapshot(ready, request):
    from test_compose_pdf_jobs import create as pdf_create
    from server import compose_pdf_jobs
    task = pdf_create(ready)
    with connection(ready['user']['id']) as db:
        proof = compose_pdf_jobs.read(db, task['id'], ready['actor'])
    row = {'id': proof['input_id']}
    rust = request.getfixturevalue('rust_server')
    compare(rust, ready['owner'], row)
    compare(rust, ready['owner'], row, {'Range': 'bytes=10-50'})
    with connection() as held:
        held.execute('SELECT pg_advisory_xact_lock(86249067),pg_advisory_xact_lock(86249068)')
        response = rust.get(f"/api/files/{row['id']}/content", headers=auth(ready['owner']))
        assert response.status_code == 503 and 'beschäftigt' in response.text
    compare(rust, ready['owner'], row)


@pytest.mark.parametrize('revocation', ['share', 'user', 'session', 'device', 'content'])
def test_revocation_interrupts_an_existing_stream(destination, request, revocation):
    import httpx
    owner, user, location = destination
    row = stored(user, location, b'bounded stream\n'*(1024*1024), True)
    reader, other = account()
    share = grant(owner, row, other)
    client = reader if revocation == 'share' else owner
    headers = auth(client)
    path = f"/api/files/{row['id']}/content"
    device = None
    if revocation == 'device':
        native, device = paired(owner, ['drive'])
        headers = dict(native.headers)
        path = f"/bridge/drive/files/{row['id']}/content"
    rust = request.getfixturevalue('rust_server')
    received = 0
    with rust.stream('GET', path, headers=headers) as response:
        assert response.status_code == 200
        chunks = response.iter_bytes(65536)
        received += len(next(chunks))
        if revocation == 'share':
            owner.delete(endpoint('file', row['id'])+'/'+share['id'], params={'revision': 1}).raise_for_status()
        elif revocation == 'session':
            owner.post('/api/auth/logout').raise_for_status()
        else:
            with connection() as db:
                if revocation == 'user':
                    db.execute('UPDATE users SET active=false WHERE id=%s', (user['id'],))
                elif revocation == 'device':
                    db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
                else:
                    db.execute('UPDATE files SET revision=revision+1 WHERE id=%s', (row['id'],))
        with pytest.raises(httpx.RemoteProtocolError):
            for data in chunks:
                received += len(data)
    assert 0 < received < row['size']
    assert rust.get('/readyz').status_code == 204


def test_disconnect_releases_reader_connections(destination, request):
    import time
    owner, user, location = destination
    row = stored(user, location, b'x'*(16*1024*1024), True)
    rust = request.getfixturevalue('rust_server')
    for _ in range(10):
        with rust.stream('GET', f"/api/files/{row['id']}/content", headers=auth(owner)) as response:
            assert response.status_code == 200
            assert len(next(response.iter_bytes(4096))) == 4096
    deadline = time.monotonic()+3
    while True:
        with connection() as db:
            active = db.execute("SELECT state,wait_event_type,wait_event,extract(epoch FROM clock_timestamp()-xact_start)::float AS seconds,CASE WHEN query LIKE 'BEGIN%%' THEN 'begin' WHEN query LIKE 'COMMIT%%' THEN 'commit' WHEN query LIKE 'ROLLBACK%%' THEN 'rollback' ELSE 'read' END AS phase FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND xact_start IS NOT NULL").fetchall()
        if not active:
            break
        assert time.monotonic()<deadline, 'Interrupted download retained its database transaction: '+str(active)
        time.sleep(.02)
    compare(rust, owner, row, {'Range': 'bytes=0-100'})


@pytest.mark.parametrize('mode', ['valid', 'redirect', 'unallowed', 'range_ignored', 'etag_changed', 'short_body', 'revoke_during_open'])
def test_s3_network_boundaries(destination, request, monkeypatch, mode):
    from concurrent.futures import ThreadPoolExecutor
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread
    import os
    import re
    owner, user, location = destination
    data = bytes(n % 251 for n in range(350000))
    row = stored(user, location, data, True)
    payload = (Path(os.environ['LUMEN_DATA'])/'files'/row['storage_key']).read_bytes()
    reached, release = Event(), Event()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_HEAD(self):
            calls.append(('HEAD', self.path))
            if mode == 'revoke_during_open':
                reached.set()
                assert release.wait(5)
            if mode == 'redirect' and not self.path.startswith('/redirected'):
                self.send_response(302)
                self.send_header('Location', '/redirected')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('ETag', '"immutable-fixture"')
            self.send_header('Last-Modified', 'Thu, 01 Jan 2026 00:00:00 GMT')
            self.end_headers()

        def do_GET(self):
            calls.append(('GET', self.path, self.headers.get('If-Match'), self.headers.get('Range')))
            assert self.headers.get('Authorization', '').startswith('AWS4-HMAC-SHA256 ')
            if mode == 'etag_changed':
                self.send_response(412)
                self.end_headers()
                return
            match = re.fullmatch(r'bytes=(\d+)-(\d+)', self.headers.get('Range', ''))
            assert match
            start, end = map(int, match.groups())
            chunk = payload[start:end+1]
            self.send_response(200 if mode == 'range_ignored' else 206)
            if mode != 'range_ignored':
                self.send_header('Content-Range', f'bytes {start}-{end}/{len(payload)}')
            self.send_header('Content-Length', str(len(chunk)))
            self.send_header('ETag', '"immutable-fixture"')
            self.send_header('Last-Modified', 'Thu, 01 Jan 2026 00:00:00 GMT')
            self.end_headers()
            self.wfile.write(chunk[:-1] if mode == 'short_body' else chunk)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{server.server_port}'
    config = dict(endpoint=url, region='us-east-1', bucket='synthetic', access_key='fixture-key', secret_key='fixture-secret')
    monkeypatch.setenv('LUMEN_STORAGE_S3_ORIGINS', 'http://127.0.0.1:1' if mode == 'unallowed' else url)
    with connection() as db:
        db.execute("UPDATE storage_targets SET kind='s3',config_cipher=%s WHERE id=%s", (cipher().encrypt(json.dumps(config).encode()).decode(), location['id']))
    try:
        rust = request.getfixturevalue('rust_server')
        headers = auth(owner)
        path = f"/api/files/{row['id']}/content"
        if mode == 'revoke_during_open':
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(rust.get, path, headers=headers)
                assert reached.wait(3)
                owner.post('/api/auth/logout').raise_for_status()
                release.set()
                response = future.result(4)
            assert response.status_code == 401
        else:
            response = rust.get(path, headers=headers)
            assert response.status_code == (200 if mode == 'valid' else 503), response.text[:200]
        if mode == 'valid':
            assert response.content == data
            assert all(call[2] == '"immutable-fixture"' for call in calls if call[0] == 'GET')
        else:
            assert 'fixture-secret' not in response.text and url not in response.text
        assert not any('/redirected' in call[1] for call in calls)
        if mode == 'unallowed':
            assert calls == []
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(3)


@pytest.mark.parametrize('purpose,area', [('user', 'drive'), ('note_asset', 'notes'), ('context', 'tasks')])
def test_mobile_content_uses_its_current_object_grant(request, purpose, area):
    from test_mobile_scopes import paired_mobile
    owner, user, mobile, _ = paired_mobile()
    row = create(user, 'Mobile.txt', purpose=purpose)
    rust = request.getfixturevalue('rust_server')
    compare(rust, mobile, row)
    device = mobile.get('/api/me').json()['user']['device_id']
    access = '/api/devices/'+device+'/data-access'
    owner.put(access, json={'areas': [], 'revision': owner.get(access).json()['revision']}).raise_for_status()
    path = f"/api/files/{row['id']}/content"
    actual = rust.get(path, headers=auth(mobile))
    expected = mobile.get(path)
    assert actual.status_code == expected.status_code == 403
    owner.put(access, json={'areas': [area], 'revision': owner.get(access).json()['revision']}).raise_for_status()
    compare(rust, mobile, row)


def test_desktop_inbox_can_download_only_its_confirmed_copy(inbox_target, request, monkeypatch, tmp_path):
    from test_inbox import setup
    from test_inbox_attachments import incoming
    from test_desktop_inbox import connect
    owner, user, config = setup(monkeypatch, tmp_path)
    with connection() as db:
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (inbox_target[0],))
    message = incoming(owner, config, monkeypatch, b'Synthetic download attachment')
    _, desktop = connect(owner, user, ['inbox', 'drive'])
    copy = desktop.post('/api/inbox/messages/'+message['reference_id']+'/attachments/0/copy', json={'operation_id': str(uuid4()), 'target': 'reader'})
    copy.raise_for_status()
    rust = request.getfixturevalue('rust_server')
    compare(rust, desktop, copy.json())
    ordinary = create(user, 'Not an Inbox copy.txt')
    path = f"/api/files/{ordinary['id']}/content"
    response = rust.get(path, headers=auth(desktop))
    assert response.status_code == desktop.get(path).status_code == 403


def test_pdf_disconnect_releases_global_slot_and_spool(ready, request):
    import time
    from test_compose_pdf_jobs import create as pdf_create
    ready['raw'] += b'\n%' + b'x'*(12*1024*1024)
    task = pdf_create(ready)
    with connection() as db:
        identity = db.execute('SELECT input_id FROM compose_pdf_jobs WHERE task_id=%s', (task['id'],)).fetchone()['input_id']
    rust = request.getfixturevalue('rust_server')
    with rust.stream('GET', f'/api/files/{identity}/content', headers=auth(ready['owner'])) as response:
        assert response.status_code == 200
        assert next(response.iter_bytes(4096))
        with connection() as db:
            held = [db.execute('SELECT pg_try_advisory_xact_lock(%s) ok', (key,)).fetchone()['ok'] for key in (86249067, 86249068)]
            assert sorted(held) == [False, True]
    deadline = time.monotonic()+3
    while True:
        with connection() as db:
            available = [db.execute('SELECT pg_try_advisory_xact_lock(%s) ok', (key,)).fetchone()['ok'] for key in (86249067, 86249068)]
        if all(available):
            break
        assert time.monotonic()<deadline, 'PDF reader slot survived disconnection'
        time.sleep(.02)
    assert list(ready['scratch'].iterdir()) == []
