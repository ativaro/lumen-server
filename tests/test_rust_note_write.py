"""Offline Notes writes publish one revision/event and revoke old model vectors."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
import pytest

import native_worker
from database import connection
from memory_cache_fixture import Index, cache_path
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




def cache(data, user, *ids):
    """One account's note index, as a search leaves it, holding these documents."""
    path = cache_path(data, str(user['id']), 'note')
    path.parent.mkdir(parents=True, exist_ok=True)
    index = Index(path)
    with index.db:
        for identity in ids:
            index.db.execute('INSERT INTO records(id,revision,digest,complete) VALUES(?,?,?,1)', (identity, '1', 'd'))
            index.db.execute('INSERT INTO vectors VALUES(?,0,?)', (identity, b'1234'))
    index.close()
    return path


def held(path):
    index = Index(path)
    try:
        rows = {row[0] for row in index.db.execute('SELECT id FROM records')}
        assert {row[0] for row in index.db.execute('SELECT id FROM vectors')} == rows
        return rows
    finally:
        index.close()


def test_saving_a_note_leaves_the_search_indexes_and_losing_a_right_takes_only_that_note(writable_notes):
    rust_server, data = writable_notes
    owner, user = account()
    other, person = account()
    note = owner.post('/api/documents', json={'title': 'One', 'body': 'text', 'ai_override': True}).json()
    mine = owner.post('/api/documents', json={'title': 'Two', 'body': 'text', 'ai_override': True}).json()
    theirs = other.post('/api/documents', json={'title': 'Theirs', 'body': 'text', 'ai_override': True}).json()
    own = cache(data, user, note['id'], mine['id'])
    foreign = cache(data, person, theirs['id'], note['id'])
    session = {'Cookie': 'lumen_session=' + owner.cookies['lumen_session'], 'Origin': 'http://testserver',
               'X-Lumen-CSRF': owner.headers['X-Lumen-CSRF']}
    path = '/api/documents/' + note['id']
    # A save that takes nobody's right away: every index stays as it is, it is scored only against what is current.
    saved = rust_server.patch(path, headers=session, json={'revision': 1, 'title': 'One', 'body': 'typed on'})
    assert saved.status_code == 200, saved.text
    assert held(own) == {note['id'], mine['id']} and held(foreign) == {theirs['id'], note['id']}
    # Closed to Lumen: exactly this note leaves every index, at once.
    locked = rust_server.patch(path, headers=session, json={'revision': 2, 'title': 'One', 'body': 'typed on', 'ai_override': False})
    assert locked.status_code == 200, locked.text
    assert held(own) == {mine['id']} and held(foreign) == {theirs['id']}
    # And so does a deleted one.
    removed = rust_server.delete('/api/documents/' + mine['id'] + '?revision=1', headers=session)
    assert removed.status_code == 200, removed.text
    assert held(own) == set() and held(foreign) == {theirs['id']}


def test_history_lists_each_writer_every_five_minutes_and_what_stood_before_a_big_removal(rust_server):
    owner, user = account()
    member, person = account()
    note = owner.post('/api/documents', json={'title': 'Shared', 'body': 'start'}).json()
    shared = share(user, person, 'editor')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared, note['id']))
    path = '/api/documents/' + note['id']
    session = lambda client: {'Cookie': 'lumen_session=' + client.cookies['lumen_session'], 'Origin': 'http://testserver',
                              'X-Lumen-CSRF': client.headers['X-Lumen-CSRF']}
    revision = 1
    def save(client, body):
        nonlocal revision
        response = rust_server.patch(path, headers=session(client), json={'revision': revision, 'title': 'Shared', 'body': body})
        assert response.status_code == 200, response.text
        revision = response.json()['revision']
    def listed(client):
        response = rust_server.get('/api/notes/' + note['id'] + '/versions', headers=session(client))
        assert response.status_code == 200, response.text
        return [(row['revision'], row.get('writer')) for row in response.json()]
    for text in ('a' * 100, 'a' * 200, 'a' * 500):
        save(owner, text)
    for text in ('a' * 500 + ' member', 'a' * 500 + ' member wrote'):
        save(member, text)
    with connection() as db:
        # All within one window of five minutes, whatever the time the test runs at.
        db.execute("UPDATE note_versions SET updated=date_bin('5 minutes',updated,'2000-01-01')+interval '1 second' WHERE document_id=%s", (note['id'],))
        assert db.execute('SELECT count(*) n FROM note_versions WHERE document_id=%s', (note['id'],)).fetchone()['n'] == 6
    # One entry for each writer: the member's last, her own last, and the start from before writers were kept.
    seen = listed(owner)
    assert [r for r, _ in seen] == [6, 4, 1], seen
    assert seen[0][1] and seen[1][1] is None, seen
    assert [r for r, _ in listed(member)] == [6, 4, 1] and listed(member)[1][1], listed(member)
    # Much taken out: the state from before is listed, although it is not the newest of its window.
    save(owner, 'gone')
    seen = listed(owner)
    assert [r for r, _ in seen] == [7, 6, 1], seen
    # What lies between them goes after 30 days, not before, and the list stays as it is.
    def kept(days):
        with connection() as db:
            db.execute("UPDATE note_versions SET updated=updated-make_interval(days=>%s) WHERE document_id=%s", (days, note['id']))
        native_worker.step('versions')
        with connection() as db:
            return [row['revision'] for row in db.execute('SELECT revision FROM note_versions WHERE document_id=%s ORDER BY revision', (note['id'],)).fetchall()]
    assert kept(29) == [1, 2, 3, 4, 5, 6, 7] and listed(owner) == seen
    assert kept(2) == [1, 6, 7] and listed(owner) == seen
    # Another long text after the big removal: what was taken out stays in the list, however often is tidied up.
    save(owner, 'b' * 500)
    with connection() as db:
        db.execute("UPDATE note_versions SET updated=(SELECT updated FROM note_versions WHERE document_id=%s AND revision=7) WHERE document_id=%s AND revision=8", (note['id'],) * 2)
    seen = listed(owner)
    assert [r for r, _ in seen] == [8, 6, 1], seen
    for _ in range(2):
        assert kept(0) == [1, 6, 7, 8] and listed(owner) == seen
