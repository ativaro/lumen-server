from pathlib import Path
"""Storage placement, outage and append-only REST contract. S3 can run against a disposable service."""

from contextlib import closing
import io
import json
import os
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.db import connection
from server.storage import Objects, target
from server.files import immutable_file, result_artifact, open_content
from test_auth import account


def native_data(client, monkeypatch, path):
    """Start the native owner first, then point the Python side's LUMEN_DATA at ``path``.

    Native storage administration applies the separate-volume rule against the data folder it
    started with (the checkout volume); the temporary roots of a scenario are on another one.
    """
    monkeypatch.setenv("LUMEN_TEST_PIN_NATIVE_DATA", "1")
    client.get("/api/storage")
    monkeypatch.setenv("LUMEN_DATA", str(path))


def native_restart(request, data):
    """Restart the native owner with ``data`` as its own data folder (``None``: as started)."""
    rust = request.getfixturevalue("rust_server")
    if not hasattr(rust, "start_data"):
        rust.start_data = rust.rust_env.get("LUMEN_DATA")
    request.getfixturevalue("monkeypatch").setenv("LUMEN_TEST_PIN_NATIVE_DATA", "1")  # integ: keep this choice
    value = rust.start_data if data is None else str(data)
    if value is None:
        rust.rust_env.pop("LUMEN_DATA", None)
    else:
        rust.rust_env["LUMEN_DATA"] = value
    rust.rust_restart()


def configure(client, user, monkeypatch, tmp_path, kind):
    """Create a destination through the native administration API.

    The native owner applies the separate-volume rule against the data folder it started with,
    so a scenario sets LUMEN_DATA only after a native request has started the server
    (``native_data``).
    Python object writes in the same scenario keep their own separate-volume stub.
    """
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
def test_storage_files_backups_and_fail_closed(kind, monkeypatch, tmp_path, isolated_database, request):
    client, user = account()
    stranger, _ = account()
    assert stranger.get("/api/storage").status_code == 403
    native_data(stranger, monkeypatch, tmp_path / "local")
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
    native = immutable_file(uuid4(), user["data_owner"], user, "native.txt", b"native")
    assert native["storage_target"] == identity
    task = dict(id=uuid4(), data_owner=user["data_owner"], actor_id=user["id"])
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
    # integ: uploads are native now, so the local fallback to rule out is the native data folder too.
    local = [tmp_path / "local", Path(request.getfixturevalue("rust_server").rust_env.get("LUMEN_DATA") or tmp_path / "local")]
    assert not any(
        p.is_file() and p.read_bytes() == b"do not write locally" for root in local for p in (root / "files").rglob("*")
    )


def test_builtin_rest_probe_uses_nonexistent_config_without_writing(monkeypatch, isolated_database):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    seen, status = [], [404]

    class Rest(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.command, self.path))
            self.send_response(status[0])
            self.send_header("content-length", "0")
            self.end_headers()

        do_POST = do_PUT = do_DELETE = do_GET

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Rest)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setenv("LUMEN_REST_URL", f"http://127.0.0.1:{server.server_port}/")
        client, user = account()
        with connection() as db:
            db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
        response = client.post("/api/storage/targets/local-backup/check")
        assert response.status_code == 200, response.text
        assert len(seen) == 1 and seen[0][0] == "GET"
        assert seen[0][1].startswith("/lumen-check-") and seen[0][1].endswith("/config")
        status[0] = 403
        denied = client.post("/api/storage/targets/local-backup/check")
        assert denied.status_code == 503
        assert denied.json()["detail"] == "Der Sicherungsdienst hat keine gültige Antwort geliefert."
        assert [method for method, _ in seen] == ["GET", "GET"]
    finally:
        server.shutdown()
        server.server_close()
