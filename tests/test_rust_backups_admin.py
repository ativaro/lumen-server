"""Native backup repository contract with synthetic repositories only; no real backup is touched."""
import base64
import hashlib
import json
import os
import tempfile
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway_app import app
from database import connection
from service_keys import cipher
from test_auth import account
from test_backup_recovery import paired, rest as rest

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def volume(monkeypatch, tmp_path):
    """A checked filesystem backup target on a different volume than the system data."""
    data = Path(tempfile.mkdtemp(prefix="lumen-backup-system-", dir="/tmp"))
    root = tmp_path / "backup-volume"
    root.mkdir()
    if root.stat().st_dev == data.stat().st_dev:
        pytest.skip("Separate test volume required: run pytest with --basetemp outside /tmp")
    (root / ".lumen-storage").write_text("synthetic-backup-volume")
    monkeypatch.setenv("LUMEN_DATA", str(data))
    monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({"backup-volume": {"path": str(root), "marker": "synthetic-backup-volume"}}))

    def create(encrypted):
        identity = str(uuid4())
        with connection() as db:
            db.execute(
                "INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent,encryption_enabled) VALUES(%s,'Synthetic backups','filesystem',%s,now(),0,0,%s)",
                (identity, cipher().encrypt(json.dumps({"root": "backup-volume"}).encode()).decode(), encrypted),
            )
            db.execute("INSERT INTO storage_classes VALUES('backup',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (identity,))
        return identity, root / identity

    yield create


def repository(device, token=None):
    auth = base64.b64encode((device["id"] + ":" + (token or device["backup_token"])).encode()).decode()
    return TestClient(app, headers={"Authorization": "Basic " + auth}), "/backup/" + device["id"] + "/"


def synthetic():
    """A restic-shaped repository: content-addressed packs, index, keys and a snapshot."""
    files = {"config": os.urandom(155)}
    for kind, sizes in (("keys", [460]), ("data", [1, 65535, 65536, 65537, 3 * 1024 * 1024 + 7]), ("index", [900]), ("snapshots", [300])):
        for size in sizes:
            content = os.urandom(size)
            files[kind + "/" + hashlib.sha256(content).hexdigest()] = content
    return files


@pytest.mark.parametrize("encrypted", [False, True])
def test_synthetic_restore_is_byte_identical_in_a_separate_location(encrypted, volume, rust_server, tmp_path):
    owner, _ = account()
    identity, stored = volume(encrypted)
    source = owner.post("/api/devices", json={"name": "Synthetic source"}).json()
    target = owner.post("/api/devices", json={"name": "Synthetic restore target"}).json()
    client, root = repository(source)
    files = synthetic()
    assert client.post(root + "?create=true").status_code == 200
    for path, content in files.items():
        response = client.post(root + path, content=content)
        assert response.status_code == 200, (path, response.text)
    # Stored objects are opaque: encrypted targets never hold the plaintext bytes.
    on_disk = {p.read_bytes() for p in stored.iterdir()}
    assert len(on_disk) == len(files)
    assert all((content in on_disk) is (not encrypted) for content in files.values())
    listing = client.get(root + "data/", headers={"Accept": "application/vnd.x.restic.rest.v2"})
    assert listing.headers["content-type"].startswith("application/vnd.x.restic.rest.v2")
    assert {row["name"]: row["size"] for row in listing.json()} == {p[5:]: len(c) for p, c in files.items() if p.startswith("data/")}
    assert sorted(client.get(root + "data").json()) == sorted(p[5:] for p in files if p.startswith("data/"))
    # Restore through a delegated, read-only recovery grant into a separate test location.
    assert owner.delete("/api/devices/" + source["id"] + "?remove=true").status_code == 200
    grant = owner.post("/api/backups/" + source["id"] + "/recovery", json={"target_device": target["id"]})
    assert grant.status_code == 200 and "token" not in grant.text
    bridge = TestClient(app, headers={"Authorization": "Bearer " + target["token"]})
    delegated = bridge.get("/bridge/backup-targets").json()[0]
    recovery, _ = repository(source, delegated["backup_token"])
    restored = tmp_path / "restore-location"
    for path in files:
        response = recovery.get(root + path)
        assert response.status_code == 200, path
        (restored / path).parent.mkdir(parents=True, exist_ok=True)
        (restored / path).write_bytes(response.content)
    assert {str(p.relative_to(restored)): p.read_bytes() for p in restored.rglob("*") if p.is_file()} == files
    pack = next(p for p, c in files.items() if len(c) == 65537)
    part = recovery.get(root + pack, headers={"Range": "bytes=65530-65536"})
    assert part.status_code == 206 and part.content == files[pack][65530:]
    assert part.headers["content-range"] == f"bytes 65530-65536/{len(files[pack])}"
    assert recovery.get(root + pack, headers={"Range": "bytes=-3"}).content == files[pack][-3:]
    assert recovery.head(root + pack).headers["content-length"] == str(len(files[pack]))
    assert recovery.post(root + "data/" + "d" * 64, content=b"no write").status_code == 403
    assert recovery.post(root + "locks/" + "e" * 64, content=b"lock").status_code == 200
    assert recovery.delete(root + "locks/" + "e" * 64).status_code == 200


def test_damaged_objects_are_rejected(volume, rust_server):
    owner, _ = account()
    identity, stored = volume(True)
    device = owner.post("/api/devices", json={"name": "Damage"}).json()
    client, root = repository(device)
    packs = {}
    for size in (10, 200_000):
        content = os.urandom(size)
        path = "data/" + hashlib.sha256(content).hexdigest()
        assert client.post(root + path, content=content).status_code == 200
        packs[size] = (path, content)
    with connection() as db:
        user = db.execute("SELECT user_id FROM devices WHERE id=%s", (device["id"],)).fetchone()["user_id"]

    def object_file(path):
        return stored / hashlib.sha256(f"backups/{user}/{device['id']}/{path}".encode()).hexdigest()

    small, large = packs[10], packs[200_000]
    # A changed header byte fails before any plaintext leaves the server.
    raw = bytearray(object_file(small[0]).read_bytes())
    raw[20] ^= 1
    object_file(small[0]).write_bytes(bytes(raw))
    damaged = client.get(root + small[0])
    assert damaged.status_code == 503 and small[1] not in damaged.content
    # A flipped record later in the object aborts the transfer instead of returning altered bytes.
    raw = bytearray(object_file(large[0]).read_bytes())
    raw[-30] ^= 1
    object_file(large[0]).write_bytes(bytes(raw))
    with pytest.raises(httpx.HTTPError):
        client.get(root + large[0])
    # Truncation is detected from the authenticated length.
    object_file(large[0]).write_bytes(bytes(raw[:-100]))
    assert client.get(root + large[0]).status_code == 503


def test_plain_object_digest_is_verified_on_full_reads(volume, rust_server):
    owner, _ = account()
    identity, stored = volume(False)
    device = owner.post("/api/devices", json={"name": "Plain damage"}).json()
    client, root = repository(device)
    content = os.urandom(1000)
    path = "data/" + hashlib.sha256(content).hexdigest()
    assert client.post(root + path, content=content).status_code == 200
    (stored_file,) = list(stored.iterdir())
    stored_file.write_bytes(b"x" * 1000)
    with pytest.raises(httpx.HTTPError):
        client.get(root + path)


def test_repository_policy_quota_fences_and_errors_without_secrets(volume, rust_server, monkeypatch, tmp_path):
    owner, user = account()
    volume(False)
    device = owner.post("/api/devices", json={"name": "Policy"}).json()
    client, root = repository(device)
    anonymous = TestClient(app)
    assert anonymous.get(root + "config").status_code == 401
    assert anonymous.get(root + "config").headers["www-authenticate"] == 'Basic realm="Lumen Backup"'
    assert repository(device, "wrong")[0].get(root + "config").status_code == 401
    other = owner.post("/api/devices", json={"name": "Other"}).json()
    assert repository(other)[0].get(root + "config").status_code == 401
    assert client.get(root + "../config").status_code in (400, 404)
    assert client.get(root + "data/" + "A" * 64).status_code == 400
    assert client.get(root + "config?x=1").status_code == 400
    assert client.post(root + "config", content=b"config").status_code == 200
    assert client.post(root + "config", content=b"overwrite").status_code == 409
    block = "data/" + "a" * 64
    assert client.post(root + block, content=b"0123456789").status_code == 200
    assert client.get(root + block, headers={"Range": "bytes=11-"}).status_code == 416
    assert client.get(root + block, headers={"Range": "bytes=11-"}).headers["content-range"] == "bytes */10"
    assert client.delete(root + block).status_code == 403
    assert client.get(root + "data/" + "f" * 64).status_code == 404
    lock = root + "locks/" + "b" * 64
    assert client.post(lock, content=b"x" * 4097).status_code == 413
    assert client.post(lock, content=iter([b"x" * 4096, b"x"])).status_code == 413
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249062)")
        assert client.post(root + "data/" + "c" * 64, content=b"bulk").status_code == 503
        assert client.post(lock, content=b"lock").status_code == 200
        assert client.delete(lock).status_code == 200
        db.execute("SELECT pg_advisory_xact_lock(86249063)")
        assert client.post(lock, content=b"lock").status_code == 503
    bridge = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    run = dict(run=str(uuid4()), operation="backup", state="running")
    assert bridge.post("/bridge/backup-status", json=run).status_code == 200
    monkeypatch.setenv("LUMEN_BACKUP_QUOTA_BYTES", "16")
    rust_server.rust_env["LUMEN_BACKUP_QUOTA_BYTES"] = "16"
    rust_server.rust_restart()
    assert client.post(root + "data/" + "c" * 64, content=b"exceeds").status_code == 507
    assert {d["id"]: d for d in owner.get("/api/devices").json()}[device["id"]]["backup_error"] == "quota"
    assert client.get(root + block).content == b"0123456789"
    overview = owner.get("/api/backups/overview").json()
    assert overview["quota_per_device"] == 16 and overview["devices"][0]["stored_bytes"] == 16
    usage = owner.get(f"/api/backups/{device['id']}/usage").json()
    assert usage == {"device_id": device["id"], "stored_bytes": 16, "source": "object-catalogue"}
    text = (tmp_path / "rust.log").read_text()
    assert device["backup_token"] not in text and device["token"] not in text and "Basic " not in text


def test_new_backup_requires_storage_and_empty_legacy_can_repin(volume, rest, rust_server):
    client, _ = account()
    device = client.post("/api/devices", json={"name": "Synthetic existing device"}).json()
    backup, root = repository(device)
    assert backup.post(root + "config", content=b"no local write").status_code == 409
    identity, _ = volume(False)
    rest.answer = lambda method, path, body: (200, {}, b"existing")
    assert backup.post(root + "?create=true").status_code == 409
    with connection() as db:
        assert db.execute("SELECT backup_target FROM devices WHERE id=%s", (device["id"],)).fetchone()["backup_target"] == "local-backup"
    rest.answer = lambda method, path, body: (404, {}, b"")
    assert backup.post(root + "?create=true").status_code == 200
    with connection() as db:
        assert db.execute("SELECT backup_target FROM devices WHERE id=%s", (device["id"],)).fetchone()["backup_target"] == identity
    assert backup.post(root + "config", content=b"synthetic encrypted restic config").status_code == 200
    assert backup.get(root + "config").content == b"synthetic encrypted restic config"
    assert [call[0] for call in rest.calls] == ["GET", "GET"]


def test_legacy_rest_repository_streams_and_reports_transport_state(rest, rust_server):
    owner, user = account()
    device, bridge = paired(owner, "Legacy")
    client, root = repository(device)
    stored = {}

    def answer(method, path, body):
        if method == "POST":
            stored[path] = body
            return (507, {}, b"full") if len(body) > 8 else (200, {}, b"")
        if path in stored:
            return 200, {"content-type": "application/octet-stream", "x-private": "no"}, stored[path]
        return 404, {}, b"internal detail"

    rest.answer = answer
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249063)")
        assert client.post(root + "locks/" + "c" * 64, content=b"busy").status_code == 503
    run = dict(run=str(uuid4()), operation="backup", state="running")
    assert bridge.post("/bridge/backup-status", json=run).status_code == 200
    assert client.post(root + "data/" + "a" * 64, content=b"new data").status_code == 409
    assert client.post(root + "locks/" + "a" * 64, content=b"small").status_code == 200
    response = client.get(root + "locks/" + "a" * 64)
    assert response.content == b"small" and "x-private" not in response.headers
    assert stored == {f"/{user['id']}/{device['id']}/locks/{'a' * 64}": b"small"}
    assert client.post(root + "locks/" + "b" * 64, content=b"too large!").status_code == 507
    assert owner.get("/api/devices").json()[0]["backup_error"] == "quota"


def test_recovery_cannot_write_after_backup_deletion_was_chosen(volume, rust_server):
    owner, _ = account()
    volume(False)
    source = owner.post("/api/devices", json={"name": "Retired source"}).json()
    target = owner.post("/api/devices", json={"name": "Recovery"}).json()
    owner.delete("/api/devices/" + source["id"])
    owner.post("/api/backups/" + source["id"] + "/recovery", json={"target_device": target["id"]})
    token = TestClient(app, headers={"Authorization": "Bearer " + target["token"]}).get("/bridge/backup-targets").json()[0]["backup_token"]
    recovery, root = repository(source, token)
    assert recovery.post(root + "locks/" + "a" * 64, content=b"lock").status_code == 200
    with connection() as db:
        db.execute("UPDATE devices SET backup_disposition='delete' WHERE id=%s", (source["id"],))
    ended = recovery.post(root + "locks/" + "b" * 64, content=b"lock")
    assert ended.status_code == 403 and ended.json()["detail"] == "Sicherungszugriff beendet."


def test_restic_init_backup_check_and_restore(volume, rust_server, tmp_path):
    """An actual restic process against the native endpoint, when a local binary is provided."""
    import subprocess

    binary = Path(".runtime/restic").resolve()
    if not binary.is_file():
        pytest.skip("Local .runtime/restic executable required")
    client, _ = account()
    volume(True)
    device = client.post("/api/devices", json={"name": "Restic roundtrip"}).json()
    env = {
        **os.environ,
        "RESTIC_REPOSITORY": f"rest:{str(rust_server.base_url).rstrip('/')}/backup/{device['id']}/",
        "RESTIC_REST_USERNAME": device["id"],
        "RESTIC_REST_PASSWORD": device["backup_token"],
        "RESTIC_PASSWORD": "synthetic-restic-test-only",
        "RESTIC_CACHE_DIR": str(tmp_path / "cache"),
    }
    source = tmp_path / "roundtrip.txt"
    content = b"Lumen storage verification\n" * 1000
    source.write_bytes(content)

    def restic(*args):
        result = subprocess.run([str(binary), *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr

    restic("init")
    restic("backup", source.name)
    restic("check", "--read-data")
    restore = tmp_path / "restore"
    restic("restore", "latest", "--target", str(restore))
    assert next(restore.rglob("roundtrip.txt")).read_bytes() == content
