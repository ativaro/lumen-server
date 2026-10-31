import io
import os
import pytest
from cryptography.exceptions import InvalidTag
from server.storage_crypto import ObjectStream, header, CHUNK


@pytest.mark.parametrize('encrypted',[False,True])
def test_bounded_s3_read_uses_one_get_and_checks_length_and_encryption(monkeypatch,tmp_path,isolated_database,encrypted):
    from fastapi import HTTPException
    from server import storage
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    row=storage.target('local-data');plain=b'bounded image bytes'
    local=storage.Objects(row);local.put('small',io.BytesIO(plain),encrypt=encrypted)
    raw=(tmp_path/'files/small').read_bytes()
    bodies=[];calls=[];closed=[]
    payload=raw;length=len(raw)
    class Client:
        def get_object(self,**kwargs):
            calls.append(kwargs);body=io.BytesIO(payload);bodies.append(body)
            return {'ContentLength':length,'Body':body}
        def head_object(self,**kwargs):pytest.fail('Small objects need no separate HEAD')
        def close(self):closed.append(True)
    store=storage.Objects(dict(row,kind='s3',config={'bucket':'test'}))
    monkeypatch.setattr(store,'s3',lambda:Client())
    with store.open('small',max_bytes=len(plain)) as stream:assert stream.read()==plain
    assert len(calls)==len(closed)==1 and bodies[-1].closed
    with pytest.raises(HTTPException) as error:store.open('small',max_bytes=len(plain)-1)
    assert error.value.status_code==413 and bodies[-1].closed
    payload=raw[:-1]
    with pytest.raises(HTTPException) as error:store.open('small',max_bytes=len(plain))
    assert error.value.status_code==409 and bodies[-1].closed
    if encrypted:
        payload=raw[:-1]+bytes([raw[-1]^1])
        with pytest.raises(HTTPException) as error:store.open('small',max_bytes=len(plain))
        assert error.value.status_code==503
    assert len(calls)==len(closed) and all(body.closed for body in bodies)


def test_prefetched_headers_keep_encryption_and_are_consumed_once(monkeypatch, tmp_path, isolated_database):
    from contextlib import contextmanager
    from fastapi import HTTPException
    from server import storage
    from server.db import connection
    from test_file_binding_roundtrips import CountQueries

    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    store = storage.Objects(storage.target('local-data'))
    for key in ('one', 'two'):
        store.put(key, io.BytesIO(key.encode()), encrypt=True)
    counts = []
    @contextmanager
    def counted():
        with connection() as db:
            wrapped = CountQueries(db)
            yield wrapped
            counts.append(wrapped.calls)
    monkeypatch.setattr(storage, 'connection', counted)
    store.prefetch_headers(['one', 'two'])
    for key in ('one', 'two'):
        with store.open(key) as stream:
            assert stream.read() == key.encode()
    assert counts == [1], 'The catalogue is read once for the whole batch'
    with store.open('one') as stream:
        assert stream.read() == b'one'
    assert counts == [1, 1], 'A later open reads fresh catalogue state'
    store.prefetch_headers(['two'])
    path = tmp_path / 'files/two'
    data = bytearray(path.read_bytes()); data[-1] ^= 1; path.write_bytes(data)
    with pytest.raises(HTTPException) as error:
        store.open('two')
    assert error.value.status_code == 503
    with pytest.raises(ValueError):
        store.prefetch_headers([str(n) for n in range(33)])


def test_object_encryption_roundtrip_seek_binding_and_tamper(monkeypatch):
    monkeypatch.setenv("LUMEN_SECRET_KEY", "synthetic encryption key " * 3)
    for plain in (b"", b"synthetic secret", os.urandom(CHUNK * 2 + 17)):
        raw = header(len(plain))
        encrypted = ObjectStream(io.BytesIO(plain), raw, b"target/file", encrypt=True).read()
        assert b"synthetic secret" not in encrypted
        with ObjectStream(io.BytesIO(encrypted), raw, b"target/file") as stream:
            assert stream.read() == plain
            stream.seek(max(0, CHUNK - 2))
            assert stream.read(12) == plain[max(0, CHUNK - 2) : max(0, CHUNK - 2) + 12]
            stream.seek(-min(3, len(plain)), 2)
            assert stream.read() == plain[len(plain) - min(3, len(plain)) :]
        for changed in (encrypted[:-1], encrypted + b"x", bytes([encrypted[0] ^ 1]) + encrypted[1:]):
            with pytest.raises((ValueError, InvalidTag)):
                ObjectStream(io.BytesIO(changed), raw, b"target/file").read()
        with pytest.raises(InvalidTag):
            ObjectStream(io.BytesIO(encrypted), raw, b"another/file")
        changed = bytearray(encrypted)
        changed[-1] ^= 1
        with pytest.raises(InvalidTag):
            ObjectStream(io.BytesIO(changed), raw, b"target/file").read()


def test_storage_policy_reserve_encryption_and_serialization(monkeypatch, tmp_path, isolated_database):
    from fastapi import HTTPException
    from server import storage
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    with connection() as db:
        db.execute("UPDATE storage_targets SET encryption_enabled=true WHERE id='local-data'")
    row = storage.target("local-data")
    store = storage.Objects(row)
    with pytest.raises(HTTPException) as e:
        storage.dedicated(row)
    assert e.value.status_code == 409
    store.put("synthetic-object", io.BytesIO(b"secret content"))
    with store.open("synthetic-object") as f:
        assert f.read() == b"secret content"
    assert b"secret content" not in (tmp_path / "local/files/synthetic-object").read_bytes()
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=9223372036854775807 WHERE id='local-data'")
    with pytest.raises(HTTPException) as e:
        store.put("blocked", io.BytesIO(b"new"))
    assert e.value.status_code == 507
    with store.open("synthetic-object") as f:
        assert f.read() == b"secret content"
    assert not (tmp_path / "local/files/blocked").exists()
    # Existing identical writes remain idempotent even when the volume is full.
    store.put("synthetic-object", io.BytesIO(b"secret content"))
    with connection() as db:
        resource = "filesystem:" + str((tmp_path / "local/files").stat().st_dev)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (resource,))
        with pytest.raises(HTTPException) as e:
            store.put("busy", io.BytesIO(b"new"))
        assert e.value.status_code == 503
    with connection() as db:
        db.execute(
            "UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0,budget_bytes=1048576 WHERE id='local-data'"
        )
    with pytest.raises(HTTPException) as e:
        store.put("too-big", io.BytesIO(b"x" * 1048576))
    assert e.value.status_code == 507


def test_writer_session_lock_releases_after_success_and_object_failure(monkeypatch, tmp_path, isolated_database):
    from fastapi import HTTPException
    from server import storage
    from server.db import connection
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    store = storage.Objects(storage.target('local-data'))
    store.put('first', io.BytesIO(b'one'))
    resource = 'filesystem:' + str((tmp_path/'files').stat().st_dev)
    def released():
        with connection(pooled=False) as db:
            assert db.execute('SELECT pg_try_advisory_lock(hashtextextended(%s,0)) ok', (resource,)).fetchone()['ok']
    released()
    original = storage.RawObjects.put
    def fail(*args, **kwargs):
        raise HTTPException(502, 'Synthetic object transport failed')
    monkeypatch.setattr(storage.RawObjects, 'put', fail)
    with pytest.raises(HTTPException) as error:
        store.put('second', io.BytesIO(b'two'))
    assert error.value.status_code == 502
    released()
    monkeypatch.setattr(storage.RawObjects, 'put', original)
    store.put('second', io.BytesIO(b'two'))
    released()
    with store.open('second') as value:
        assert value.read() == b'two'


def test_vault_requires_storage_and_verified_legacy_migration(monkeypatch, tmp_path, isolated_database):
    import hashlib
    import json
    from uuid import uuid4
    from server.db import connection
    from server import storage, vault_storage
    from test_auth import account

    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    assert not client.get("/api/vault/storage").json()["ready"]
    data = bytes.fromhex("03d9a29a67fb4bb501000400") + b"synthetic-legacy"
    identity = str(uuid4())
    digest = hashlib.sha256(data).hexdigest()
    route = "/api/vault/personal/versions/"
    assert client.post(route + str(uuid4()), content=data).status_code == 409
    assert client.post("/api/vault/shared", json={"title": "blocked"}).status_code == 409
    with connection() as db:
        db.execute(
            "INSERT INTO vault_versions(id,user_id,current,sha256,data,size) VALUES(%s,%s,true,%s,%s,%s)",
            (identity, user["id"], digest, data, len(data)),
        )
    assert client.get(route + identity + "/content").content == data
    root = tmp_path / "external"
    root.mkdir()
    (root / ".lumen-storage").write_text("test-volume")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    monkeypatch.setenv(
        "LUMEN_STORAGE_ROOTS", json.dumps({"test": {"path": str(root), "marker": "test-volume"}})
    )
    r = client.post(
        "/api/storage/targets", json={"name": "External fixture", "kind": "filesystem", "root": "test"}
    )
    assert r.status_code == 200
    target_id = r.json()["id"]
    # A different folder on the same physical filesystem must be rejected.
    assert client.put("/api/storage/classes/vault", json={"target_id": target_id}).status_code == 409
    monkeypatch.setattr(storage, "dedicated", lambda row: row)
    monkeypatch.setattr(vault_storage, "dedicated", lambda row: row)
    assert client.put("/api/storage/classes/vault", json={"target_id": target_id}).status_code == 200
    original = storage.Objects.open
    monkeypatch.setattr(storage.Objects, "open", lambda self, key: io.BytesIO(b"corrupt"))
    migration = "/api/vault/storage/migrate/personal/" + identity
    assert client.post(migration, json={}).status_code == 503
    with connection() as db:
        assert (
            bytes(db.execute("SELECT data FROM vault_versions WHERE id=%s", (identity,)).fetchone()["data"])
            == data
        )
    monkeypatch.setattr(storage.Objects, "open", original)
    assert client.post(migration, json={}).status_code == 200
    assert client.post(migration, json={}).json()["already"]
    assert client.get(route + identity + "/content").content == data
    with connection() as db:
        row = db.execute("SELECT data,storage_target FROM vault_versions WHERE id=%s", (identity,)).fetchone()
        assert row["data"] is None and row["storage_target"] == target_id
    (root / ".lumen-storage").unlink()
    assert client.get(route + identity + "/content").status_code == 503
    assert client.post(route + str(uuid4()), content=data).status_code == 503


def test_existing_file_encryption_is_verified_before_replacing(monkeypatch, tmp_path, isolated_database):
    from uuid import uuid4
    import hashlib
    from server.db import connection
    from server import storage
    from test_auth import account

    client, user = account()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    identity = str(uuid4())
    plain = b"synthetic existing plaintext"
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
        db.execute(
            "INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,version) VALUES(%s,%s,%s,'legacy.txt','text/plain',%s,%s,%s,1)",
            (
                identity,
                user["data_owner"],
                user["id"],
                len(plain),
                hashlib.sha256(plain).hexdigest(),
                identity,
            ),
        )
        db.execute(
            "INSERT INTO storage_objects(target_id,key,size,sha256) VALUES('local-data',%s,%s,%s)",
            (identity, len(plain), hashlib.sha256(plain).hexdigest()),
        )
    raw = storage.RawObjects(storage.target("local-data"))
    raw.put(identity, io.BytesIO(plain))
    assert client.post("/api/storage/encrypt/" + identity, json={}).status_code == 200
    assert client.get("/api/files/" + identity + "/content").content == plain
    assert (tmp_path / "files" / identity).read_bytes() == plain
    storage.collect_deleted()
    assert not (tmp_path / "files" / identity).exists()
    assert client.get("/api/files/" + identity + "/content").content == plain
    assert client.post("/api/storage/encrypt/" + identity, json={}).json()["already"]
    for path in (tmp_path / "files").iterdir():
        assert plain not in path.read_bytes()


def test_upload_slot_rejects_concurrency_and_low_temp(monkeypatch, isolated_database):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from server import storage
    from server.db import connection

    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249062)")
        with pytest.raises(HTTPException) as e, storage.upload_slot():
            pass
        assert e.value.status_code == 503
    monkeypatch.setattr(storage.os, "statvfs", lambda _: SimpleNamespace(f_bavail=1, f_frsize=4096))
    with pytest.raises(HTTPException) as e, storage.upload_slot():
        pass
    assert e.value.status_code == 507


def test_new_backup_requires_storage_and_empty_legacy_can_repin(monkeypatch, tmp_path, isolated_database):
    import base64
    import httpx
    from fastapi.testclient import TestClient
    from server.app import app
    from server.db import connection
    from test_auth import account
    from test_storage import configure

    client, user = account()
    device = client.post("/api/devices", json={"name": "Synthetic existing device"}).json()
    auth = "Basic " + base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    backup = TestClient(app, headers={"Authorization": auth})
    root = "/backup/" + device["id"] + "/"
    assert backup.post(root + "config", content=b"no local write").status_code == 409
    identity = configure(client, user, monkeypatch, tmp_path, "filesystem")
    assert client.put("/api/storage/classes/backup", json={"target_id": identity}).status_code == 200
    status = 200

    async def existing(*args, **kwargs):
        return httpx.Response(status)

    monkeypatch.setattr(httpx.AsyncClient, "get", existing)
    assert backup.post(root + "?create=true").status_code == 409
    with connection() as db:
        assert (
            db.execute("SELECT backup_target FROM devices WHERE id=%s", (device["id"],)).fetchone()[
                "backup_target"
            ]
            == "local-backup"
        )
    status = 404
    assert backup.post(root + "?create=true").status_code == 200
    with connection() as db:
        assert (
            db.execute("SELECT backup_target FROM devices WHERE id=%s", (device["id"],)).fetchone()[
                "backup_target"
            ]
            == identity
        )
    assert backup.post(root + "config", content=b"synthetic encrypted restic config").status_code == 200
    assert backup.get(root + "config").content == b"synthetic encrypted restic config"


def test_encryption_opt_in_preserves_old_objects_and_retry_encoding(monkeypatch, tmp_path, isolated_database):
    from test_auth import account
    from server import storage
    from server.db import connection

    client, user = account()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    route = "/api/storage/targets/local-data/encryption"
    assert client.put(route, json={"enabled": True}).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    store = storage.Objects(storage.target("local-data"))
    assert not store.row["encryption_enabled"]
    store.put("plain", io.BytesIO(b"plain bytes"))
    assert (tmp_path / "files/plain").read_bytes() == b"plain bytes"
    assert client.put(route, json={"enabled": "false"}).status_code == 422
    assert client.put(route, json={"enabled": True}).status_code == 200
    assert client.get("/api/storage").json()["targets"][0]["encryption_enabled"] is not None
    store.put("cipher", io.BytesIO(b"secret bytes"))
    assert (tmp_path / "files/cipher").read_bytes().startswith(b"LUMOBJ01")
    # A missing physical object is an interrupted write: retry its reserved format.
    (tmp_path / "files/plain").unlink()
    store.put("plain", io.BytesIO(b"plain bytes"))
    assert (tmp_path / "files/plain").read_bytes() == b"plain bytes"
    assert client.put(route, json={"enabled": False}).status_code == 200
    (tmp_path / "files/cipher").unlink()
    store.put("cipher", io.BytesIO(b"secret bytes"))
    assert (tmp_path / "files/cipher").read_bytes().startswith(b"LUMOBJ01")
    store.put("plain-again", io.BytesIO(b"new plain bytes"))
    assert (tmp_path / "files/plain-again").read_bytes() == b"new plain bytes"
    with store.open("cipher") as f:
        assert f.read() == b"secret bytes"
    with store.open("plain") as f:
        assert f.read() == b"plain bytes"
    store.put("explicit", io.BytesIO(b"explicitly protected"), encrypt=True)
    assert (tmp_path / "files/explicit").read_bytes().startswith(b"LUMOBJ01")
