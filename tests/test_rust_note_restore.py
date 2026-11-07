"""Native trash/restore retain historical content, identity and current consent."""
from server.db import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_rust_api import rust_server as rust_server, auth


def test_native_note_restore_history_and_desktop_trash(rust_server):
    owner, _, _, _, desktop, _, _ = connect()
    first = owner.post('/api/documents', json={'title':'First','body':'Original #keep','collection':'Journal','ai_override':True}).json()
    identity = first['id']
    path = '/api/notes/'+identity
    owner.patch('/api/documents/'+identity, json={'title':'Second','body':'Revised #next','revision':1,'ai_override':False}).raise_for_status()
    assert rust_server.post(path+'/restore', headers=auth(desktop), json={'revision':1,'version':1}).status_code == 409
    restored = rust_server.post(path+'/restore', headers=auth(desktop), json={'revision':2,'version':1})
    assert restored.status_code == 200, restored.text
    assert restored.json() == owner.get('/api/documents/'+identity).json()
    assert restored.json()['body'] == first['body'] and restored.json()['tags'] == ['keep']
    assert restored.json()['ai_override'] is False and restored.json()['revision'] == 3
    owner.delete('/api/documents/'+identity, params={'revision':3}).raise_for_status()
    for client in (owner,desktop):
        response = rust_server.get('/api/notes/trash', headers=auth(client))
        assert response.status_code == 200
        assert response.json() == client.get('/api/notes/trash').json()
    response = rust_server.post(path+'/restore', headers=auth(desktop), json={'revision':4})
    assert response.status_code == 200
    assert response.json()['revision'] == 5 and response.json()['body'] == first['body']
    assert response.json()['ai_override'] is False
    assert rust_server.get('/api/notes/trash', headers=auth(desktop)).json() == []
    assert rust_server.post(path+'/restore', headers=auth(desktop), json={'revision':5}).status_code == 409
    assert rust_server.post(path+'/restore', headers={**auth(desktop),'X-Lumen-CSRF':'wrong'}, json={'revision':5,'version':1}).status_code == 403
    assert rust_server.post(path+'/restore', headers=auth(desktop), json={'revision':0,'version':1}).status_code == 422


def test_native_restore_requires_current_write_membership(rust_server):
    owner, user = account()
    reader, person = account()
    stranger, _ = account()
    note = owner.post('/api/documents', json={'title':'Shared','body':'Content'}).json()
    shared = share(user,person,'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared,note['id']))
    path = '/api/notes/'+note['id']+'/restore'
    assert rust_server.post(path, headers=auth(reader), json={'revision':1,'version':1}).status_code == 403
    assert rust_server.post(path, headers=auth(stranger), json={'revision':1,'version':1}).status_code == 404
    owner.delete('/api/documents/'+note['id'], params={'revision':1}).raise_for_status()
    assert rust_server.get('/api/notes/trash', headers=auth(reader)).json()[0]['can_write'] is False
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id,person['id']))
    assert rust_server.post(path, headers=auth(reader), json={'revision':2}).status_code == 404
    assert rust_server.get('/api/notes/trash', headers=auth(reader)).json() == []


def test_native_restore_path_collision_and_missing_history(rust_server):
    owner, _ = account()
    note = owner.post('/api/documents', json={'title':'Old','body':'Keep'}).json()
    owner.delete('/api/documents/'+note['id'], params={'revision':1}).raise_for_status()
    other = owner.post('/api/documents', json={'title':'New','body':'Current'}).json()
    with connection() as db:
        path = db.execute('SELECT note_path FROM documents WHERE id=%s', (note['id'],)).fetchone()['note_path']
        db.execute('UPDATE documents SET note_path=%s WHERE id=%s', (path,other['id']))
    route = '/api/notes/'+note['id']+'/restore'
    assert rust_server.post(route, headers=auth(owner), json={'revision':2}).status_code == 409
    assert owner.get('/api/documents/'+other['id']).json()['body'] == 'Current'
    with connection() as db:
        db.execute('DELETE FROM note_versions WHERE document_id=%s', (note['id'],))
    assert rust_server.get('/api/notes/trash', headers=auth(owner)).json()[0]['restorable'] is False
    assert rust_server.post(route, headers=auth(owner), json={'revision':2}).status_code == 404
    for offset in ['invalid',-1,5001]:
        assert rust_server.get('/api/notes/trash', headers=auth(owner), params={'offset':offset}).status_code == 422
