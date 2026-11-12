from photo_fixtures import private_owner
from photo_fixtures import shared_library,revoke,project_folder,project_album
from uuid import uuid4
from test_auth import account
from test_photos import png, start
from server.db import connection
from server.task_execution import execute
def folder(client, data_owner, name, parent=None):
    if data_owner.project_id is not None and parent is None:return project_folder(client,data_owner,name)
    r = client.post('/api/file-folders', params={}, json={'name': name, 'parent_id': parent})
    assert r.status_code == 200, r.text
    return r.json()


def settings(client, data_owner, **data):
    with connection() as db:
        row=db.execute('SELECT id FROM photo_libraries WHERE data_owner=%s',(data_owner,)).fetchone()
    route='/api/photos/settings'
    current=client.get(route,params={'library_id':str(row['id'])} if row else {})
    if not data:return current
    data.setdefault('revision',current.json()['revision'])
    if row:data['library_id']=str(row['id'])
    return client.put(route,json=data)



def put(client, data_owner, name, **data):
    return client.post('/api/files', data={ **data}, files={'file': (name, png(), 'image/png')})


def test_directory_scope_reader_and_settings_permissions(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    guest, other = account()
    space=shared_library(owner,other)
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT DO NOTHING")
    root = folder(owner, space, 'Pictures')
    child = folder(owner, space, 'Trip', root['id'])
    outside = folder(owner, space, 'Documents')
    foreign = folder(guest, private_owner(other), 'Private')
    assert settings(owner, space).json()['enabled'] is False
    assert settings(owner, space, enabled=True).status_code == 422
    assert settings(owner, space, enabled=True, folder_id=foreign['id']).status_code == 404
    assert settings(guest, space, enabled=True, folder_id=root['id']).status_code == 403
    assert settings(owner, space, enabled=True, folder_id=root['id']).status_code == 200
    assert settings(owner, space, enabled=True, folder_id=root['id'], revision=0).status_code == 409
    inside = put(owner, space, 'Photo.png', folder=child['id']).json()
    external = put(owner, space, 'Scan.png', folder=outside['id']).json()
    unfiled = put(owner, space, 'Root.png').json()
    uploaded=put(owner,space,'New.png',photos='true',folder=root['id']).json()
    assert uploaded['folder_id'] == root['id']
    assert put(owner, space, 'Wrong.png', photos='true', folder=outside['id']).status_code == 409
    query = {}
    assert {p['id'] for p in guest.get('/api/photos', params=query).json()['items']} == {inside['id'], uploaded['id']}
    for file in (external, unfiled):
        assert owner.get('/api/photos/' + file['id']).status_code == 404
        assert start(owner, file).status_code == 404
        assert owner.get('/api/files/' + file['id'] + '/content?preview=true').status_code == 200
    task = start(owner, inside).json()
    album=project_album(owner,space,'Trip')
    owner.put('/api/photos/albums/' + album['id'] + '/items', json={'files': [inside['id']]})
    assert settings(owner, space, enabled=True, folder_id=outside['id']).status_code == 200
    execute(task['id'])
    assert owner.get('/api/tasks/' + task['id']).json()['state'] == 'failed'
    assert [p['id'] for p in owner.get('/api/photos', params=query).json()['items']] == [external['id']]
    assert owner.get('/api/photos/albums/' + album['id']).json()['count'] == 0
    assert owner.get('/api/photos/discover', params=query).json()['total'] == 1
    assert settings(owner, space, enabled=True, folder_id=root['id']).status_code == 200
    assert owner.get('/api/photos/albums/' + album['id']).json()['count'] == 1
    # Moving a whole subtree out immediately removes its contents from Photos.
    moved = owner.patch('/api/file-folders/' + child['id'], json={'name': 'Trip', 'parent_id': outside['id'], 'revision': child['revision']})
    assert moved.status_code == 200, moved.text
    assert owner.get('/api/photos/' + inside['id']).status_code == 404
    assert settings(owner, space, enabled=False, folder_id=root['id']).status_code == 200
    assert owner.get('/api/photos', params=query).json()['items'] == []
    assert put(owner,space,'Disabled.png',photos='true',folder=root['id']).status_code==409
    assert owner.get('/api/files/' + inside['id'] + '/content').status_code == 200


def test_upload_rechecks_directory_before_commit(monkeypatch, tmp_path):
    from server.storage import Objects
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    space = private_owner(user)
    root = folder(owner, space, 'Pictures')
    settings(owner, space, enabled=True, folder_id=root['id'])
    original = Objects.put
    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        # The settings API serializes on the same upload lock. Commit an independent
        # external configuration change here to exercise the later publication check.
        with connection() as db:
            assert db.execute('UPDATE photo_libraries SET enabled=false WHERE data_owner=%s',(space,)).rowcount==1
        return result
    monkeypatch.setattr(Objects, 'put', change)
    r = put(owner, space, 'Late.png', photos='true')
    assert r.status_code == 409, r.text
    with connection(user['id']) as db:
        assert db.execute('SELECT 1 FROM files WHERE data_owner=%s', (space,)).fetchone() is None


def test_publication_and_unavailable_folder_fail_closed(monkeypatch, tmp_path):
    import pytest
    from server import photo_jobs, photo_analysis
    from test_photos import configure
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account()
    space = private_owner(user)
    root_id = configure(owner, space)
    photo = put(owner, space, 'Pending.png', photos='true').json()
    from photo_fixtures import running_photo
    monkeypatch.setattr(photo_analysis,'ready',lambda:True)
    preview=running_photo(owner,photo);analysis=running_photo(owner,photo,'photo_analyze')
    processed=photo_jobs.process(preview,lambda:None,lambda _:None)
    settings(owner, space, enabled=False, folder_id=root_id).raise_for_status()
    for task,data,model in ((preview,processed,None),(analysis,None,{'faces':[],'categories':[]})):
        with pytest.raises(RuntimeError):photo_jobs.finish(task,data,analysis=model)
    # A lost/trashed configured folder must not expand the library to all Drive images.
    empty = folder(owner, space, 'Empty')
    settings(owner, space, enabled=True, folder_id=empty['id']).raise_for_status()
    r = owner.patch('/api/file-folders/' + empty['id'], json={'name': 'Empty', 'revision': empty['revision'], 'trashed': True})
    assert r.status_code == 200, r.text
    assert settings(owner, space).json()['available'] is False
    assert put(owner, space, 'Unavailable.png', photos='true').status_code == 409
