import base64
import struct
from uuid import uuid4
from test_auth import account


def config():
    b64=lambda n:base64.b64encode(bytes(n)).decode()
    return {'id':str(uuid4()),'recovery':{'iv':b64(12),'ciphertext':b64(48)},'passkey':{'version':1,'credential':b64(32),'salt':b64(32),'iv':b64(12),'ciphertext':b64(96)}}


def envelope():
    # Server treats authenticated payloads as opaque; cryptographic validity is tested in the browser module.
    return b'LMPHOT01'+struct.pack('>IIQ',32,32,10)+bytes(32+32+10+16)


def test_locked_photos_are_private_opaque_immutable_and_recoverable_from_trash(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account(); other,other_user=account()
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
    assert owner.get('/api/files',params={'workspace':str(user['workspace_id'])}).json()==[]
    assert owner.get('/api/photos',params={'workspace':str(user['workspace_id'])}).json()['items']==[]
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
    monkeypatch.setenv('LUMEN_WORKSPACE_QUOTA_BYTES','1')
    assert owner.put(route,content=envelope(),headers={"Content-Type":"application/octet-stream"}).status_code==413
    assert owner.get('/api/photos/locked/assets').json()['items']==[]


def test_locked_publication_journal_survives_failed_write_without_touching_drive(monkeypatch,tmp_path,isolated_database):
    from test_photos import upload
    from server.db import connection
    from server.storage import Objects,collect_deleted
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account();original=upload(owner,user['workspace_id'])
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
