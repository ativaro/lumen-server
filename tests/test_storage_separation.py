import io
from uuid import uuid4

import pytest
from fastapi import HTTPException

import object_store as storage
from database import connection
from test_auth import account
from test_photos import configure as photos_folder, png
from test_storage import configure, native_data


def test_external_policy_blocks_defaults_and_pinned_local_writes_but_keeps_reads(monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    old = storage.target()
    storage.Objects(old).put('legacy', io.BytesIO(b'old bytes'))
    monkeypatch.setenv('LUMEN_EXTERNAL_CONTENT_ONLY', 'true')
    with pytest.raises(HTTPException) as error:
        storage.target()
    assert error.value.status_code == 409
    with pytest.raises(HTTPException):
        storage.Objects(old).put('new', io.BytesIO(b'new bytes'))
    with storage.Objects(storage.target('local-data')).open('legacy') as stream:
        assert stream.read() == b'old bytes'
    assert not (tmp_path / 'files' / 'new').exists()
    with pytest.raises(HTTPException) as error:
        storage.target(category='photos')
    assert error.value.status_code == 409


def test_photos_and_drive_have_independent_destinations_and_no_fallback(monkeypatch, tmp_path, isolated_database):
    client, user = account()
    native_data(client, monkeypatch, tmp_path / 'runtime')
    folder = photos_folder(client, user['data_owner'])
    destination = configure(client, user, monkeypatch, tmp_path, 'filesystem')
    assert client.put('/api/storage/classes/photos', json={'target_id': destination}).status_code == 200
    photo = client.post('/api/files', data={'folder':folder}, files={'file':('photo.png',png(),'image/png')})
    assert photo.status_code == 200, photo.text
    assert photo.json()['storage_target'] == destination
    document = client.post('/api/files', data={}, files={'file':('doc.txt',b'drive','text/plain')})
    assert document.status_code == 200 and document.json()['storage_target'] == 'local-data'
    with connection() as db:
        db.execute("DELETE FROM storage_classes WHERE name='photos'")
    rejected = client.post('/api/files', data={'folder':folder, 'photos':'true'}, files={'file':('missing.png',png(),'image/png')})
    assert rejected.status_code == 409 and 'Photos' in rejected.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE name='missing.png'").fetchone()
    assert storage.target()['id'] == 'local-data'


def test_photos_and_vault_use_the_normal_storage_until_a_target_of_their_own_is_chosen(monkeypatch, tmp_path, isolated_database):
    from test_rust_vault import BLOB

    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    folder = photos_folder(client, user['data_owner'])
    photo = client.post('/api/files', data={'folder':folder}, files={'file':('photo.png',png(),'image/png')})
    assert photo.status_code == 200, photo.text
    assert photo.json()['storage_target'] == 'local-data'
    status = client.get('/api/vault/storage').json()
    assert status['ready'] and status['configured'] and status['one_storage'], status
    identity = str(uuid4())
    saved = client.post('/api/vault/personal/versions/' + identity, content=BLOB)
    assert saved.status_code == 200 and saved.json()['applied'], saved.text
    assert client.get('/api/vault/personal/versions/' + identity + '/content').content == BLOB
    with connection() as db:
        row = db.execute('SELECT storage_target,data FROM vault_versions WHERE id=%s', (identity,)).fetchone()
        assert row['storage_target'] == 'local-data' and row['data'] is None
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    for name in ('photos', 'vault'):
        assert client.put('/api/storage/classes/' + name, json={'target_id':'local-data'}).status_code == 200
    assert client.put('/api/storage/classes/backup', json={'target_id':'local-data'}).status_code == 400


def test_a_target_chosen_before_stays_when_the_defaults_arrive(isolated_database):
    from pathlib import Path

    migration = Path(__file__).parents[1] / 'server/migrations/478_photos_vault_storage.sql'
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind) VALUES('own','Own','filesystem')")
        db.execute("UPDATE storage_classes SET target_id='own' WHERE name='vault'")
        db.execute("DELETE FROM storage_classes WHERE name='photos'")
        db.execute(migration.read_text())
        rows = dict((r['name'], r['target_id']) for r in db.execute('SELECT name,target_id FROM storage_classes').fetchall())
    assert rows['vault'] == 'own' and rows['photos'] == rows['data'] == 'local-data'
