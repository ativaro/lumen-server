"""Restic lock renewal must remain possible during a long data upload."""

import base64

import httpx
import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.db import connection
from test_auth import account
from test_storage import configure


@pytest.mark.parametrize("kind", ["filesystem", "rest"])
def test_lock_upload_is_bounded_and_independent_of_bulk_slot(kind, monkeypatch, tmp_path, isolated_database):
    owner, user = account()
    if kind == "filesystem":
        target = configure(owner, user, monkeypatch, tmp_path, kind)
        assert owner.put("/api/storage/classes/backup", json={"target_id": target}).status_code == 200
    else:

        async def send(client, request, **kwargs):
            await request.aread()
            return httpx.Response(200, request=request, stream=httpx.ByteStream(b""))

        monkeypatch.setattr(httpx.AsyncClient, "send", send)
    device = owner.post("/api/devices", json={"name": "Long backup"}).json()
    auth = base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    backup = TestClient(
        app, headers={"Authorization": "Basic " + auth, "Content-Type": "application/octet-stream"}
    )
    root = "/backup/" + device["id"] + "/"
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249062)")
        assert backup.post(root + "data/" + "a" * 64, content=b"bulk").status_code == 503
        lock = root + "locks/" + "b" * 64
        assert TestClient(app).post(lock, content=b"anonymous").status_code == 401
        assert backup.post(lock, content=b"x" * 4096).status_code == 200
        assert backup.delete(lock).status_code == 200
        # No Content-Length: the streaming limit must enforce the same bound.
        assert backup.post(lock, content=iter([b"x" * 4096, b"x"])).status_code == 413
        db.execute("SELECT pg_advisory_xact_lock(86249063)")
        assert backup.post(lock, content=b"other lock").status_code == 503
    if kind == "filesystem":
        assert backup.get(lock).status_code == 404
