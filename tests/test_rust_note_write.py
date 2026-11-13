"""Offline Notes writes publish one revision/event and revoke old model vectors."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
import pytest

from server.db import connection
from memory_cache_fixture import Index
from server.memory_core import Entry
from test_account_sync import share
from test_auth import account
from test_project_sync import paired
from test_rust_api import rust_server as rust_server


@pytest.fixture
def writable_notes(monkeypatch, tmp_path, request):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    return request.getfixturevalue('rust_server'), tmp_path


def test_native_note_sync_replay_conflict_and_delete(rust_server):
    owner, _ = account()
    native, _ = paired(owner, ['notes'])
    identity = str(uuid4())
    path = '/bridge/notes/'+identity
    headers = dict(native.headers)
    body = {'revision': 0, 'title': 'Grüezi 漢字', 'body': '# Actual source', 'path': 'Team/Plan.md'}
    response = rust_server.post(path, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['applied'] and response.json()['note']['revision'] == 1
    assert response.json() == native.post(path, json=body).json()
    assert rust_server.post(path, headers=headers, json=body).json() == response.json()
    assert 'can_write' not in response.json()['note']
    changed = owner.patch('/api/documents/'+identity, json={'revision': 1, 'title': 'Web change', 'body': 'Keep current'}).json()
    stale = rust_server.post(path, headers=headers, json={**body, 'body': 'Offline change'})
    assert stale.json()['applied'] is False and stale.json()['note']['body'] == 'Keep current'
    deleted = rust_server.post(path, headers=headers, json={**body, 'revision': changed['revision'], 'deleted': True})
    assert deleted.status_code == 200 and deleted.json()['note']['body'] == '' and deleted.json()['note']['deleted']
    assert rust_server.post(path, headers=headers, json={**body, 'revision': changed['revision'], 'deleted': True}).json() == deleted.json()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE payload->>'id'=%s AND kind IN ('document.changed','document.deleted')", (identity,)).fetchone()['n'] == 3


def test_native_note_assets_paths_and_exact_revision(writable_notes):
    rust_server, _ = writable_notes
    owner, _ = account()
    native, _ = paired(owner, ['notes'])
    raw = b'Actual immutable note attachment'
    checksum = hashlib.sha256(raw).hexdigest()
    asset = native.post('/bridge/notes/assets/'+checksum, content=raw)
    assert asset.status_code == 200
    identity = str(uuid4())
    path = '/bridge/notes/'+identity
    headers = dict(native.headers)
    body = {'revision': 0, 'title': 'Attached', 'body': 'Actual source', 'assets': [{'path': 'attachments/'+checksum+'.bin', 'sha256': checksum}], 'path': 'Files/Plan.md'}
    response = rust_server.post(path, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json() == native.post(path, json=body).json()
    current = response.json()['note']
    no_assets = {k: v for k, v in body.items() if k != 'assets'}
    saved = rust_server.post(path, headers=headers, json={**no_assets, 'revision': current['revision'], 'body': 'New content'}).json()['note']
    assert saved['note_assets'] == current['note_assets']
    cleared = rust_server.post(path, headers=headers, json={**no_assets, 'revision': saved['revision'], 'body': 'New content', 'assets': []}).json()['note']
    assert cleared['note_assets'] == []
    for changes in ({'path': '../outside.md'}, {'path': 'attachments/not-a-note.md'}, {'title': '\0'}, {'body': '\0'}, {'assets': None}, {'assets': [{'path': 'attachments/x.bin', 'sha256': checksum}]}, {'data_owner': None}):
        assert rust_server.post(path, headers=headers, json={**body, **changes}).status_code == 422
    missing = '0'*64
    assert rust_server.post(path, headers=headers, json={**body, 'assets': [{'path': 'attachments/'+missing+'.bin', 'sha256': missing}]}).status_code == 409


def test_native_note_shared_readers_and_hidden_ids(rust_server):
    owner, user = account()
    member, person = account()
    stranger, _ = account()
    note = owner.post('/api/documents', json={'title': 'Shared', 'body': 'Keep'}).json()
    shared = share(user, person, 'editor')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared, note['id']))
    native, _ = paired(member, ['notes'])
    a, _ = paired(owner, ['notes'])
    path = '/bridge/notes/'+note['id']
    body = {'revision': 1, 'title': 'Shared', 'body': 'Member change'}
    def edit(pair):
        client, text = pair
        return rust_server.post(path, headers=dict(client.headers), json={**body, 'body': text})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(edit, ((native, 'Member change'), (a, 'Owner change'))))
    assert all(r.status_code == 200 for r in responses)
    assert sorted(r.json()['applied'] for r in responses) == [False, True]
    assert all(r.json()['note']['revision'] == 2 for r in responses)
    with connection() as db:
        assert db.execute('SELECT data_owner FROM documents WHERE id=%s', (note['id'],)).fetchone()['data_owner'] == shared
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (shared.project_id, person['id']))
    assert rust_server.post(path, headers=dict(native.headers), json={**body, 'revision': 2}).status_code == 403
    hidden, _ = paired(stranger, ['notes'])
    assert rust_server.post(path, headers=dict(hidden.headers), json=body).status_code == 409
    memory = member.post('/api/documents', json={'kind': 'memory', 'title': 'Separate', 'body': 'Not a note'}).json()
    assert rust_server.post('/bridge/notes/'+memory['id'], headers=dict(native.headers), json=body).status_code == 409
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, person['id']))
    assert rust_server.post(path, headers=dict(native.headers), json={**body, 'revision': 2}).status_code == 409


def test_native_note_edits_invalidate_existing_model_cache(writable_notes):
    rust_server, tmp_path = writable_notes
    owner, user = account()
    native, _ = paired(owner, ['notes'])
    note = owner.post('/api/documents', json={'title': 'Actual', 'body': 'Old content'}).json()
    cache = tmp_path/'memory-index/accounts'/str(user['id'])/('a'*64+'.sqlite3')
    cache.parent.mkdir(parents=True)
    old_worker = Index(cache)
    entry = Entry(note['id'], 'Actual', 'Old content', '1', str(user['id']), kind='note', allowed=True)
    old_worker.prepare([entry], str(user['id']))
    old_worker.db.execute('INSERT INTO vectors VALUES(?,?,?)', (note['id'], 0, b'old-vector'))
    old_worker.db.commit()
    inode = cache.stat().st_ino
    try:
        old_worker.db.execute('BEGIN IMMEDIATE')
        blocked = rust_server.post('/bridge/notes/'+note['id'], headers=dict(native.headers), json={'revision': 1, 'title': 'Actual', 'body': 'New content'}, timeout=5)
        assert blocked.status_code == 503, blocked.text
        assert str(tmp_path) not in blocked.text
        assert owner.get('/api/documents/'+note['id']).json()['body'] == 'Old content'
        with connection() as db:
            assert db.execute("SELECT count(*) n FROM events WHERE payload->>'id'=%s AND kind='document.changed'", (note['id'],)).fetchone()['n'] == 1
        old_worker.db.rollback()
        response = rust_server.post('/bridge/notes/'+note['id'], headers=dict(native.headers), json={'revision': 1, 'title': 'Actual', 'body': 'New content'})
        assert response.status_code == 200, response.text
        assert response.json()['note']['body'] == 'New content'
        assert cache.stat().st_ino == inode
        assert old_worker.db.execute('SELECT count(*) FROM records').fetchone()[0] == 0
        assert old_worker.db.execute('SELECT count(*) FROM vectors').fetchone()[0] == 0
        assert old_worker.db.execute("INSERT INTO vectors SELECT id,1,x'ffff' FROM records WHERE id=? AND revision='1'", (note['id'],)).rowcount == 0
        old_worker.db.commit()
    finally:
        old_worker.close()


def test_native_note_quota_does_not_block_replay(rust_server):
    owner, user = account()
    native, _ = paired(owner, ['notes'])
    with connection() as db:
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) SELECT gen_random_uuid(),%s,%s,'note','Existing','' FROM generate_series(1,4999)", (user['data_owner'], user['id']))
        existing = db.execute("SELECT id FROM documents WHERE kind='note' AND data_owner=%s LIMIT 1", (user['data_owner'],)).fetchone()['id']
    body = {'revision': 0, 'title': 'Existing', 'body': ''}
    second, _ = paired(owner, ['notes'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda client: rust_server.post('/bridge/notes/'+str(uuid4()), headers=dict(client.headers), json=body), (native, second)))
    assert sorted(r.status_code for r in responses) == [200, 413]
    assert rust_server.post('/bridge/notes/'+str(uuid4()), headers=dict(native.headers), json=body).status_code == 413
    replay = rust_server.post('/bridge/notes/'+str(existing), headers=dict(native.headers), json=body)
    assert replay.status_code == 200 and replay.json()['applied']


def test_native_small_notes_do_not_reject_ten_concurrent_users(rust_server):
    clients = [paired(account()[0], ['notes'])[0] for _ in range(10)]
    barrier = Barrier(10)
    def create(client):
        barrier.wait(timeout=5)
        return rust_server.post('/bridge/notes/'+str(uuid4()), headers=dict(client.headers), json={'revision': 0, 'title': 'Concurrent', 'body': 'Small real note'}, timeout=10)
    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(create, clients))
    assert [r.status_code for r in responses] == [200]*10
    assert all(r.json()['applied'] and r.json()['note']['revision'] == 1 for r in responses)


def test_native_note_publication_waits_for_existing_search_snapshot(writable_notes):
    rust_server, tmp_path = writable_notes
    owner, user = account()
    native, _ = paired(owner, ['notes'])
    note = owner.post('/api/documents', json={'title':'Actual','body':'Old source'}).json()
    cache = tmp_path/'memory-index/accounts'/str(user['id'])/('a'*64+'.sqlite3')
    cache.parent.mkdir(parents=True)
    old_worker = Index(cache)
    entry = Entry(note['id'],'Actual','Old source','1',str(user['id']),kind='note',allowed=True)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with connection() as blocker:
                blocker.execute('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))', (str(user['data_owner']),))
                pending = pool.submit(rust_server.post, '/bridge/notes/'+note['id'], headers=dict(native.headers), json={'revision':1,'title':'Actual','body':'New source'}, timeout=5)
                deadline = time.monotonic()+2
                waiting = False
                while time.monotonic()<deadline and not pending.done():
                    with connection() as probe:
                        waiting = probe.execute('SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))) b', (blocker.info.backend_pid,)).fetchone()['b']
                    if waiting:
                        break
                    time.sleep(.01)
                assert not pending.done(), 'Publisher passed an existing search/event-cursor fence'
                assert waiting, 'Publication must actually wait for the existing owner fence'
                old_worker.prepare([entry], str(user['id']))
                old_worker.db.execute('INSERT INTO vectors VALUES(?,?,?)', (note['id'],0,b'old-snapshot'))
                old_worker.db.commit()
            response = pending.result(timeout=5)
        assert response.status_code == 200
        assert response.json()['note']['body'] == 'New source'
        assert old_worker.db.execute('SELECT count(*) FROM records').fetchone()[0] == 0
        assert old_worker.db.execute('SELECT count(*) FROM vectors').fetchone()[0] == 0
    finally:
        old_worker.close()
