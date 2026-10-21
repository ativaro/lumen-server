"""Storage placement, outage and append-only REST contract. S3 can run against a disposable service."""

from contextlib import closing
import base64
import io
import json
import os
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException
from server.app import app
from server.db import connection
from server.storage import Objects, target
from server.files import immutable_file, result_artifact, open_content
from test_auth import account


def configure(client, user, monkeypatch, tmp_path, kind):
    # Separate-volume validation has its own test; transport fixtures use temporary folders.
    monkeypatch.setattr("server.storage.dedicated", lambda row: row)
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    if kind == "filesystem":
        root = tmp_path / "nas"
        root.mkdir()
        (root / ".lumen-storage").write_text("synthetic-volume")
        monkeypatch.setenv(
            "LUMEN_STORAGE_ROOTS", json.dumps({"nas": {"path": str(root), "marker": "synthetic-volume"}})
        )
        payload = {"name": "Test NAS", "kind": kind, "root": "nas"}
    else:
        import boto3

        endpoint = os.environ["LUMEN_TEST_S3_URL"]
        monkeypatch.setenv("LUMEN_STORAGE_S3_ORIGINS", endpoint)
        key, secret = (
            os.environ.get("LUMEN_TEST_S3_KEY", "test-only"),
            os.environ.get("LUMEN_TEST_S3_SECRET", "test-only"),
        )
        bucket = "lumen-test-" + uuid4().hex
        with closing(
            boto3.client(
                "s3",
                endpoint_url=endpoint,
                region_name="us-east-1",
                aws_access_key_id=key,
                aws_secret_access_key=secret,
            )
        ) as s3:
            s3.create_bucket(Bucket=bucket)
        payload = dict(
            name="Test S3", kind=kind, endpoint=endpoint, bucket=bucket, access_key=key, secret_key=secret
        )
    response = client.post("/api/storage/targets", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["id"]


KINDS = [
    "filesystem",
    pytest.param(
        "s3",
        marks=pytest.mark.skipif(
            not os.getenv("LUMEN_TEST_S3_URL"), reason="Disposable S3 endpoint required"
        ),
    ),
]


@pytest.mark.parametrize("kind", KINDS)
def test_storage_files_backups_and_fail_closed(kind, monkeypatch, tmp_path, isolated_database):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "local"))
    client, user = account()
    stranger, _ = account()
    assert stranger.get("/api/storage").status_code == 403
    assert (
        stranger.post(
            "/api/storage/targets", json={"name": "bad", "kind": "filesystem", "root": "nas"}
        ).status_code
        == 403
    )
    old_device = client.post("/api/devices", json={"name": "Existing device"}).json()

    def upload(name, content):
        return client.post(
            "/api/files",
            data={"workspace": str(user["workspace_id"])},
            files={"file": (name, content, "text/plain")},
        )

    old = upload("old.txt", b"local bytes").json()
    identity = configure(client, user, monkeypatch, tmp_path, kind)
    assert "config_cipher" not in client.get("/api/storage").text
    assert client.put("/api/storage/classes/data", json={"target_id": "local-backup"}).status_code == 400
    for category in ("data", "app_data", "backup"):
        response = client.put("/api/storage/classes/" + category, json={"target_id": identity})
        assert response.status_code == 200, response.text
    new = upload("new.txt", b"external bytes").json()
    assert new["storage_target"] == identity
    assert client.get("/api/files/" + old["id"] + "/content").content == b"local bytes"
    assert client.get("/api/files/" + new["id"] + "/content").content == b"external bytes"
    assert stranger.get("/api/files/" + new["id"] + "/content").status_code == 404
    native = immutable_file(uuid4(), user["workspace_id"], user, "native.txt", b"native")
    assert native["storage_target"] == identity
    task = dict(id=uuid4(), workspace_id=user["workspace_id"], actor_id=user["id"])
    with connection(user["id"]) as db:
        result = result_artifact(db, task, "generated report")
    assert client.get("/api/files/" + str(result)).status_code == 404
    created = client.post("/api/tasks", json={
        "prompt": "Storage placement fixture", "idempotency_key": str(uuid4()),
    })
    assert created.status_code == 200, created.text
    # Bind a real API-created task and result atomically, without executing a worker or model.
    with connection(user["id"]) as db:
        task = db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s RETURNING *",
                          ("generated report", created.json()["id"])).fetchone()
        result = result_artifact(db, task, "generated report")
        db.execute("UPDATE tasks SET artifact_id=%s WHERE id=%s", (result, task["id"]))
    assert client.get("/api/files/" + str(result)).json()["storage_target"] == identity
    with open_content(result) as stream:
        assert stream.read() == b"generated report"
    assert client.put("/api/storage/classes/data", json={"target_id": "local-data"}).status_code == 200
    with connection(user["id"]) as db:
        assert result_artifact(db, task, "generated report") == result
    assert client.get("/api/files/" + new["id"] + "/content").content == b"external bytes"
    device = client.post("/api/devices", json={"name": "External backup"}).json()
    with connection() as db:
        assert (
            db.execute("SELECT backup_target FROM devices WHERE id=%s", (old_device["id"],)).fetchone()[
                "backup_target"
            ]
            == "local-backup"
        )
        assert (
            db.execute("SELECT backup_target FROM devices WHERE id=%s", (device["id"],)).fetchone()[
                "backup_target"
            ]
            == identity
        )
        db.execute("UPDATE storage_classes SET target_id='local-backup' WHERE name='backup'")
    auth = "Basic " + base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    backup = TestClient(app, headers={"Authorization": auth})
    root = "/backup/" + device["id"] + "/"
    assert backup.post(root + "?create=true").status_code == 200
    assert backup.get(root + "config").status_code == 404
    assert backup.post(root + "config", content=b"config").status_code == 200
    assert backup.post(root + "config", content=b"overwrite").status_code == 409
    block = "data/" + "a" * 64
    assert backup.post(root + block, content=b"0123456789").status_code == 200
    assert backup.head(root + block).headers["content-length"] == "10"
    partial = backup.get(root + block, headers={"Range": "bytes=2-5"})
    assert partial.status_code == 206 and partial.content == b"2345"
    assert backup.get(root + block, headers={"Range": "bytes=-3"}).content == b"789"
    assert backup.get(root + block, headers={"Range": "bytes=11-"}).status_code == 416
    assert backup.get(root + "data/", headers={"Accept": "application/vnd.x.restic.rest.v2"}).json() == [
        {"name": "a" * 64, "size": 10}
    ]
    assert backup.get(root + "data/").json() == ["a" * 64]
    assert backup.delete(root + block).status_code == 403
    assert backup.post(root + "locks/" + "b" * 64, content=b"lock").status_code == 200
    assert backup.delete(root + "locks/" + "b" * 64).status_code == 200
    monkeypatch.setenv("LUMEN_BACKUP_QUOTA_BYTES", "16")
    assert backup.post(root + "data/" + "c" * 64, content=b"exceeds").status_code == 507
    assert backup.get(root + block).content == b"0123456789"
    # A recovery grant must use the source device's pinned storage, even after the default changed.
    assert client.delete("/api/devices/" + device["id"] + "?remove=true").status_code == 200
    grant = client.post(
        "/api/backups/" + device["id"] + "/recovery", json={"target_device": old_device["id"]}
    )
    assert grant.status_code == 200
    bridge = TestClient(app, headers={"Authorization": "Bearer " + old_device["token"]})
    recovery = bridge.get("/bridge/backup-targets").json()[0]
    recovery_auth = (
        "Basic " + base64.b64encode((device["id"] + ":" + recovery["backup_token"]).encode()).decode()
    )
    backup = TestClient(app, headers={"Authorization": recovery_auth})
    assert backup.get(root + block).content == b"0123456789"
    assert backup.post(root + "data/" + "d" * 64, content=b"no write").status_code == 403
    store = Objects(target(identity))
    with pytest.raises(HTTPException) as conflict:
        store.put(str(new["id"]), io.BytesIO(b"overwrite"))
    assert conflict.value.status_code == 409
    if kind == "filesystem":
        (tmp_path / "nas" / ".lumen-storage").unlink()
    else:
        monkeypatch.setenv("LUMEN_STORAGE_S3_ORIGINS", "")
    assert client.get("/api/files/" + new["id"] + "/content").status_code == 503
    assert client.put("/api/storage/classes/data", json={"target_id": identity}).status_code == 503
    assert client.get("/api/storage").json()["classes"]["data"] == "local-data"
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'", (identity,))
    assert upload("no-fallback.txt", b"do not write locally").status_code == 503
    assert not any(
        p.read_bytes() == b"do not write locally" for p in (tmp_path / "local" / "files").iterdir()
    )
    assert backup.get(root + block).status_code == 503


@pytest.mark.parametrize("kind", KINDS)
def test_restic_init_backup_check_and_restore(kind, monkeypatch, tmp_path, isolated_database):
    """Use an actual restic process against the HTTP endpoint, not a reduced API imitation."""
    import socket
    import subprocess
    import threading
    import time
    from pathlib import Path
    import uvicorn

    binary = Path(".runtime/restic").resolve()
    if not binary.is_file():
        pytest.skip("Local .runtime/restic executable required")
    client, user = account()
    identity = configure(client, user, monkeypatch, tmp_path, kind)
    assert client.put("/api/storage/classes/backup", json={"target_id": identity}).status_code == 200
    device = client.post("/api/devices", json={"name": "Restic roundtrip"}).json()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    env = {
        **os.environ,
        "RESTIC_REPOSITORY": f"rest:http://127.0.0.1:{port}/backup/{device['id']}/",
        "RESTIC_REST_USERNAME": device["id"],
        "RESTIC_REST_PASSWORD": device["backup_token"],
        "RESTIC_PASSWORD": "synthetic-restic-test-only",
        "RESTIC_CACHE_DIR": str(tmp_path / "cache"),
    }
    source = tmp_path / "roundtrip.txt"
    content = b"Lumen storage verification\n" * 1000
    source.write_bytes(content)

    def restic(*args):
        result = subprocess.run([str(binary), *args], env=env, capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr

    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.02)
        assert server.started
        restic("init")
        restic("backup", str(source))
        restic("check", "--read-data")
        restore = tmp_path / "restore"
        restic("restore", "latest", "--target", str(restore))
        assert next(restore.rglob("roundtrip.txt")).read_bytes() == content
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive()


def test_builtin_rest_probe_uses_nonexistent_config_without_writing(monkeypatch):
    import httpx
    from server.storage import probe

    seen = []

    def get(url, **kwargs):
        seen.append(url)
        return httpx.Response(404)

    monkeypatch.setattr("server.storage.httpx.get", get)
    probe({"kind": "rest"})
    assert len(seen) == 1 and "/lumen-check-" in seen[0] and seen[0].endswith("/config")
    monkeypatch.setattr("server.storage.httpx.get", lambda *a, **k: httpx.Response(403))
    with pytest.raises(HTTPException) as denied:
        probe({"kind": "rest"})
    assert denied.value.status_code == 503
