import io
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server import storage
from server.db import connection
from server.engine import cipher
from test_auth import account
from test_storage import configure


def test_edit_preserves_data_assignment_and_encryption(monkeypatch, tmp_path, isolated_database):
    client, user = account()
    identity = configure(client, user, monkeypatch, tmp_path, 'filesystem')
    storage.Objects(storage.target(identity)).put('existing', io.BytesIO(b'keep me'))
    assert client.put('/api/storage/classes/data', json={'target_id': identity}).status_code == 200
    original = storage.target(identity)
    payload = dict(name='Renamed NAS', budget_bytes=8*1024**3, reserve_bytes=0, reserve_percent=10, encryption_enabled=True)
    assert client.get('/api/storage/targets/'+identity).json()['root'] == 'nas'
    assert client.put('/api/storage/targets/'+identity, json=payload).status_code == 200
    after = storage.target(identity)
    assert after['name'] == 'Renamed NAS' and after['encryption_enabled']
    assert after['config_cipher'] == original['config_cipher']
    assert storage.target()['id'] == identity
    with storage.Objects(after).open('existing') as stream:
        assert stream.read() == b'keep me'
    stranger, _ = account()
    assert stranger.get('/api/storage/targets/'+identity).status_code == 403
    assert stranger.put('/api/storage/targets/'+identity,json=payload).status_code == 403
    assert client.put('/api/storage/targets/'+identity,json={**payload,'name':'   '}).status_code == 400
    assert client.put('/api/storage/targets/'+identity,json={**payload,'root':'elsewhere'}).status_code == 422
    assert client.put('/api/storage/targets/'+identity,json={**payload,'budget_bytes':0}).status_code == 422
    assert client.put('/api/storage/targets/local-backup',json=payload).status_code == 400


def test_s3_edit_is_atomic_and_never_returns_secrets(monkeypatch, isolated_database):
    client, user = account()
    identity = str(uuid4())
    config = dict(endpoint='https://fixture.invalid',bucket='fixture',prefix='data',region='test',access_key='OLD_KEY_FIXTURE',secret_key='OLD_SECRET_FIXTURE')
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher) VALUES(%s,'Original','s3',%s)",(identity,cipher().encrypt(json.dumps(config).encode()).decode()))
    path='/api/storage/targets/'+identity
    response=client.get(path)
    assert response.status_code==200
    assert set(response.json()) == {'endpoint','bucket','prefix','region','root'}
    assert 'FIXTURE' not in response.text
    before=storage.target(identity)
    payload=dict(name='New name',budget_bytes=2*1024**3,reserve_bytes=0,reserve_percent=0,encryption_enabled=True,credentials={'access_key':'NEW_KEY_FIXTURE','secret_key':'NEW_SECRET_FIXTURE'})
    def reject(row):
        assert row['config']['secret_key']=='NEW_SECRET_FIXTURE'
        raise HTTPException(503,'Synthetic unavailable')
    monkeypatch.setattr(storage,'probe',reject)
    assert client.put(path,json=payload).status_code==503
    assert storage.target(identity)==before
    monkeypatch.setattr(storage,'probe',lambda row: None)
    assert client.put(path,json=payload).status_code==200
    after=storage.target(identity)
    assert after['name']=='New name' and after['config']['secret_key']=='NEW_SECRET_FIXTURE'
    assert after['config']['bucket']==config['bucket']
    payload.pop('credentials')
    assert client.put(path,json=payload).status_code==200
    assert storage.target(identity)['config_cipher']==after['config_cipher']
    assert 'FIXTURE' not in client.get(path).text
