"""Browser and streamed Desktop Notes read existing collections, templates and history."""
from server.db import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_rust_api import rust_server as rust_server, auth


def test_native_note_history_full_revision_parity_and_desktop(rust_server):
    owner, user, _, _, desktop, _, _ = connect()
    note = owner.post('/api/documents', json={'title': 'First', 'body': 'Actual version one'}).json()
    updated = owner.patch('/api/documents/'+note['id'], json={'revision': note['revision'], 'title': 'Second', 'body': 'Actual version two'}).json()
    path = '/api/notes/'+note['id']+'/versions'
    for client in (owner, desktop):
        for suffix in ('', '/1'):
            actual = rust_server.get(path+suffix, headers=auth(client))
            assert actual.status_code == 200, actual.text
            assert actual.json() == client.get(path+suffix).json()
    assert owner.delete('/api/documents/'+note['id'], params={'revision': updated['revision']}).status_code == 200
    assert rust_server.get(path, headers=auth(desktop)).json() == owner.get(path).json()
    assert rust_server.get(path+'/0', headers=auth(owner)).status_code == 404
    assert rust_server.get(path+'/1', headers=auth(owner), params={'offset':'ignored'}).json() == owner.get(path+'/1', params={'offset':'ignored'}).json()
    memory = owner.post('/api/documents', json={'kind': 'memory', 'title': 'Private memory'}).json()
    for client in (owner, desktop):
        wrong = '/api/notes/'+memory['id']+'/versions'
        assert rust_server.get(wrong, headers=auth(client)).status_code == client.get(wrong).status_code == 404
    for params in ({'offset': -1}, {'offset': 5001}, {'offset': 'invalid'}):
        assert rust_server.get(path, headers=auth(owner), params=params).status_code == 422


def test_native_note_history_current_parent_membership(rust_server):
    owner, user = account()
    member, person = account()
    foreign, _ = account()
    shared = share(user, person, 'reader')
    note = owner.post('/api/documents', json={'title': 'One', 'body': 'Keep history private'}).json()
    owner.patch('/api/documents/'+note['id'], json={'revision': 1, 'title': 'Two', 'body': 'Current source'})
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (shared,note['id']))
    path = '/api/notes/'+note['id']+'/versions'
    assert rust_server.get(path, headers=auth(member)).json() == member.get(path).json()
    assert rust_server.get(path+'/1', headers=auth(foreign)).status_code == 404
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s', (shared.project_id,person['id']))
    assert rust_server.get(path+'/1', headers=auth(member)).status_code == 404
    assert rust_server.get(path).status_code == 401


def test_native_note_collection_and_template_descriptors(rust_server):
    owner, user, _, _, desktop, _, _ = connect()
    owner.post('/api/note-collections', json={'collection': 'Empty/Kept'})
    first = owner.post('/api/documents', json={'title': 'Actual template', 'body': '# Template', 'collection': 'Vorlagen/Team'}).json()
    other, _ = account()
    other.post('/api/documents', json={'title': 'Hidden template', 'collection': 'Vorlagen'})
    for client in (owner, desktop):
        for path, params in (('/api/note-collections', {}), ('/api/note-templates', {}), ('/api/note-templates', {'q': 'template'}), ('/api/note-templates', {'q': 'missing'})):
            response = rust_server.get(path, headers=auth(client), params=params)
            assert response.status_code == 200, response.text
            assert response.json() == client.get(path, params=params).json()
    assert rust_server.get('/api/note-templates', headers=auth(owner), params={'q': 'x'*201}).status_code == 422
    assert any(v['id'] == first['id'] for v in rust_server.get('/api/note-templates', headers=auth(desktop)).json())
