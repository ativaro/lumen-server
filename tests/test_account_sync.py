"""Account sync preserves resource ACLs, receipts, and permission-bound cursors."""

from uuid import uuid4
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account
from test_project_sync import paired


def share(owner, reader, role='reader'):
    project = uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Existing shared project')", (project, owner['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,%s)", (project, reader['id'], role))
    return DataOwner(owner['id'], project)


def test_account_inventory_rights_cursor_and_revocation(isolated_database):
    _, user = account()
    owner, visible = account()
    foreign, hidden = account()
    me, _ = paired(owner, ['drive'])
    shared = share(user, visible)
    with connection() as db:
        share_id = uuid4()
        db.execute("INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256) VALUES(%s,%s,%s,%s,'visible.txt','text/plain',0,%s)", (share_id, share_id, shared, user['id'], '0'*64))
    response = me.get('/bridge/drive/inventory')
    assert response.status_code == 200, response.text
    page = response.json()
    assert page['items'][0]['family'] == str(share_id)
    assert page['items'][0]['can_write'] is False
    other, _ = paired(foreign, ['drive'])
    assert other.get('/bridge/drive/changes', params={'cursor': page['cursor']}).status_code == 409
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, visible['id']))
    assert me.get('/bridge/drive/changes', params={'cursor': page['cursor']}).status_code == 409
    assert me.get('/bridge/drive/inventory').json()['items'] == []
    assert me.get('/bridge/drive/spaces').status_code == 404


def test_notes_read_all_authorized_write_original_and_tombstones(isolated_database):
    owner, first = account()
    member, second = account()
    _, hidden = account()
    a, _ = paired(owner, ['notes'])
    b, device = paired(member, ['notes'])
    identity = str(uuid4())
    path = '/bridge/notes/' + identity
    saved = a.post(path, json={'revision': 0, 'title': 'One', 'body': 'Original'})
    assert saved.status_code == 200, saved.text
    shared = share(first, second, 'editor')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared,identity))
    assert b.get('/bridge/notes').json()['items'][0]['id'] == identity
    change = {'revision': 1, 'title': 'One', 'body': 'Shared edit'}
    assert b.post(path, json=change).json()['applied']
    assert b.post(path, json=change).json()['note']['revision'] == 2
    with connection() as db:
        assert db.execute('SELECT data_owner FROM documents WHERE id=%s', (identity,)).fetchone()['data_owner'] == shared
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (shared.project_id, second['id']))
    assert b.post(path, json={**change, 'revision': 2}).status_code == 403
    assert b.get(path).json()['can_write'] is False
    assert 'workspace_id' not in b.get(path).json()
    assert a.post(path, json={'revision': 2, 'title': 'One', 'body': '', 'deleted': True}).json()['applied']
    assert b.get('/bridge/notes').json()['items'][0]['deleted']
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, second['id']))
    assert b.get(path).status_code == 404
    assert b.get('/bridge/notes').json()['items'] == []


def test_new_upload_without_scope_preserves_intent_on_retry(isolated_database, tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    client, _ = paired(owner, ['drive'])
    payload = b'account upload'
    request_id = str(uuid4())
    body = dict(name='sample.txt', size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    path = '/bridge/drive/uploads/' + request_id
    response = client.post(path, json=body)
    assert response.status_code == 200, response.text
    key = response.json()['id']
    assert client.post(path, json=body).json()['id'] == key
    assert client.post(path, json={**body, 'name': 'changed.txt'}).status_code == 409
    chunk = client.put('/bridge/drive/uploads/' + key, params={'offset': 0}, content=payload)
    assert chunk.status_code == 200, chunk.text
    result = client.post('/bridge/drive/uploads/' + key + '/finish')
    assert result.status_code == 200, result.text
    assert 'workspace_id' not in result.json()
    assert result.json()['can_write'] is True
    assert client.post('/bridge/drive/uploads/' + key + '/finish').json()['can_write'] is True
    assert 'workspace_id' not in client.post('/bridge/drive/uploads/' + key + '/finish').json()
    assert client.post('/bridge/drive/uploads/' + key + '/finish').json()['id'] == result.json()['id']
    assert client.get('/bridge/drive/files/' + key + '/content').content == payload


def test_no_legacy_selector_and_immutable_upload_target(isolated_database, tmp_path, monkeypatch):
    import hashlib
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    first, owner = account()
    second, member = account()
    a, _ = paired(first, ['drive', 'notes'])
    b, device = paired(second, ['drive', 'notes'])
    shared = share(owner, member, 'editor')
    folder = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,'Shared')", (folder,shared))
    legacy = str(uuid4())
    for endpoint in ['/bridge/drive/inventory', '/api/drive/inventory', '/bridge/notes', '/bridge/note-collections']:
        caller = second if endpoint.startswith('/api/') else b
        assert caller.get(endpoint, params={'workspace': legacy}).status_code == 410
    assert 'workspace_id' not in b.get('/bridge/me').json()
    assert b.get('/bridge/me').json()['can_create']
    assert all('workspace_id' not in row for row in b.get('/bridge/drive/inventory').json()['folders'])
    body = dict(workspace=legacy, name='legacy.txt', size=0, sha256=hashlib.sha256(b'').hexdigest())
    path = '/bridge/drive/uploads/' + str(uuid4())
    assert b.post(path, json=body).status_code == 410
    assert b.post(path, json={**body, 'folder':folder}).status_code == 410
    body.pop('workspace')
    body['folder'] = folder
    response = b.post(path, json=body)
    assert response.status_code == 200, response.text
    session = response.json()['id']
    assert b.post(path, json=body).json()['id'] == session
    assert b.post(path, json={**body, 'workspace': str(uuid4())}).status_code == 410
    assert b.post('/bridge/drive/uploads/' + session + '/finish').status_code == 200
    with connection() as db:
        assert db.execute('SELECT data_owner FROM files WHERE id=%s', (session,)).fetchone()['data_owner'] == shared
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, member['id']))
    revoked = b.post(path, json=body)
    assert revoked.status_code == 404, revoked.text
    assert b.get('/bridge/drive/uploads/' + session).status_code == 404
    assert b.post('/bridge/drive/uploads/' + session + '/finish').status_code == 404
    with connection() as db:
        assert db.execute('SELECT data_owner FROM files WHERE id=%s',(session,)).fetchone()['data_owner'] == shared
    assert b.get('/bridge/drive/files/' + session + '/content').status_code == 404
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    assert b.get('/bridge/drive/inventory').status_code == 401


def test_notes_pagination_and_ambiguous_collection_removal_preserves_sources(isolated_database):
    first, owner = account()
    second, member = account()
    client, _ = paired(second, ['notes'])
    shared = share(owner, member, 'editor')
    with connection() as db:
        for number in range(201):
            db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note',%s,'')", (uuid4(), shared, owner['id'], str(number)))
        for target in (shared, member['data_owner']):
            db.execute("INSERT INTO note_collections(data_owner,name) VALUES(%s,'Duplicate')", (target,))
    seen, after = set(), None
    while True:
        page = client.get('/bridge/notes', params={'after': after} if after else {}).json()
        ids = {r['id'] for r in page['items']}
        assert not seen & ids
        seen |= ids
        after = page['next']
        if after is None: break
    assert len(seen) == 201
    result = client.post('/bridge/note-collections', json=dict(before=['Duplicate'], after=[]))
    assert result.status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM note_collections WHERE name='Duplicate'").fetchone()['n'] == 2
    note = str(uuid4())
    body = dict(revision=0, title='Unsent old note', body='Keep locally')
    assert client.post('/bridge/notes/' + note, params={'workspace': str(uuid4())}, json=body).status_code == 410
    assert client.get('/bridge/notes/' + note).status_code == 404
    assert client.post('/bridge/notes/assets/' + '0'*64, params={'note': note}, content=b'').status_code == 404


def test_project_links_require_both_project_and_resource_grants(isolated_database):
    owner, first = account()
    other, second = account()
    a, _ = paired(owner, ['projects', 'notes'])
    denied, _ = paired(owner, ['projects'])
    b, _ = paired(other, ['projects', 'notes'])
    identity, note = str(uuid4()), str(uuid4())
    project = '/bridge/projects/' + identity
    assert a.post(project, json={'title': 'References'}).status_code == 200
    assert b.post('/bridge/notes/' + note, json=dict(revision=0, title='Private', body='Secret')).status_code == 200
    revision = a.get(project).json()['collection_revision']
    links = [dict(kind='note', resource_id=note)]
    assert a.post(project+'/links', json=dict(revision=revision, links=links)).status_code == 404
    shared = share(second, first, 'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s',(shared,note))
    assert denied.post(project+'/links', json=dict(revision=revision, links=links)).status_code == 403
    applied = a.post(project+'/links', json=dict(revision=revision, links=links))
    assert applied.status_code == 200, applied.text
    assert a.post(project+'/links', json=dict(revision=revision, links=links)).json()['revision'] == applied.json()['revision']
    assert a.post(project+'/links', json=dict(revision=revision, links=[])).status_code == 409
    assert b.get(project).status_code == 404
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id, first['id']))
    assert a.get('/bridge/notes/' + note).status_code == 404
    assert a.get(project).json()['links'] == links  # IDs retain the relation, never the hidden body.
    with connection() as db:
        db.execute("INSERT INTO project_collection_members(project_id,user_id,role) VALUES(%s,%s,'reader')", (identity, second['id']))
    assert b.get(project).status_code == 200
    assert b.post(project+'/links', json=dict(revision=applied.json()['revision'], links=[])).status_code == 404
    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (identity, second['id']))
    assert b.get(project).status_code == 404
    assert a.get(project).status_code == 200
