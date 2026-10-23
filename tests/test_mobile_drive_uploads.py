"""Real mobile sessions exercise the nested resumable Drive upload router."""
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from server import mobile_devices
from server.db import connection
from test_mobile_login import phone
from test_mobile_panorama import grants
from test_mobile_scopes import mobile_storage, paired_mobile


@pytest.fixture
def upload_mobile(isolated_database, mobile_storage, monkeypatch):
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_RESERVE_BYTES", "0")
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_RESERVE_PERCENT", "0")
    with connection() as db:
        db.execute("UPDATE storage_targets SET budget_bytes=%s WHERE id='local-data'", (128 * 1024**2,))
    owner, user, mobile, identity = paired_mobile()
    grants(owner, identity, ["drive"])
    return owner, user, mobile, identity


def test_mobile_large_upload_resumes_finishes_and_can_cancel(upload_mobile):
    _, _, mobile, _ = upload_mobile
    size = 65 * 1024**2
    chunk = b"x" * (4 * 1024**2)
    checksum = hashlib.sha256()
    for offset in range(0, size, len(chunk)):
        checksum.update(chunk[:min(len(chunk), size - offset)])
    body = dict(name="mobile-large.txt", size=size, sha256=checksum.hexdigest(), mime="text/plain")
    start = "/api/drive/uploads/" + str(uuid4())
    begun = mobile.post(start, json=body)
    assert begun.status_code == 200, begun.text
    key = "/api/drive/uploads/" + begun.json()["id"]
    assert begun.json()["offset"] == 0
    assert mobile.put(key, params={"offset": 0}, content=chunk).status_code == 200
    assert mobile.post(start, json=body).json()["offset"] == len(chunk)
    resumed = phone()
    resumed.cookies.update(mobile.cookies)
    resumed.headers["X-Lumen-CSRF"] = mobile.headers["X-Lumen-CSRF"]
    assert resumed.get(key).json()["offset"] == len(chunk)
    assert resumed.put(key, params={"offset": 0}, content=chunk).status_code == 409
    for offset in range(len(chunk), size, len(chunk)):
        part = chunk[:min(len(chunk), size - offset)]
        response = resumed.put(key, params={"offset": offset}, content=part)
        assert response.status_code == 200, response.text
        assert response.json()["offset"] == offset + len(part)
    complete = resumed.post(key + "/finish")
    assert complete.status_code == 200, complete.text
    saved = complete.json()
    assert saved["size"] == size and saved["sha256"] == checksum.hexdigest()
    assert resumed.post(key + "/finish").json()["id"] == saved["id"]
    tail = resumed.get("/api/files/" + saved["id"] + "/content", headers={"Range": "bytes=-32"})
    assert tail.status_code == 206 and tail.content == b"x" * 32
    pending = resumed.post("/api/drive/uploads/" + str(uuid4()), json={**body, "name": "cancel.txt"})
    assert pending.status_code == 200, pending.text
    pending_path = "/api/drive/uploads/" + pending.json()["id"]
    assert resumed.delete(pending_path).status_code == 200
    assert resumed.get(pending_path).status_code == 404


@pytest.mark.parametrize("operation", ["begin", "status", "append", "finish", "cancel"])
def test_revoked_drive_blocks_every_upload_operation(upload_mobile, operation):
    owner, user, mobile, identity = upload_mobile
    body = dict(name="pending.txt", size=1, sha256=hashlib.sha256(b"x").hexdigest())
    begun = mobile.post("/api/drive/uploads/" + str(uuid4()), json=body)
    assert begun.status_code == 200, begun.text
    key = "/api/drive/uploads/" + begun.json()["id"]
    grants(owner, identity, ["notes"])
    if operation == "begin":
        response = mobile.post("/api/drive/uploads/" + str(uuid4()), json=body)
    elif operation == "status":
        response = mobile.get(key)
    elif operation == "append":
        response = mobile.put(key, params={"offset": 0}, content=b"x")
    elif operation == "finish":
        response = mobile.post(key + "/finish")
    else:
        response = mobile.delete(key)
    assert response.status_code == 403, response.text
    with connection() as db:
        rows = db.execute("SELECT received,completed FROM drive_uploads WHERE user_id=%s", (user["id"],)).fetchall()
        assert rows == [{"received": 0, "completed": False}]


@pytest.mark.parametrize("path", ["/bridge/drive/uploads/value", "/api/other/uploads/value", "/api/drive/uploadstuff/value"])
def test_local_upload_template_is_not_a_global_mobile_grant(monkeypatch, path):
    def forbidden(*args):
        raise AssertionError("Unrelated mounts must not enter the Drive grant")
    monkeypatch.setattr(mobile_devices, "area", forbidden)
    request = Request(dict(type="http", method="POST", path=path, headers=[], route=SimpleNamespace(path="/uploads/{request_id}")))
    with pytest.raises(HTTPException) as denied:
        mobile_devices.authorize(request, {})
    assert denied.value.status_code == 403
