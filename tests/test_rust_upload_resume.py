"""Cross-runtime resumable transfer contracts using synthetic actors and storage only."""

import hashlib
from uuid import uuid4

import pytest

from server.db import connection
from server import drive_uploads
from test_auth import account
from test_project_sync import paired
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination


def transport(kind, owner):
    if kind == "bridge":
        client, device = paired(owner, ["drive"])
        return client, dict(client.headers), "/bridge/drive/uploads/", device["id"]
    if kind == "mobile":
        owner, _, client, device = paired_mobile()
        path = f"/api/devices/{device}/data-access"
        owner.put(
            path, json={"areas": ["drive"], "revision": owner.get(path).json()["revision"]}
        ).raise_for_status()
        return client, auth(client), "/api/drive/uploads/", device
    return owner, auth(owner), "/api/drive/uploads/", None


@pytest.fixture
def resume(destination, monkeypatch):
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_RESERVE_BYTES", "0")
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_RESERVE_PERCENT", "0")
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")
    return destination


@pytest.mark.parametrize("kind", ["browser", "mobile", "bridge"])
@pytest.mark.parametrize("completed", [False, True])
def test_cancel_existing_python_transfer_preserves_published_file(resume, request, kind, completed):
    owner, _, _ = resume
    client, headers, base, _ = transport(kind, owner)
    other, _, other_base, _ = transport(kind, account()[0])
    body = {"name": "Cancel.txt", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()}
    begin = client.post(base + str(uuid4()), json=body)
    assert begin.status_code == 200, begin.text
    key = begin.json()["id"]
    path = base + key
    client.put(path, params={"offset": 0}, content=b"one").raise_for_status()
    if completed:
        saved = client.post(path + "/finish")
        assert saved.status_code == 200, saved.text
        drive_uploads.stage(key).write_bytes(b"left after commit")
    rust = request.getfixturevalue("rust_server")
    stranger_headers = dict(other.headers) if kind == "bridge" else auth(other)
    assert rust.delete(other_base + key, headers=stranger_headers).status_code == 404
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (key,))
        assert rust.delete(path, headers=headers).status_code == 409
    response = rust.delete(path, headers=headers)
    assert response.status_code == 200 and response.json() == {"cancelled": True, "completed": completed}, (
        response.text
    )
    assert not drive_uploads.stage(key).exists()
    assert client.get(path).status_code == 404
    if completed:
        route = ("/bridge/drive/files/" if kind == "bridge" else "/api/files/") + key + "/content"
        assert client.get(route).content == b"one"
    assert rust.delete(path, headers=headers).status_code == 404


def test_cancel_unlinks_only_own_stage_and_rejects_changed_stage_root(resume, request, tmp_path):
    owner, _, _ = resume
    begun = owner.post(
        "/api/drive/uploads/" + str(uuid4()), json={"name": "Path.txt", "size": 1, "sha256": "0" * 64}
    ).json()
    key = begun["id"]
    path = "/api/drive/uploads/" + key
    stage = drive_uploads.stage(key)
    outside = tmp_path / "original"
    outside.write_bytes(b"untouched")
    stage.symlink_to(outside)
    rust = request.getfixturevalue("rust_server")
    assert rust.delete(path, headers=auth(owner)).status_code == 200
    assert outside.read_bytes() == b"untouched"
    begun = owner.post(
        "/api/drive/uploads/" + str(uuid4()), json={"name": "Root.txt", "size": 1, "sha256": "0" * 64}
    ).json()
    key = begun["id"]
    path = "/api/drive/uploads/" + key
    root = drive_uploads.stage(key).parent
    root.rename(root.with_name("drive-uploads-original"))
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / key).write_bytes(b"keep")
    root.symlink_to(foreign, target_is_directory=True)
    try:
        assert rust.delete(path, headers=auth(owner)).status_code == 503
        assert (foreign / key).read_bytes() == b"keep"
        with connection() as db:
            assert db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (key,)).fetchone()
    finally:
        root.unlink()
        root.with_name("drive-uploads-original").rename(root)
    assert rust.delete(path, headers=auth(owner)).status_code == 200


def test_cancel_retry_after_unlink_and_database_rollback(resume, request):
    owner, _, _ = resume
    begun = owner.post(
        "/api/drive/uploads/" + str(uuid4()), json={"name": "Retry.txt", "size": 1, "sha256": "0" * 64}
    ).json()
    key = begun["id"]
    path = "/api/drive/uploads/" + key
    drive_uploads.stage(key).write_bytes(b"x")
    rust = request.getfixturevalue("rust_server")
    with connection() as db:
        db.execute(
            "CREATE FUNCTION test_cancel_fail() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RAISE EXCEPTION 'synthetic cancel fault'; END$$"
        )
        db.execute(
            "CREATE TRIGGER test_cancel_fault BEFORE DELETE ON drive_uploads FOR EACH ROW EXECUTE FUNCTION test_cancel_fail()"
        )
    try:
        assert rust.delete(path, headers=auth(owner)).status_code == 503
        assert not drive_uploads.stage(key).exists()
        with connection() as db:
            assert db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (key,)).fetchone()
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER test_cancel_fault ON drive_uploads")
            db.execute("DROP FUNCTION test_cancel_fail()")
    assert rust.delete(path, headers=auth(owner)).json() == {"cancelled": True, "completed": False}
