import base64
from photo_fixtures import private_owner
import struct
from uuid import uuid4
from test_auth import account


def configure(client, owner):
    from server.db import connection
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
        current=db.execute('SELECT * FROM photo_libraries WHERE data_owner=%s', (owner,)).fetchone()
    if current and current['enabled']:
        return str(current['folder_id'])
    folder=client.post('/api/file-folders',json={'name':'Photos'}).json()
    response=client.put('/api/photos/settings',json={'library_id':str(current['id']) if current else None,
        'enabled':True,'folder_id':folder['id'],'revision':current['revision'] if current else 0})
    response.raise_for_status()
    return response.json()['folder_id']


def upload(client, owner, name='Lake.png', **fields):
    from test_photos import png
    response=client.post('/api/files',data={'folder':configure(client,owner),**fields},
                         files={'file':(name,png(),'image/png')})
    response.raise_for_status()
    return response.json()


def config():
    b64=lambda n:base64.b64encode(bytes(n)).decode()
    return {'id':str(uuid4()),'recovery':{'iv':b64(12),'ciphertext':b64(48)},'passkey':{'version':1,'credential':b64(32),'salt':b64(32),'iv':b64(12),'ciphertext':b64(96)}}


def envelope():
    # Server treats authenticated payloads as opaque; cryptographic validity is tested in the browser module.
    return b'LMPHOT01'+struct.pack('>IIQ',32,32,10)+bytes(32+32+10+16)


def test_locked_photos_are_private_opaque_immutable_and_recoverable_from_trash(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account(); other,other_user=account()
    from server.db import connection
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    assert owner.get('/api/photos/locked').json() is None
    setup=config(); response=owner.post('/api/photos/locked',json=setup)
    assert response.status_code==200,response.text
    current=response.json()
    assert owner.post('/api/photos/locked',json=config()).status_code==409
    assert other.get('/api/photos/locked').json() is None
    identity=str(uuid4()); route='/api/photos/locked/assets/'+identity
    def put(data): return owner.put(route,content=data,headers={"Content-Type":"application/octet-stream"})
    assert put(b'plain image bytes').status_code==422
    assert put(envelope()[:-1]).status_code==422
    assert put(envelope()).status_code==200
    assert put(envelope()).status_code==200
    assert put(envelope()[:-1]+b'x').status_code==409
    assert owner.get(route+'/header').content==envelope()[:88]
    assert owner.get(route+'/content').content==envelope()
    assert other.get(route+'/content').status_code==404
    assert other.get(route+'/header').status_code==404
    assert owner.get('/api/files').json()==[]
    assert owner.get('/api/photos').json()['items']==[]
    asset=owner.get('/api/photos/locked/assets').json()['items'][0]
    assert set(asset)=={'id','created','trashed','revision'}
    assert owner.patch(route,json={'trashed':True,'revision':asset['revision']}).status_code==200
    assert owner.get('/api/photos/locked/assets').json()['items']==[]
    trashed=owner.get('/api/photos/locked/assets',params={'trash':True}).json()['items'][0]
    assert owner.patch(route,json={'trashed':False,'revision':asset['revision']}).status_code==409
    assert owner.patch(route,json={'trashed':False,'revision':trashed['revision']}).status_code==200
    assert owner.get(route+'/content').content==envelope()
    assert other.patch(route,json={'trashed':True,'revision':3}).status_code==404
    changed=owner.patch('/api/photos/locked',json={'revision':current['revision'],'passkey':config()['passkey']})
    assert changed.status_code==200,changed.text
    assert changed.json()['recovery']==setup['recovery']
    assert owner.patch('/api/photos/locked',json={'revision':current['revision'],'passkey':config()['passkey']}).status_code==409
    # No plaintext names, dimensions, locations or previews enter the database.
    from server.db import connection
    with connection(user['id']) as db:
        row=db.execute('SELECT name,purpose,mime,size FROM files WHERE id=%s',(identity,)).fetchone()
        assert row['name']==identity+'.lumen-photo' and row['purpose']=='photo_locked'
        assert row['mime']=='application/octet-stream' and row['size']==len(envelope())


def test_locked_photo_header_limits_keys_and_quota(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account(); invalid=config();invalid['recovery']['ciphertext']='plaintext key'
    assert owner.post('/api/photos/locked',json=invalid).status_code==422
    assert owner.post('/api/photos/locked',json=config()).status_code==200
    route='/api/photos/locked/assets/'+str(uuid4())
    assert owner.put(route,content=b'LMPHOT01'+struct.pack('>IIQ',1,1,1)+bytes(19),headers={"Content-Type":"application/octet-stream"}).status_code==422
    configure(owner,private_owner(user))
    monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES','1')
    assert owner.put(route,content=envelope(),headers={"Content-Type":"application/octet-stream"}).status_code==413
    assert owner.get('/api/photos/locked/assets').json()['items']==[]


def test_locked_publication_journal_survives_failed_write_without_touching_drive(monkeypatch,tmp_path,isolated_database):
    from server.db import connection
    from server.storage import Objects
    from native_worker import collect_deleted
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();original=upload(owner,private_owner(user))
    owner.post('/api/photos/locked',json=config()).raise_for_status()
    collision=owner.put('/api/photos/locked/assets/'+original['id'],content=envelope(),headers={"Content-Type":"application/octet-stream"})
    assert collision.status_code==409
    with connection() as db:
        assert not db.execute('SELECT 1 FROM storage_objects WHERE key=%s',('photo-locked-'+original['id'],)).fetchone()
    real_put=Objects.put
    def interrupted(self,key,body):
        real_put(self,key,body)
        raise RuntimeError('interrupted after durable object write')
    monkeypatch.setattr(Objects,'put',interrupted)
    identity=str(uuid4())
    assert owner.put('/api/photos/locked/assets/'+identity,content=envelope(),headers={"Content-Type":"application/octet-stream"}).status_code==500
    with connection() as db:
        assert not db.execute('SELECT 1 FROM files WHERE id=%s',(identity,)).fetchone()
        assert db.execute('SELECT 1 FROM storage_gc WHERE key=%s',('photo-locked-'+identity,)).fetchone()
    collect_deleted()
    with connection() as db:
        assert not db.execute('SELECT 1 FROM storage_objects WHERE key=%s',('photo-locked-'+identity,)).fetchone()
    monkeypatch.setattr(Objects,'put',real_put)
    assert owner.put('/api/photos/locked/assets/'+identity,content=envelope(),headers={"Content-Type":"application/octet-stream"}).status_code==200
    collect_deleted()
    assert owner.get('/api/photos/locked/assets/'+identity+'/content').content==envelope()
    assert owner.get('/api/files/'+original['id']+'/content').status_code==200


def test_move_in_removes_plaintext_routes_and_move_out_checks_destination(monkeypatch, tmp_path):
    from server.db import connection
    from native_worker import collect_deleted
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user = account(); other, _ = account()
    source=upload(owner,private_owner(user))
    owner.post('/api/photos/locked', json=config()).raise_for_status()
    identity = str(uuid4()); route = '/api/photos/locked/assets/' + identity
    owner.put(route, content=envelope(), headers={'Content-Type':'application/octet-stream'}).raise_for_status()
    body = {'source_id':source['id'], 'revision':source['revision'], 'sha256':source['sha256']}
    assert other.post(route+'/move-in', json=body).status_code == 404
    assert owner.post(route+'/move-in', json={**body,'revision':999}).status_code == 409
    assert owner.get('/api/files/'+source['id']+'/content').status_code == 200
    result = owner.post(route+'/move-in', json=body)
    assert result.status_code == 200, result.text
    assert owner.get('/api/files/'+source['id']).status_code == 404
    assert owner.get('/api/files/'+source['id']+'/content').status_code == 404
    assert owner.get('/api/photos/'+source['id']).status_code == 404
    assert owner.get('/api/photos', params={'trash':True}).json()['items'] == []
    with connection() as db:
        assert db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (source['id'],)).fetchone()
    collect_deleted()
    assert owner.get(route+'/content').content == envelope()
    restored=upload(owner,private_owner(user))
    out = {'file_id':restored['id'],'revision':1,'sha256':restored['sha256']}
    assert owner.post(route+'/move-out', json={**out,'sha256':'0'*64}).status_code == 409
    assert owner.get('/api/photos/locked/assets').json()['items']
    result = owner.post(route+'/move-out', json=out)
    assert result.status_code == 200, result.text
    assert owner.get('/api/photos/locked/assets').json()['items'] == []
    assert owner.get('/api/files/'+restored['id']+'/content').status_code == 200
    assert owner.get(route+'/content').content == envelope()


def test_move_in_revokes_previews_and_rejects_versions_readers_and_active_jobs(monkeypatch, tmp_path):
    from test_photos import start
    from server.db import connection
    from photo_fixtures import seed_previews
    from native_worker import collect_deleted
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    # This case publishes synthetic worker output below; it invokes no image converter.
    monkeypatch.setattr('server.photos.ready',lambda:True)
    owner, user = account(); reader, reader_user = account()
    source=upload(owner,private_owner(user))
    versioned=upload(owner,private_owner(user),'Version.png')
    latest=upload(owner,private_owner(user),'Version.png',replaces=versioned['id'])
    owner.post('/api/photos/locked', json=config()).raise_for_status()
    reader.post('/api/photos/locked', json=config()).raise_for_status()
    def envelope_for(client):
        route='/api/photos/locked/assets/'+str(uuid4())
        client.put(route, content=envelope(), headers={'Content-Type':'application/octet-stream'}).raise_for_status()
        return route
    route = envelope_for(owner); reader_route=envelope_for(reader)
    def body(file): return {'source_id':file['id'],'revision':file['revision'],'sha256':file['sha256']}
    owner.post('/api/drive/shares/file/'+source['id'],json={'email':reader_user['email'],
        'revision':source['revision'],'role':'reader'}).raise_for_status()
    assert reader.post(reader_route+'/move-in',json=body(source)).status_code==403
    assert owner.post(route+'/move-in',json=body(latest)).status_code==409
    started=start(owner,source)
    assert started.status_code==200,started.text
    task=started.json()
    assert owner.post(route+'/move-in',json=body(source)).status_code==409
    with connection() as db:
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        seed_previews(db, task, {'metadata':{'width':2,'height':2},'images':{'thumbnail':b'thumb','preview':b'preview'}})
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s",(task['id'],))
        preview=db.execute('SELECT * FROM photos WHERE file_id=%s',(source['id'],)).fetchone()
    assert owner.get('/api/files/'+str(preview['preview_id'])+'/content').status_code==200
    assert owner.post(route+'/move-in',json=body(source)).status_code==200
    assert owner.post(route+'/move-in',json=body(source)).status_code==200  # Lost-response retry.
    for identity in (source['id'],preview['thumbnail_id'],preview['preview_id']):
        assert owner.get('/api/files/'+str(identity)+'/content').status_code==404
        assert reader.get('/api/files/'+str(identity)+'/content').status_code==404
    from server import photo_jobs
    import io
    from PIL import Image
    out=io.BytesIO();Image.new('RGB',(2,2),'blue').save(out,format='WEBP');payload=out.getvalue()
    with connection() as db:
        assert not db.execute('SELECT 1 FROM photos WHERE file_id=%s',(source['id'],)).fetchone()
        task=db.execute('SELECT * FROM tasks WHERE id=%s',(task['id'],)).fetchone()
    import pytest
    with pytest.raises(RuntimeError):
        photo_jobs.finish(task,{'metadata':{'width':2,'height':2},'images':{'thumbnail':payload,'preview':payload}})
    with connection() as db:
        assert not db.execute('SELECT 1 FROM photos WHERE file_id=%s',(source['id'],)).fetchone()
    collect_deleted()
    assert owner.get(route+'/content').content==envelope()


def deposit_config():
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    return {'public_key':base64.b64encode(key.public_key().public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo)).decode(),
            'private_key':{'iv':base64.b64encode(bytes(12)).decode(),'ciphertext':base64.b64encode(bytes(1800)).decode()}}


def test_public_deposit_is_private_write_once_and_revision_checked(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();other,_=account()
    owner.post('/api/photos/locked',json=config()).raise_for_status()
    initial=owner.get('/api/photos/locked').json()
    deposit=deposit_config(); body={'revision':initial['revision'],'deposit':deposit}
    assert other.put('/api/photos/locked/deposit',json=body).status_code==409
    invalid={**deposit,'public_key':base64.b64encode(bytes(422)).decode()}
    assert owner.put('/api/photos/locked/deposit',json={**body,'deposit':invalid}).status_code==422
    result=owner.put('/api/photos/locked/deposit',json=body)
    assert result.status_code==200,result.text
    assert result.json()['deposit']==deposit
    assert result.json()['recovery']==initial['recovery']
    assert owner.put('/api/photos/locked/deposit',json={**body,'revision':result.json()['revision']}).status_code==409
    assert other.get('/api/photos/locked').json() is None
    replacement=owner.patch('/api/photos/locked',json={'revision':result.json()['revision'],'passkey':config()['passkey']})
    assert replacement.status_code==200 and replacement.json()['deposit']==deposit


def test_public_deposit_envelope_over_64mib_and_quota(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account()
    from server.db import connection
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    setup=config();setup['deposit']=deposit_config()
    owner.post('/api/photos/locked',json=setup).raise_for_status()
    size=65*1024**2+7
    body=b'LMPHOT02'+struct.pack('>IIQ',416,32,size)+bytes(416+32+size+((size+1024**2-1)//1024**2)*16)
    route='/api/photos/locked/assets/'+str(uuid4())
    response=owner.put(route,content=body,headers={'Content-Type':'application/octet-stream'})
    assert response.status_code==200,response.text
    assert owner.get(route+'/header').content==body[:24+416+32]
    import hashlib
    assert hashlib.sha256(owner.get(route+'/content').content).digest()==hashlib.sha256(body).digest()
    # A falsely announced size or a quota failure never publishes an asset.
    assert owner.put('/api/photos/locked/assets/'+str(uuid4()),content=body[:-1],headers={'Content-Type':'application/octet-stream'}).status_code==422
    from server import photo_locked
    def quota(*_):
        from fastapi import HTTPException
        raise HTTPException(413,'Quota')
    monkeypatch.setattr(photo_locked,'check_quota',quota)
    assert owner.put('/api/photos/locked/assets/'+str(uuid4()),content=body[:24],headers={'Content-Type':'application/octet-stream'}).status_code==413
    assert len(owner.get('/api/photos/locked/assets').json()['items'])==1
