from pathlib import Path
"""Storage placement, outage and append-only REST contract. S3 can run against a disposable service."""

from contextlib import closing
import io
import json
import os
from uuid import uuid4
import pytest
from fastapi import HTTPException
from database import connection
from object_store import Objects, target
from file_fixtures import immutable_file, result_artifact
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
    monkeypatch.setattr("object_store.dedicated", lambda row: row)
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
