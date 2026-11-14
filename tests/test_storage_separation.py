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
    assert error.value.status_code == 409 and 'Photos' in error.value.detail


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
