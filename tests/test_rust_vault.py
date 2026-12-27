"""Native Vault storage stays byte-compatible with objects and rows written by the Python store."""
import hashlib
import io
from pathlib import Path
from uuid import uuid4

import pytest

import object_store as storage
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server

BLOB = bytes.fromhex('03d9a29a67fb4bb501000400') + b'synthetic vault ciphertext ' * 5000

pytestmark = pytest.mark.usefixtures('vault_storage')


@pytest.fixture
def encrypted(vault_storage):
    with connection() as db:
        db.execute('UPDATE storage_targets SET encryption_enabled=true WHERE id=%s', (vault_storage,))
    return vault_storage


def raw_file(target, key):
    root = Path(storage.roots()['vault-fixture']['path'])
    return root / target / hashlib.sha256(key.encode()).hexdigest()


def version_row(user, identity, *, target=None, key=None, data=None, blob=BLOB):
    with connection() as db:
        db.execute('INSERT INTO vault_versions(id,user_id,current,sha256,size,storage_target,object_key,data) VALUES(%s,%s,true,%s,%s,%s,%s,%s)',
                   (identity, user['id'], hashlib.sha256(blob).hexdigest(), len(blob), target, key, data))


def test_python_written_lumobj01_object_decrypts_natively_and_tamper_fails_closed(encrypted, rust_server, tmp_path):
    owner, user = account()
    key = 'vault-' + uuid4().hex
    storage.Objects(storage.target(encrypted)).put(key, io.BytesIO(BLOB))
    with connection() as db:
        header = db.execute('SELECT header FROM storage_objects WHERE target_id=%s AND key=%s', (encrypted, key)).fetchone()['header']
    assert bytes(header)[:8] == b'LUMOBJ01'
    assert BLOB[12:40] not in raw_file(encrypted, key).read_bytes()
    identity = str(uuid4())
    version_row(user, identity, target=encrypted, key=key)
    response = owner.get('/api/vault/personal/versions/' + identity + '/content')
    assert response.status_code == 200 and response.content == BLOB
    assert response.headers['content-disposition'] == 'attachment; filename="vault.kdbx"'
    assert response.headers['cache-control'] == 'no-store'
    stranger, _ = account()
    assert stranger.get('/api/vault/personal/versions/' + identity + '/content').status_code == 404
    path = raw_file(encrypted, key)
    data = bytearray(path.read_bytes())
    data[60] ^= 1
    path.write_bytes(bytes(data))
    damaged = owner.get('/api/vault/personal/versions/' + identity + '/content')
    assert damaged.status_code == 503 and BLOB[12:40] not in damaged.content
    log = (tmp_path / 'rust.log').read_text()
    assert owner.cookies['lumen_session'] not in log and 'synthetic vault ciphertext' not in log


def test_native_upload_is_readable_by_python_store_with_the_same_header_and_digest(encrypted):
    owner, user = account()
    identity = str(uuid4())
    response = owner.post('/api/vault/personal/versions/' + identity, content=BLOB)
    assert response.status_code == 200 and response.json()['applied'], response.text
    with connection() as db:
        row = db.execute('SELECT storage_target,object_key,sha256,size,data FROM vault_versions WHERE id=%s', (identity,)).fetchone()
        item = db.execute('SELECT header,sha256 FROM storage_objects WHERE target_id=%s AND key=%s', (row['storage_target'], row['object_key'])).fetchone()
        assert not db.execute('SELECT 1 FROM storage_gc WHERE key=%s', (row['object_key'],)).fetchone()
    assert row['data'] is None and row['object_key'].startswith('vault-') and row['size'] == len(BLOB)
    assert row['sha256'] == item['sha256'] == hashlib.sha256(BLOB).hexdigest()
    assert bytes(item['header'])[:8] == b'LUMOBJ01'
    with storage.Objects(storage.target(row['storage_target'])).open(row['object_key']) as stream:
        assert stream.read() == BLOB
    assert BLOB[12:40] not in raw_file(row['storage_target'], row['object_key']).read_bytes()


def test_legacy_inline_row_streams_and_admin_migration_keeps_bytes(encrypted):
    owner, user = account()
    admin, admin_user = account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (admin_user['id'],))
    identity = str(uuid4())
    version_row(user, identity, data=BLOB)
    route = '/api/vault/personal/versions/' + identity + '/content'
    assert owner.get(route).content == BLOB
    assert owner.get('/api/vault/storage').json()['legacy'] == 1
    assert owner.post('/api/vault/storage/migrate/personal/' + identity).status_code == 403
    listed = admin.get('/api/vault/storage/migration').json()
    assert {(item['kind'], item['id'], item['size']) for item in listed} >= {('personal', identity, len(BLOB))}
    assert admin.post('/api/vault/storage/migrate/other/' + identity).status_code == 404
    assert admin.post('/api/vault/storage/migrate/personal/' + identity).json() == {'ok': True}
    assert admin.post('/api/vault/storage/migrate/personal/' + identity).json() == {'ok': True, 'already': True}
    with connection() as db:
        row = db.execute('SELECT storage_target,object_key,data FROM vault_versions WHERE id=%s', (identity,)).fetchone()
    assert row['data'] is None and row['object_key'] == 'vault-migrate-' + identity
    with storage.Objects(storage.target(row['storage_target'])).open(row['object_key']) as stream:
        assert stream.read() == BLOB
    assert owner.get(route).content == BLOB
    assert owner.get('/api/vault/storage').json()['legacy'] == 0


def test_corrupt_legacy_source_is_not_migrated(encrypted):
    admin, admin_user = account()
    _, user = account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (admin_user['id'],))
    identity = str(uuid4())
    version_row(user, identity, data=BLOB[:-1] + b'!')
    response = admin.post('/api/vault/storage/migrate/personal/' + identity)
    assert response.status_code == 409 and response.json()['detail'] == 'Quellfassung beschädigt. Keine Daten entfernt.'
    with connection() as db:
        assert db.execute('SELECT data IS NOT NULL AS kept FROM vault_versions WHERE id=%s', (identity,)).fetchone()['kept']


def test_status_reports_destination_without_paths_or_secrets(vault_storage):
    owner, _ = account()
    status = owner.get('/api/vault/storage').json()
    assert status == {'ready': True, 'configured': True, 'state': 'ok', 'name': 'Fixture', 'legacy': 0, 'admin': False, 'one_storage': False}
    with connection() as db:
        db.execute("UPDATE storage_targets SET checked_at=NULL WHERE id=%s", (vault_storage,))
    status = owner.get('/api/vault/storage').json()
    assert status['configured'] is False and status['state'] == 'setup' and 'vault-storage' not in str(status)
    assert owner.post('/api/vault/personal/versions/' + str(uuid4()), content=BLOB).status_code == 409
