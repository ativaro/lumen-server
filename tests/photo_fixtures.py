"""Concrete private owners and real project materials for Photos ACL fixtures."""
from uuid import UUID,uuid4
from pathlib import Path
from tempfile import TemporaryDirectory
import pytest
from server.data_ownership import DataOwner
from server.db import connection


@pytest.fixture
def system_data():
    with TemporaryDirectory(prefix='lumen-photo-system-',dir='/tmp') as root:
        yield Path(root)


def private_owner(user):
    return DataOwner(UUID(str(user['id'])))


def shared_library(owner,guest=None,*,role='reader'):
    user=owner.get('/api/me').json()['user']
    created=owner.post('/api/project-collections',json={'id':str(uuid4()),'title':'Photo project'})
    assert created.status_code==200,created.text
    project=created.json();target=DataOwner(UUID(user['id']),UUID(project['id']))
    if guest is not None:set_role(owner,target,guest,role)
    return target


def set_role(owner,target,guest,role):
    project=owner.get('/api/project-collections/'+str(target.project_id))
    assert project.status_code==200,project.text
    changed=owner.put('/api/project-collections/'+str(target.project_id)+'/members',
        json={'email':guest['email'],'role':role,'revision':project.json()['project']['revision']})
    assert changed.status_code==200,changed.text


def revoke(target,guest):
    assert target.project_id is not None
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(target.project_id,guest['id']))


def project_folder(client,target,name='Photos'):
    """Seed an existing project material; nested folders/uploads use its real resource ID."""
    identity=uuid4();user=client.get('/api/me').json()['user']
    assert target.project_id is not None and target.user_id==UUID(user['id'])
    with connection(user['id']) as db:
        db.execute('INSERT INTO file_folders(id,data_owner,name) VALUES(%s,%s,%s)',(identity,target,name))
    return next(row for row in client.get('/api/file-folders').json() if row['id']==str(identity))


def project_album(client,target,title):
    identity=uuid4();user=client.get('/api/me').json()['user']
    assert target.project_id is not None
    with connection(user['id']) as db:
        db.execute('INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,%s)',(identity,target,title))
    response=client.get('/api/photos/albums/'+str(identity));assert response.status_code==200,response.text
    return response.json()
