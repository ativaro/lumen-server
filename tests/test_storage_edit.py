import io
import json
from uuid import uuid4

import pytest
import object_store as storage
from database import connection
from service_keys import cipher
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


def test_s3_edit_is_atomic_and_never_returns_secrets(isolated_database):
    import os
    from contextlib import closing

    endpoint = os.getenv('LUMEN_TEST_S3_URL', 'https://fixture.invalid')
    client, user = account()
    identity = str(uuid4())
    bucket = 'lumen-test-' + uuid4().hex
    config = dict(endpoint=endpoint,bucket=bucket,prefix='data',region='us-east-1',access_key='OLD_KEY_FIXTURE',secret_key='OLD_SECRET_FIXTURE')
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher) VALUES(%s,'Original','s3',%s)",(identity,cipher().encrypt(json.dumps(config).encode()).decode()))
    path='/api/storage/targets/'+identity
    response=client.get(path)
    assert response.status_code==200
    assert response.json() == {k: config[k] for k in ('endpoint','bucket','prefix','region')} | {'root': ''}
    assert 'FIXTURE' not in response.text
    before=storage.target(identity)
    payload=dict(name='New name',budget_bytes=2*1024**3,reserve_bytes=0,reserve_percent=0,encryption_enabled=True,credentials={'access_key':'NEW_KEY_FIXTURE','secret_key':'NEW_SECRET_FIXTURE'})
    for field in ('endpoint', 'bucket', 'prefix', 'region', 'id'):
        assert client.put(path, json={**payload, field: 'changed'}).status_code == 422
    # The native probe rejects the new keys (or the unreachable fixture endpoint): nothing changes.
    rejected = client.put(path,json=payload)
    assert rejected.status_code==503 and 'FIXTURE' not in rejected.text
    assert storage.target(identity)==before
    assert client.put(path,json={**payload,'credentials':{'access_key':'k'}}).status_code==422
    if not os.getenv('LUMEN_TEST_S3_URL'):
        pytest.skip('Disposable S3 endpoint required for a successful key rotation')
    import boto3
    key, secret = os.environ.get('LUMEN_TEST_S3_KEY', 'test-only'), os.environ.get('LUMEN_TEST_S3_SECRET', 'test-only')
    with closing(boto3.client('s3', endpoint_url=endpoint, region_name='us-east-1',
                              aws_access_key_id=key, aws_secret_access_key=secret)) as s3:
        s3.create_bucket(Bucket=bucket)
    payload['credentials'] = {'access_key': key, 'secret_key': secret}
    response = client.put(path,json=payload)
    assert response.status_code==200, response.text
    after=storage.target(identity)
    assert after['name']=='New name' and after['config']['secret_key']==secret and after['checked_at']
    assert after['config']['bucket']==config['bucket'] and after['config']['prefix']=='data'
    payload.pop('credentials')
    assert client.put(path,json=payload).status_code==200
    assert storage.target(identity)['config_cipher']==after['config_cipher']
    assert secret not in client.get(path).text and secret not in client.get('/api/storage').text
    rotated = client.put(path+'/credentials', json={'access_key': key, 'secret_key': secret})
    assert rotated.status_code == 200, rotated.text
    assert storage.target(identity)['config']['access_key'] == key
