"""Paired collection reconciliation keeps existing CAS and live ownership rules."""
from concurrent.futures import ThreadPoolExecutor
import json
import socket
import time

from server.db import connection
from test_account_sync import share
from test_auth import account
from test_project_sync import paired
from test_rust_api import auth, rust_server as rust_server


def test_native_collection_sync_replay_conflict_and_nonempty(rust_server):
    browser, _ = account()
    native, _ = paired(browser, ['notes'])
    headers = dict(native.headers)
    path = '/bridge/note-collections'
    initial = rust_server.get(path, headers=headers)
    assert initial.status_code == 200, initial.text
    assert initial.json() == native.get(path).json() == {'names': []}
    body = {'before': [], 'after': ['Nested/Empty', 'Empty', 'Empty', 'Zürich/漢字']}
    first = rust_server.post(path, headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json() == {'applied': True, 'names': sorted(set(body['after']))}
    assert rust_server.post(path, headers=headers, json=body).json() == first.json()
    assert native.get(path).json() == {'names': first.json()['names']}
    assert native.post(path, json={'before': first.json()['names'], 'after': ['Kept']}).json()['applied']
    stale = rust_server.post(path, headers=headers, json={'before': first.json()['names'], 'after': []})
    assert stale.json() == {'applied': False, 'names': ['Kept']}
    note = browser.post('/api/documents', json={'title': 'Actual source', 'body': 'Preserve', 'collection': 'Kept/Sub'}).json()
    current = rust_server.get(path, headers=headers).json()['names']
    assert rust_server.post(path, headers=headers, json={'before': current, 'after': []}).status_code == 409
    assert browser.get('/api/documents/'+note['id']).json()['body'] == 'Preserve'


def test_native_collection_scope_validation_and_revocation(rust_server):
    browser, _ = account()
    native, device = paired(browser, ['notes'])
    denied, _ = paired(browser, [])
    headers = dict(native.headers)
    path = '/bridge/note-collections'
    assert rust_server.get(path).status_code == 401
    assert rust_server.get(path, headers=auth(browser)).status_code == 401
    assert rust_server.get(path, headers=dict(denied.headers)).status_code == 403
    for name in ('../escape', 'attachments', '/absolute', ' bad', 'bad ', 'a//b', 'a\\b', '.hidden', 'é'*101, 'x'*201, 'a/'*251+'last'):
        body = {'before': [], 'after': [name]}
        assert rust_server.post(path, headers=headers, json=body).status_code == native.post(path, json=body).status_code == 422
    for field in ('workspace', 'workspace_id', 'data_owner', 'owner_user_id', 'owner_project_id', 'legacy_receipt_owner'):
        assert rust_server.post(path, headers=headers, json={'before': [], 'after': [], field: None}).status_code == 422
    assert rust_server.get(path+'?workspace=retired', headers=headers).status_code == 410
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
    assert rust_server.get(path, headers=headers).status_code == 403
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    assert rust_server.get(path, headers=headers).status_code == 401


def test_native_collections_competing_writes_and_shared_readers(rust_server):
    owner, user = account()
    member, person = account()
    foreign, _ = account()
    shared = share(user, person, 'reader')
    with connection() as db:
        db.execute("INSERT INTO note_collections(data_owner,name) VALUES(%s,'Shared')", (shared,))
    native, _ = paired(member, ['notes'])
    headers = dict(native.headers)
    path = '/bridge/note-collections'
    assert rust_server.get(path, headers=headers).json() == {'names': ['Shared']}
    denied = rust_server.post(path, headers=headers, json={'before': ['Shared'], 'after': []})
    assert denied.status_code == 403, denied.text
    hidden, _ = paired(foreign, ['notes'])
    assert rust_server.get(path, headers=dict(hidden.headers)).json() == {'names': []}
    a, _ = paired(owner, ['notes'])
    b, _ = paired(owner, ['notes'])
    def change(pair):
        client, name = pair
        return rust_server.post(path, headers=dict(client.headers), json={'before': ['Shared'], 'after': ['Shared', name]})
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change, ((a, 'A'), (b, 'B'))))
    assert all(r.status_code == 200 for r in results)
    assert sorted(r.json()['applied'] for r in results) == [False, True]
    assert len(rust_server.get(path, headers=dict(a.headers)).json()['names']) == 2
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, person['id']))
    assert rust_server.get(path, headers=headers).json() == {'names': []}


def test_native_collection_duplicate_names_require_explicit_resolution(rust_server):
    owner, user = account()
    _, person = account()
    shared = share(user, person, 'editor')
    with connection() as db:
        db.execute("INSERT INTO note_collections(data_owner,name) VALUES(%s,'Same'),(%s,'Same')", (user['data_owner'], shared))
    native, _ = paired(owner, ['notes'])
    response = rust_server.post('/bridge/note-collections', headers=dict(native.headers), json={'before': ['Same'], 'after': []})
    assert response.status_code == 409, response.text
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM note_collections WHERE name='Same'").fetchone()['n'] == 2


def test_native_collection_full_batch_and_owner_isolation(rust_server, record_property):
    owner, _ = account()
    foreign, _ = account()
    foreign.post('/api/note-collections', json={'collection': 'Protected'})
    native, _ = paired(owner, ['notes'])
    path = '/bridge/note-collections'
    headers = dict(native.headers)
    names = [f'Folder {i:04}' for i in range(5000)]
    started = time.monotonic()
    response = rust_server.post(path, headers=headers, json={'before': [], 'after': names}, timeout=15)
    assert response.status_code == 200, response.text
    assert response.json() == {'applied': True, 'names': names}
    assert rust_server.get(path, headers=headers).json() == {'names': names}
    assert rust_server.post(path, headers=headers, json={'before': names, 'after': ['Kept']}, timeout=15).json() == {'applied': True, 'names': ['Kept']}
    record_property('complete_5000_collection_roundtrip_seconds', time.monotonic()-started)
    assert foreign.get('/api/note-collections').json()[0]['name'] == 'Protected'
    assert rust_server.post(path, headers=headers, json={'before': [], 'after': names+['Too many']}).status_code == 422


def test_native_slow_collection_upload_releases_db_and_rechecks_device(rust_server):
    owner, _ = account()
    native, device = paired(owner, ['notes'])
    path = '/bridge/note-collections'
    body = json.dumps({'before': [], 'after': ['Must not save']}).encode()
    sockets = []
    try:
        for _ in range(2):
            stream = socket.create_connection((rust_server.base_url.host, rust_server.base_url.port), timeout=3)
            sockets.append(stream)
            stream.sendall((f'POST {path} HTTP/1.1\r\nHost: localhost\r\nAuthorization: {native.headers["Authorization"]}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nExpect: 100-continue\r\nConnection: close\r\n\r\n').encode())
            assert stream.recv(4096).startswith(b'HTTP/1.1 100 Continue'), 'Body reader was not admitted'
            stream.sendall(body[:1])
        busy = rust_server.post(path, headers=dict(native.headers), json={'before': [], 'after': []})
        assert busy.status_code == 503
        assert busy.headers['retry-after'] == '1'
        started = time.monotonic()
        with connection() as db:
            db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
        assert time.monotonic()-started < 1, 'A stalled body retained the device transaction'
        for stream in sockets:
            stream.sendall(body[1:])
            assert stream.recv(4096).startswith(b'HTTP/1.1 403'), 'Device grant was not rechecked after body reception'
        assert owner.get('/api/note-collections').json() == []
    finally:
        for stream in sockets:
            stream.close()
