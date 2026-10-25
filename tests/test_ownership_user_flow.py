"""Normal clients use accounts and concrete resources, never an ownership selector."""
import hashlib
from uuid import uuid4
from test_auth import account
from test_project_sync import paired
from server.data_ownership import DataOwner
from server.db import connection


def test_personal_notes_drive_and_projects_without_containers(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    other, _ = account()
    native, _ = paired(owner, ['notes', 'drive', 'projects'])
    note_id = str(uuid4())
    saved = native.post('/bridge/notes/'+note_id, json=dict(revision=0,title='Keep',body='Offline text'))
    assert saved.status_code == 200, saved.text
    assert other.get('/api/documents/'+note_id).status_code == 404
    folder = native.post('/bridge/drive/folders', json=dict(id=str(uuid4()),name='Files'))
    assert folder.status_code == 200, folder.text
    upload = native.post('/bridge/drive/upload', data=dict(folder=folder.json()['id'],request_id=str(uuid4()),sha256=hashlib.sha256(b'content').hexdigest()),
                         files={'file':('sample.txt',b'content','text/plain')})
    assert upload.status_code == 200, upload.text
    page = native.get('/bridge/drive/inventory')
    assert page.status_code == 200, page.text
    assert page.json()['items'][0]['id'] == upload.json()['id']
    assert native.get('/bridge/drive/files/'+upload.json()['id']+'/content').content == b'content'
    project = owner.post('/api/project-collections', json=dict(id=str(uuid4()),title='Real project'))
    assert project.status_code == 200, project.text
    linked = owner.post('/api/project-collections/'+project.json()['id']+'/links',
                        json=dict(revision=project.json()['revision'],kind='note',resource_id=note_id))
    assert linked.status_code == 200, linked.text
    assert native.get('/bridge/workspaces').status_code == 404
    assert owner.post('/api/workspaces',json=dict(title='Invalid')).status_code == 404
    assert owner.post('/api/documents',json=dict(title='Invalid',workspace_id=str(uuid4()))).status_code == 422
    with connection() as db:
        assert db.execute("SELECT to_regclass('public.workspaces') AS name").fetchone()['name'] is None
        assert db.execute("SELECT to_regclass('public.memberships') AS name").fetchone()['name'] is None
        assert db.execute('SELECT data_owner FROM documents WHERE id=%s',(note_id,)).fetchone()['data_owner'] == DataOwner(user['id'])
        assert db.execute('SELECT data_owner FROM files WHERE id=%s',(upload.json()['id'],)).fetchone()['data_owner'] == DataOwner(user['id'])


def test_existing_project_notes_keep_ids_roles_and_revoke(isolated_database):
    owner, user = account()
    member, person = account()
    native, _ = paired(member, ['notes'])
    project, note = uuid4(), uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Existing project')",(project,user['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(project,person['id']))
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Existing','Keep')",
                   (note,DataOwner(user['id'],project),user['id']))
    route = '/bridge/notes/'+str(note)
    assert native.get(route).status_code == 200
    updated = native.post(route,json=dict(revision=1,title='Existing',body='Edited'))
    assert updated.status_code == 200 and updated.json()['applied'], updated.text
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s",(project,person['id']))
    assert native.get(route).json()['can_write'] is False
    assert native.post(route,json=dict(revision=2,title='Existing',body='Denied')).status_code == 403
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(project,person['id']))
    assert native.get(route).status_code == 404
    assert owner.get('/api/documents/'+str(note)).json()['body'] == 'Edited'
