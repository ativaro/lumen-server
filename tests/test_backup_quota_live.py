"""Opt-in actual bounded rest-server repository; no production volume involved."""

import base64
import hashlib
import os
from uuid import uuid4
import httpx
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from test_auth import account
from test_backup_recovery import paired

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.mark.skipif(not os.getenv("LUMEN_QUOTA_TEST_URL"), reason="Disposable 1 KiB rest-server required")
def test_real_full_repository_keeps_read_access_and_reports_quota(monkeypatch):
    monkeypatch.setenv("LUMEN_REST_URL", os.environ["LUMEN_QUOTA_TEST_URL"])
    a, user = account()
    device, bridge = paired(a, "Actual quota")
    bridge.post("/bridge/backup-status", json=dict(run=str(uuid4()), operation="backup", state="running"))
    auth = "Basic " + base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    client = TestClient(app, headers={"Authorization": auth})
    root = "/backup/" + device["id"] + "/"
    # Seed an existing repository in the disposable service. The gateway can restore
    # its data and acquire restic locks. New data belongs on a dedicated target.
    assert client.post(root + "?create=true").status_code == 409
    block = "data/" + hashlib.sha256(b"b" * 800).hexdigest()
    rest = os.environ["LUMEN_QUOTA_TEST_URL"].rstrip("/")
    with httpx.Client(base_url=f"{rest}/{user['id']}/{device['id']}/", trust_env=False) as seed:
        assert seed.post("?create=true").status_code == 200
        assert seed.post("config", content=b"a" * 100).status_code == 200
        assert seed.post(block, content=b"b" * 800).status_code == 200
    first = root + block
    assert client.post(first, content=b"b" * 800).status_code == 409
    failed = client.post(root + "locks/" + hashlib.sha256(b"c" * 500).hexdigest(), content=b"c" * 500)
    assert failed.status_code in (413, 507), failed.status_code
    assert a.get("/api/devices").json()[0]["backup_error"] == "quota"
    assert client.get(first).content == b"b" * 800
    assert client.delete(first).status_code == 403
