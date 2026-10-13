import hashlib
from uuid import uuid4
from test_auth import account
from test_project_sync import paired
from server.db import connection


def test_resumable_large_encrypted_upload_and_ranges(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    client, _ = paired(owner, ["drive"])
    stranger, _ = paired(account()[0], ["drive"])
    with connection() as db:
        db.execute("UPDATE storage_targets SET encryption_enabled=true WHERE id='local'")
    chunk = b"large-drive-file" * (1024 * 256)
    count = 82  # >256 MiB, including the deployed /tmp budget.
    digest = hashlib.sha256()
    for _ in range(count):
        digest.update(chunk)
    size = len(chunk) * count
    body = dict(workspace=str(user["workspace_id"]), name="large.bin", size=size, sha256=digest.hexdigest())
    path = "/bridge/drive/uploads/" + str(uuid4())
    begun = client.post(path, json=body)
    assert begun.status_code == 200, begun.text
    key = "/bridge/drive/uploads/" + begun.json()["id"]
    assert stranger.get(key).status_code == 404
    assert client.post(key + "/finish").status_code == 409
    for i in range(count):
        if i == 2:
            # New request/session recovers exactly the persisted offset.
            assert client.post(path, json=body).json()["offset"] == 2 * len(chunk)
            assert client.put(key, params={"offset": 0}, content=chunk).status_code == 409
        response = client.put(
            key,
            params={"offset": i * len(chunk)},
            content=chunk,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 200, response.text
    saved = client.post(key + "/finish")
    assert saved.status_code == 200, saved.text
    row = saved.json()
    assert row["size"] == size and row["sha256"] == digest.hexdigest()
    assert client.post(key + "/finish").json()["id"] == row["id"]
    assert client.post(path, json={**body, "name": "changed.bin"}).status_code == 409
    url = "/bridge/drive/files/" + row["id"] + "/content"
    etag = '"' + digest.hexdigest() + '"'
    tail = client.get(url, headers={"Range": f"bytes={size - 100}-", "If-Range": etag})
    assert tail.status_code == 206 and tail.content == chunk[-100:]
    assert tail.headers["content-range"] == f"bytes {size - 100}-{size - 1}/{size}"
    assert client.get(url, headers={"Range": "bytes=-10"}).content == chunk[-10:]
    assert client.get(url, headers={"Range": f"bytes={size}-"}).status_code == 416
    assert stranger.get(url).status_code == 404
    complete = client.get(url)
    assert hashlib.sha256(complete.content).hexdigest() == digest.hexdigest()
    assert not (tmp_path / "drive-uploads" / row["id"]).exists()


def test_upload_cancel_quota_checksum_and_empty(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    client, _ = paired(owner, ["drive"])
    base = dict(
        workspace=str(user["workspace_id"]),
        name="file.bin",
        size=4,
        sha256=hashlib.sha256(b"good").hexdigest(),
    )

    def begin(body=base):
        return client.post("/bridge/drive/uploads/" + str(uuid4()), json=body)

    first = begin().json()
    path = "/bridge/drive/uploads/" + first["id"]
    assert client.put(path, params={"offset": 0}, content=b"bad!").status_code == 200
    assert client.post(path + "/finish").status_code == 409
    assert client.delete(path).status_code == 200
    assert client.get(path).status_code == 404
    assert not (tmp_path / "drive-uploads" / first["id"]).exists()
    monkeypatch.setenv("LUMEN_WORKSPACE_QUOTA_BYTES", "6")
    assert begin().status_code == 200
    assert begin({**base, "name": "another.bin"}).status_code == 413
    empty = begin({**base, "size": 0, "name": "empty", "sha256": hashlib.sha256(b"").hexdigest()}).json()
    saved = client.post("/bridge/drive/uploads/" + empty["id"] + "/finish")
    assert saved.status_code == 200, saved.text
    url = "/bridge/drive/files/" + saved.json()["id"] + "/content"
    assert client.get(url).content == b""


def test_busy_session_web_csrf_and_crash_cleanup(isolated_database, tmp_path, monkeypatch):
    from server import drive_uploads

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    client, _ = paired(owner, ["drive"])
    body = dict(
        workspace=str(user["workspace_id"]), name="web.bin", size=0, sha256=hashlib.sha256(b"").hexdigest()
    )
    first = owner.post("/api/drive/uploads/" + str(uuid4()), json=body)
    assert first.status_code == 200, first.text
    key = first.json()["id"]
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (key,))
        assert owner.post("/api/drive/uploads/" + key + "/finish").status_code == 409
    assert client.get("/bridge/drive/uploads/" + key).status_code == 404
    # Finalization must never allocate a second whole-file temporary copy.
    monkeypatch.setattr(
        "server.files.tempfile.TemporaryFile",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("temporary copy")),
    )
    saved = owner.post("/api/drive/uploads/" + key + "/finish")
    assert saved.status_code == 200, saved.text
    stage = drive_uploads.stage(key)
    stage.write_bytes(b"left behind after commit")
    assert owner.post("/api/drive/uploads/" + key + "/finish").status_code == 200
    assert not stage.exists()
    stage.write_bytes(b"left behind after crash")
    orphan = drive_uploads.stage(uuid4())
    orphan.write_bytes(b"orphan")
    drive_uploads.reconcile()
    assert not stage.exists() and not orphan.exists()
    csrf = owner.headers.pop("X-Lumen-CSRF")
    assert owner.post("/api/drive/uploads/" + str(uuid4()), json=body).status_code == 403
    owner.headers["X-Lumen-CSRF"] = csrf
    pending = client.post("/bridge/drive/uploads/" + str(uuid4()), json={**body, "size": 4}).json()
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE user_id=%s", (user["id"],))
    drive_uploads.reconcile()
    with connection() as db:
        assert db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (pending["id"],)).fetchone() is None
