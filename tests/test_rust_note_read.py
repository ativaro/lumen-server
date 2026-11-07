"""Existing paired Notes pages retain revision/tombstone and current grant projections."""
from uuid import uuid4

from server.db import connection
from test_account_sync import share
from test_auth import account
from test_project_sync import paired
from test_rust_api import auth, rust_server as rust_server


def test_native_notes_page_full_read_and_tombstone_parity(rust_server):
    owner, user = account()
    native, _ = paired(owner, ['notes'])
    headers = dict(native.headers)
    ids = [uuid4() for _ in range(106)]
    with connection() as db:
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) SELECT id,%s,%s,'note','Actual note','Grüezi 漢字' FROM unnest(%s::uuid[]) id", (user['data_owner'], user['id'], ids))
    path = '/bridge/notes'
    page = rust_server.get(path, headers=headers)
    assert page.status_code == 200, page.text
    assert page.json() == native.get(path).json()
    assert len(page.json()['items']) == 100 and page.json()['next']
    second = rust_server.get(path, headers=headers, params={'after': page.json()['next']})
    assert second.json() == native.get(path, params={'after': page.json()['next']}).json()
    assert len(second.json()['items']) == 6 and second.json()['next'] is None
    identity = page.json()['items'][0]['id']
    assert rust_server.get(path+'/'+identity, headers=headers).json() == native.get(path+'/'+identity).json()
    current = native.get(path+'/'+identity).json()
    assert native.post(path+'/'+identity, json={'revision': current['revision'], 'title': current['title'], 'body': '', 'deleted': True}).json()['applied']
    tombstone = rust_server.get(path+'/'+identity, headers=headers).json()
    assert tombstone == native.get(path+'/'+identity).json() and tombstone['deleted'] and tombstone['body'] == ''
    assert not {'data_owner', 'owner_user_id', 'owner_project_id'} & tombstone.keys()


def test_native_note_read_grants_kind_capabilities_and_revoke(rust_server):
    owner, user = account()
    member, person = account()
    other, _ = account()
    native, device = paired(member, ['notes'])
    headers = dict(native.headers)
    note = owner.post('/api/documents', json={'title': 'Shared', 'body': 'Actual source'}).json()
    shared = share(user, person, 'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared, note['id']))
    path = '/bridge/notes/'+note['id']
    response = rust_server.get(path, headers=headers)
    assert response.status_code == 200 and response.json() == native.get(path).json()
    assert response.json()['can_write'] is False
    hidden, _ = paired(other, ['notes'])
    assert rust_server.get(path, headers=dict(hidden.headers)).status_code == 404
    memory = member.post('/api/documents', json={'kind': 'memory', 'title': 'Separate', 'body': 'Not a note'}).json()
    assert rust_server.get('/bridge/notes/'+memory['id'], headers=headers).status_code == 404
    assert rust_server.get('/bridge/notes?after=invalid', headers=headers).status_code == 422
    assert rust_server.get(path).status_code == 401
    assert rust_server.get(path, headers=auth(member)).status_code == 401
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, person['id']))
    assert rust_server.get(path, headers=headers).status_code == 404
    assert rust_server.get('/bridge/notes', headers=headers).json() == {'items': [], 'next': None}
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device['id'],))
    assert rust_server.get('/bridge/notes', headers=headers).status_code == 403
