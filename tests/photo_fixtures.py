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


def seed_previews(db, task, processed):
    """Seed opaque transfer fixtures; actual publication is tested with durable native jobs."""
    import hashlib
    import io
    from psycopg.types.json import Jsonb
    from server.storage import Objects,target
    destination=target(category='photos');ids=[]
    for kind in ('thumbnail','preview'):
        identity=uuid4();payload=processed['images'][kind]
        Objects(destination).put(str(identity),io.BytesIO(payload))
        db.execute("INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES(%s,%s,%s,%s,'image/webp',%s,%s,%s,%s,'photo_preview',%s)",
                   (identity,task['data_owner'],task['actor_id'],kind+'.webp',len(payload),hashlib.sha256(payload).hexdigest(),identity,destination['id'],task['media_file']))
        ids.append(identity)
    metadata=processed['metadata']
    db.execute("INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,metadata,processor_version) VALUES(%s,%s,%s,%s,%s,%s,%s,1) ON CONFLICT(file_id) DO UPDATE SET thumbnail_id=excluded.thumbnail_id,preview_id=excluded.preview_id,width=excluded.width,height=excluded.height,metadata=excluded.metadata,processed_at=now()",
               (task['media_file'],task['data_owner'],*ids,metadata['width'],metadata['height'],Jsonb(metadata)))


def running_photo(client, source, kind='photo_process'):
    route=('/api/photos/discover/analyze/' + source['id'] if kind=='photo_analyze'
           else '/api/photos/'+source['id']+'/process')
    task=client.post(route,json={'request_id':str(uuid4())});assert task.status_code==200,task.text
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",(task.json()['id'],)).fetchone()


def installed_photo_tools(monkeypatch, root):
    """Present photo tools for request-only contracts; the native API checks their files, not their output."""
    import sys
    tool = Path(root) / 'photo-tool'
    tool.write_text('#!/bin/sh\nexit 1\n')
    tool.chmod(0o700)
    models = Path(root) / 'photo-models'
    models.mkdir(exist_ok=True)
    for name in ('shape_predictor_5_face_landmarks.dat', 'dlib_face_recognition_resnet_model_v1.dat',
                 'open_clip_model.safetensors'):
        (models / name).touch()
    for key, value in (('LUMEN_PHOTO_BIN', tool), ('LUMEN_PHOTO_OCR_BIN', tool),
                       ('LUMEN_PHOTO_AI_PYTHON', sys.executable), ('LUMEN_PHOTO_MODELS', models)):
        monkeypatch.setenv(key, str(value))
