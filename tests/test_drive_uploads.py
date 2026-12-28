import os
from pathlib import Path
import hashlib
from uuid import uuid4
from test_auth import account
from test_project_sync import paired
from database import connection


def stage(key):
    """The native owner's stage path below LUMEN_DATA, for direct byte checks."""
    root = Path(os.getenv("LUMEN_DATA", ".runtime/data")) / "drive-uploads"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root / str(key)


def test_numbered_recording_shortens_the_name_and_uses_the_next_free_number(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    name = "ü" * 196 + ".wav"
    for expected in (name, "ü" * 145 + " (2).wav"):
        data = b"RIFF0000WAVE"
        body = dict(name=name + "extra", size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                    mime="audio/wav", numbered=True)
        start = owner.post("/api/drive/uploads/" + str(uuid4()), json=body)
        assert start.status_code == 200, start.text
        path = "/api/drive/uploads/" + start.json()["id"]
        assert owner.put(path, params={"offset": 0}, content=data).status_code == 200
        saved = owner.post(path + "/finish")
        assert saved.status_code == 200 and saved.json()["name"] == expected, saved.text


def test_resumable_large_encrypted_upload_and_ranges(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    client, _ = paired(owner, ["drive"])
    stranger, _ = paired(account()[0], ["drive"])
    with connection() as db:
        db.execute("UPDATE storage_targets SET encryption_enabled=true WHERE id='local-data'")
    chunk = b"large-drive-file" * (1024 * 256)
    count = 82  # >256 MiB, including the deployed /tmp budget.
    digest = hashlib.sha256()
    for _ in range(count):
        digest.update(chunk)
    size = len(chunk) * count
    body = dict(name="large.bin", size=size, sha256=digest.hexdigest())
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
    monkeypatch.setenv("LUMEN_USER_QUOTA_BYTES", "6")
    assert begin().status_code == 200
    assert begin({**base, "name": "another.bin"}).status_code == 413
    empty = begin({**base, "size": 0, "name": "empty", "sha256": hashlib.sha256(b"").hexdigest()}).json()
    saved = client.post("/bridge/drive/uploads/" + empty["id"] + "/finish")
    assert saved.status_code == 200, saved.text
    url = "/bridge/drive/files/" + saved.json()["id"] + "/content"
    assert client.get(url).content == b""


def test_busy_session_web_csrf_and_crash_cleanup(isolated_database, tmp_path, monkeypatch):

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    client, _ = paired(owner, ["drive"])
    body = dict(
        name="web.bin", size=0, sha256=hashlib.sha256(b"").hexdigest()
    )
    first = owner.post("/api/drive/uploads/" + str(uuid4()), json=body)
    assert first.status_code == 200, first.text
    key = first.json()["id"]
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (key,))
        assert owner.post("/api/drive/uploads/" + key + "/finish").status_code == 409
    assert client.get("/bridge/drive/uploads/" + key).status_code == 404
    saved = owner.post("/api/drive/uploads/" + key + "/finish")
    assert saved.status_code == 200, saved.text
    staged = stage(key)
    staged.write_bytes(b"left behind after commit")
    assert owner.post("/api/drive/uploads/" + key + "/finish").status_code == 200
    assert not staged.exists()
    staged.write_bytes(b"left behind after crash")
    orphan = stage(uuid4())
    orphan.write_bytes(b"orphan")
    # The native owner reconciles completed and orphan stages before each new transfer.
    assert owner.post("/api/drive/uploads/" + str(uuid4()), json=body).status_code == 200
    assert not staged.exists() and not orphan.exists()
    csrf = owner.headers.pop("X-Lumen-CSRF")
    assert owner.post("/api/drive/uploads/" + str(uuid4()), json=body).status_code == 403
    owner.headers["X-Lumen-CSRF"] = csrf
    pending = client.post("/bridge/drive/uploads/" + str(uuid4()), json={**body, "size": 4}).json()
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE user_id=%s", (user["id"],))
    assert owner.post("/api/drive/uploads/" + str(uuid4()), json=body).status_code == 200
    with connection() as db:
        assert db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (pending["id"],)).fetchone() is None


def test_folder_upload_takes_one_safe_name_per_step(isolated_database, tmp_path, monkeypatch):
    """A folder upload sends each folder and file name on its own; a path never passes as a name."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()

    def begin(name, folder=None, content=b"x"):
        body = dict(name=name, size=len(content), sha256=hashlib.sha256(content).hexdigest(), folder=folder)
        return owner.post("/api/drive/uploads/" + str(uuid4()), json=body)

    top = owner.post("/api/file-folders", json={"name": "Urlaub", "parent_id": None})
    assert top.status_code == 200, top.text
    sub = owner.post("/api/file-folders", json={"name": "2026", "parent_id": top.json()["id"]})
    assert sub.status_code == 200 and sub.json()["parent_id"] == top.json()["id"], sub.text
    for name in ("..", ".", "", " ", "../Urlaub", "a/b", "/etc", "a\\b", "..\\a", "a\nb"):
        assert owner.post("/api/file-folders", json={"name": name, "parent_id": sub.json()["id"]}).status_code == 422, name
        assert begin(name, sub.json()["id"]).status_code == 422, name
    assert owner.post("/api/file-folders", json={"name": "2026", "parent_id": top.json()["id"]}).status_code == 409
    assert begin("see.txt", str(uuid4())).status_code == 404
    started = begin("see.txt", sub.json()["id"])
    assert started.status_code == 200, started.text
    key = "/api/drive/uploads/" + started.json()["id"]
    assert owner.put(key, params={"offset": 0}, content=b"x", headers={"Content-Type": "application/octet-stream"}).status_code == 200
    saved = owner.post(key + "/finish")
    assert saved.status_code == 200 and saved.json()["folder_id"] == sub.json()["id"], saved.text
    again = begin("see.txt", sub.json()["id"], b"y")
    key = "/api/drive/uploads/" + again.json()["id"]
    owner.put(key, params={"offset": 0}, content=b"y", headers={"Content-Type": "application/octet-stream"})
    assert owner.post(key + "/finish").status_code == 409  # an existing name needs the explicit new version
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM file_folders").fetchone()["n"] == 2
