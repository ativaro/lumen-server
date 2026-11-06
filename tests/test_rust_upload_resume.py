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
from test_mobile_scopes import mobile_storage as mobile_storage
from test_mobile_drive_uploads import upload_mobile as upload_mobile
from test_mobile_upload_migration import old_upload as old_upload, preview, approve, complete


def test_mobile_confirmation_has_no_native_bridge_alias(old_upload, request):
    from server.app import app

    # The two confirmations require a Mobile cookie, not a paired-device bearer.
    from scripts.backend_inventory import effective_routes

    paths = {route.path for route in effective_routes(app.routes)}
    assert not any(path.startswith("/bridge/drive/uploads/") and path.endswith(("/review", "/adopt")) for path in paths)
    c = old_upload
    rust = request.getfixturevalue("rust_server")
    native, _ = paired(c["owner"], ["drive"])
    for action in ("review", "adopt"):
        path = "/bridge/drive/uploads/" + str(c["request"]) + "/" + action
        for client, headers in ((c["mobile"], auth(c["mobile"])), (native, dict(native.headers))):
            assert client.post(path, json=c["expected"]).status_code == 404
            assert rust.post(path, headers=headers, json=c["expected"]).status_code == 404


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


@pytest.mark.parametrize("kind", ["browser", "mobile", "bridge"])
def test_resume_chunks_cross_runtime_restart_and_completed_receipt(resume, request, kind):
    owner, _, _ = resume
    client, headers, base, _ = transport(kind, owner)
    payload = b"a" * (4 * 1024**2) + b"tail"
    body = {
        "name": "Resume.txt",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "mime": "text/plain",
    }
    begun = client.post(base + str(uuid4()), json=body)
    begun.raise_for_status()
    key = begun.json()["id"]
    path = base + key
    rust = request.getfixturevalue("rust_server")
    assert rust.get(path, headers=headers).json() == begun.json()
    assert (
        rust.put(path, headers=headers, params={"offset": 0}, content=payload[: 4 * 1024**2]).json()["offset"]
        == 4 * 1024**2
    )
    old, new = rust.rust_restart()
    assert old != new
    assert client.get(path).json() == rust.get(path, headers=headers).json()
    assert rust.put(path, headers=headers, params={"offset": 0}, content=b"x").status_code == 409
    assert rust.put(path, headers=headers, params={"offset": 4 * 1024**2}, content=b"").status_code == 409
    assert (
        rust.put(path, headers=headers, params={"offset": 4 * 1024**2}, content=b"12345").status_code == 409
    )
    assert (
        rust.put(
            path, headers=headers, params={"offset": 4 * 1024**2}, content=b"x" * (4 * 1024**2 + 1)
        ).status_code
        == 413
    )
    assert rust.put(path, headers=headers, params={"offset": 4 * 1024**2}, content=b"tail").status_code == 200
    done = client.post(path + "/finish")
    done.raise_for_status()
    assert rust.get(path, headers=headers).json() == client.get(path).json()
    content_path = ("/bridge/drive/files/" if kind == "bridge" else "/api/files/") + key + "/content"
    assert client.get(content_path).content == payload
    with connection() as db:
        db.execute("UPDATE files SET sha256=%s WHERE id=%s", ("0" * 64, key))
    assert rust.get(path, headers=headers).status_code == 409


def test_chunk_sql_rollback_truncates_uncommitted_bytes_and_preserves_offset(resume, request):
    owner, _, _ = resume
    key = owner.post(
        "/api/drive/uploads/" + str(uuid4()),
        json={"name": "Rollback.txt", "size": 6, "sha256": hashlib.sha256(b"onetwo").hexdigest()},
    ).json()["id"]
    path = "/api/drive/uploads/" + key
    rust = request.getfixturevalue("rust_server")
    with connection() as db:
        db.execute(
            "CREATE FUNCTION test_receive_fail() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RAISE EXCEPTION 'synthetic receive fault'; END$$"
        )
        db.execute(
            "CREATE TRIGGER test_receive_fault BEFORE UPDATE ON drive_uploads FOR EACH ROW EXECUTE FUNCTION test_receive_fail()"
        )
    try:
        assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"badbad").status_code == 503
        assert drive_uploads.stage(key).read_bytes() == b"badbad"
        assert owner.get(path).json()["offset"] == 0
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER test_receive_fault ON drive_uploads")
            db.execute("DROP FUNCTION test_receive_fail()")
    assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").status_code == 200
    assert drive_uploads.stage(key).read_bytes() == b"one"
    assert owner.put(path, params={"offset": 3}, content=b"two").status_code == 200
    assert owner.post(path + "/finish").status_code == 200


def test_chunk_budget_and_stranger(resume, request, monkeypatch):
    owner, _, _ = resume
    key = owner.post(
        "/api/drive/uploads/" + str(uuid4()), json={"name": "Bounds.txt", "size": 6, "sha256": "0" * 64}
    ).json()["id"]
    path = "/api/drive/uploads/" + key
    monkeypatch.setenv("LUMEN_DRIVE_STAGE_BUDGET_BYTES", "5")
    rust = request.getfixturevalue("rust_server")
    stranger = account()[0]
    assert rust.put(path, headers=auth(stranger), params={"offset": 0}, content=b"one").status_code == 404
    assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").status_code == 507
    assert not drive_uploads.stage(key).exists()


@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize("scope_free", [False, True])
def test_mobile_historical_approval_and_immutable_receipt(old_upload, request, completed, scope_free):
    c = old_upload
    if completed:
        complete(c)
    if scope_free:
        with connection() as db:
            db.execute("UPDATE drive_uploads SET metadata=metadata-'workspace' WHERE id=%s", (c["key"],))
    client = c["mobile"]
    path = "/api/drive/uploads/" + str(c["key"])
    rust = request.getfixturevalue("rust_server")
    assert rust.get(path, headers=auth(client)).status_code in (403, 409)
    assert approve(c, preview(c)).status_code == 200
    headers = {**auth(client), "X-Lumen-Upload-Approval": client.headers["X-Lumen-Upload-Approval"]}
    status = rust.get(path, headers=headers)
    assert status.status_code == 200, status.text
    assert status.json() == client.get(path).json()
    if not completed:
        response = rust.put(path, headers=headers, params={"offset": 4}, content=c["payload"][4:])
        assert response.status_code == 200, response.text
        assert rust.post(path + "/finish", headers=headers).status_code == 200
    assert rust.get(path, headers=headers).status_code == 200
    with connection() as db:
        db.execute("DELETE FROM drive_binding_receipts WHERE user_id=%s", (c["user"]["id"],))
    assert rust.get(path, headers=headers).status_code == 409


def test_native_historical_approval_and_withdrawn_receipt(resume, request, monkeypatch, tmp_path):
    import test_drive_binding_migration as binding

    _, user, client, device, file = binding.setup(monkeypatch, tmp_path)
    intent = str(uuid4())
    body = binding.upload_body(user)
    row = binding.historical_stage(user, device, intent, body)
    path = "/bridge/drive/uploads/" + row["id"]
    rust = request.getfixturevalue("rust_server")
    headers = dict(client.headers)
    assert rust.get(path, headers=headers).status_code == 409
    plan = binding.plan(user, file)
    plan["uploads"] = [{"request_id": intent, "body": body}]
    binding.resume(client, plan, binding.preview(client, plan), row["id"])
    assert rust.get(path, headers=headers).status_code == 200
    assert rust.put(path, headers=headers, params={"offset": 0}, content=b"queued").status_code == 200
    saved = rust.post(path + "/finish", headers=headers)
    saved.raise_for_status()
    assert rust.get(path, headers=headers).json() == client.get(path).json()
    with connection() as db:
        db.execute("DELETE FROM drive_binding_receipts WHERE user_id=%s", (user["id"],))
    assert rust.get(path, headers=headers).status_code == 409


def test_code_app_chunk_uses_original_device_and_requires_artifacts(resume, request):
    from test_desktop_code_delegation import environment
    from test_desktop_app_scopes import app_client

    owner, user, device, native, client, _ = environment(("code", "tasks", "drive", "artifacts", "notes"))
    begun = client.post(
        "/api/drive/uploads/" + str(uuid4()),
        json={"name": "Code.txt", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()},
    )
    begun.raise_for_status()
    path = "/api/drive/uploads/" + begun.json()["id"]
    rust = request.getfixturevalue("rust_server")
    assert rust.get(path, headers=auth(client)).status_code == 200
    assert rust.put(path, headers=auth(client), params={"offset": 0}, content=b"one").status_code == 200
    assert client.post(path + "/finish").status_code == 200
    notes = app_client(native, user, device, "notes")
    assert rust.get(path, headers=auth(notes)).status_code == 403
    assert rust.delete(path, headers=auth(client)).status_code == 403
    with connection() as db:
        db.execute(
            "UPDATE devices SET capabilities=array_remove(capabilities,'artifacts') WHERE id=%s",
            (device["id"],),
        )
    assert rust.get(path, headers=auth(client)).status_code == 403


def test_chunk_does_not_follow_symlinks_or_trust_missing_committed_bytes(resume, request, tmp_path):
    owner, _, _ = resume
    key = owner.post(
        "/api/drive/uploads/" + str(uuid4()), json={"name": "Safe.txt", "size": 6, "sha256": "0" * 64}
    ).json()["id"]
    path = "/api/drive/uploads/" + key
    stage = drive_uploads.stage(key)
    outside = tmp_path / "outside"
    outside.write_bytes(b"original")
    stage.symlink_to(outside)
    rust = request.getfixturevalue("rust_server")
    assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").status_code == 503
    assert outside.read_bytes() == b"original"
    stage.unlink()
    assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").status_code == 200
    stage.unlink()
    assert rust.put(path, headers=auth(owner), params={"offset": 3}, content=b"two").status_code == 409
    assert rust.get(path, headers=auth(owner)).json()["offset"] == 3


@pytest.mark.parametrize("kind", ["browser", "mobile", "bridge"])
@pytest.mark.parametrize("destination", ["local", "filesystem", "s3"], indirect=True)
def test_native_resumable_publication_and_uncertain_retry(resume, request, kind):
    owner, _, target = resume
    client, headers, base, _ = transport(kind, owner)
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'", (target["id"],))
        db.execute("UPDATE storage_targets SET encryption_enabled=true WHERE id=%s", (target["id"],))
    rust = request.getfixturevalue("rust_server")
    payload = b"Resumable original bytes"
    body = {
        "name": "Native ä.txt",
        "size": len(payload),
        "mime": "text/plain",
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    intent = str(uuid4())
    begun = rust.post(base + intent, headers=headers, json=body)
    assert begun.status_code == 200, begun.text
    assert begun.json() == client.post(base + intent, json=body).json()
    key = begun.json()["id"]
    path = base + key
    assert rust.post(base + intent, headers=headers, json={**body, "name": "Changed.txt"}).status_code == 409
    assert rust.post(path + "/finish", headers=headers).status_code == 409
    assert rust.put(path, headers=headers, params={"offset": 0}, content=payload[:4]).status_code == 200
    assert client.put(path, params={"offset": 4}, content=payload[4:]).status_code == 200
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (key,))
        assert rust.post(path + "/finish", headers=headers).status_code == 409
    saved = rust.post(path + "/finish", headers=headers, timeout=15)
    assert saved.status_code == 200, saved.text
    assert saved.json() == client.post(path + "/finish").json()
    assert not drive_uploads.stage(key).exists()
    # A completed reply and stage update can be lost in the old publisher.
    with connection() as db:
        db.execute("UPDATE drive_uploads SET completed=false WHERE id=%s", (key,))
    assert rust.post(path + "/finish", headers=headers).json() == saved.json()
    assert rust.post(base + intent, headers=headers, json=body).json()["completed"]
    content_path = ("/bridge/drive/files/" if kind == "bridge" else "/api/files/") + key + "/content"
    assert client.get(content_path).content == payload
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files WHERE id=%s", (key,)).fetchone()["n"] == 1
        assert (
            db.execute(
                "SELECT count(*) n FROM events WHERE kind='file.created' AND payload->>'id'=%s", (key,)
            ).fetchone()["n"]
            == 1
        )


def test_native_begin_reserves_quota_cleans_orphans_and_keeps_active_transfers(resume, request, monkeypatch):
    owner, _, _ = resume
    client, device = paired(owner, ["drive"])
    native = "/bridge/drive/uploads/"
    body = {"name": "queued.txt", "size": 4, "sha256": "0" * 64}
    revoked = client.post(native + str(uuid4()), json=body).json()["id"]
    active = owner.post("/api/drive/uploads/" + str(uuid4()), json={**body, "name": "active.txt"}).json()[
        "id"
    ]
    drive_uploads.stage(revoked).write_bytes(b"pending")
    drive_uploads.stage(active).write_bytes(b"own")
    orphan = drive_uploads.stage(uuid4())
    orphan.write_bytes(b"orphan")
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    monkeypatch.setenv("LUMEN_USER_QUOTA_BYTES", "8")
    rust = request.getfixturevalue("rust_server")
    headers = auth(owner)
    base = "/api/drive/uploads/"
    response = rust.post(base + str(uuid4()), headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert not orphan.exists() and not drive_uploads.stage(revoked).exists()
    assert drive_uploads.stage(active).read_bytes() == b"own"
    assert rust.post(base + str(uuid4()), headers=headers, json=body).status_code == 413
    assert rust.delete(base + response.json()["id"], headers=headers).status_code == 200
    assert rust.post(base + str(uuid4()), headers=headers, json=body).status_code == 200
    with connection() as db:
        assert not db.execute("SELECT 1 FROM drive_uploads WHERE id=%s", (revoked,)).fetchone()
        assert db.execute("SELECT count(*) n FROM drive_uploads WHERE NOT completed").fetchone()["n"] == 2


def test_native_finish_rejects_changed_bytes_and_completes_empty_file(resume, request):
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    headers = auth(owner)
    base = "/api/drive/uploads/"
    body = {"name": "Bad.txt", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()}
    key = rust.post(base + str(uuid4()), headers=headers, json=body).json()["id"]
    assert rust.put(base + key, headers=headers, params={"offset": 0}, content=b"bad").status_code == 200
    assert rust.post(base + key + "/finish", headers=headers).status_code == 409
    assert drive_uploads.stage(key).read_bytes() == b"bad"
    with connection() as db:
        assert not db.execute("SELECT 1 FROM files WHERE id=%s", (key,)).fetchone()
    body = {"name": "Empty.txt", "size": 0, "sha256": hashlib.sha256(b"").hexdigest()}
    key = rust.post(base + str(uuid4()), headers=headers, json=body).json()["id"]
    response = rust.post(base + key + "/finish", headers=headers)
    assert response.status_code == 200, response.text
    assert owner.get("/api/files/" + key + "/content").content == b""


def test_native_begin_input_boundaries_and_replacement_revision(resume, request):
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    headers = auth(owner)
    base = "/api/drive/uploads/"
    body = {"name": "Version.txt", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()}
    for change in [
        {"name": "../escape"},
        {"name": "  "},
        {"size": -1},
        {"sha256": "x" * 64},
        {"mime": "text/plain; x=1"},
        {"folder": "invalid"},
        {"extra": True},
        {"replaces": str(uuid4())},
    ]:
        response = rust.post(base + str(uuid4()), headers=headers, json={**body, **change})
        assert response.status_code == 422, response.text
    assert (
        rust.post(base + str(uuid4()), headers=headers, json={**body, "workspace": None}).status_code == 410
    )
    assert (
        rust.post(
            base + str(uuid4()), headers={**headers, "Origin": "http://wrong.invalid"}, json=body
        ).status_code
        == 403
    )
    created = rust.post(base + str(uuid4()), headers=headers, json=body).json()
    key = created["id"]
    assert rust.put(base + key, headers=headers, params={"offset": 0}, content=b"one").status_code == 200
    first = rust.post(base + key + "/finish", headers=headers).json()
    replacement = {**body, "replaces": key, "revision": 99}
    assert rust.post(base + str(uuid4()), headers=headers, json=replacement).status_code == 409
    replacement["revision"] = first["revision"]
    other = rust.post(base + str(uuid4()), headers=headers, json=replacement).json()["id"]
    assert rust.put(base + other, headers=headers, params={"offset": 0}, content=b"one").status_code == 200
    saved = rust.post(base + other + "/finish", headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["family"] == key and saved.json()["version"] == 2
    assert rust.post(base + other + "/finish", headers=headers).json() == saved.json()
    assert owner.post(base + other + "/finish").json() == saved.json()
    with connection() as db:
        db.execute("UPDATE files SET revision=revision+1 WHERE id=%s", (key,))
    assert rust.get(base + other, headers=headers).status_code == 409


@pytest.mark.parametrize("change", ["bytes", "metadata"])
def test_historical_mobile_approval_does_not_hide_changed_file(old_upload, request, change):
    import os
    from pathlib import Path

    c = old_upload
    complete(c)
    assert approve(c, preview(c)).status_code == 200
    headers = {**auth(c["mobile"]), "X-Lumen-Upload-Approval": c["mobile"].headers["X-Lumen-Upload-Approval"]}
    rust = request.getfixturevalue("rust_server")
    path = "/api/drive/uploads/" + str(c["key"])
    assert rust.get(path, headers=headers).status_code == 200
    if change == "bytes":
        path_on_disk = Path(os.environ["LUMEN_DATA"]) / "files" / str(c["key"])
        with path_on_disk.open("r+b") as stream:
            first = stream.read(1)
            stream.seek(0)
            stream.write(bytes([first[0] ^ 1]))
    else:
        with connection() as db:
            db.execute("UPDATE files SET mime='text/html' WHERE id=%s", (c["key"],))
    assert rust.get(path, headers=headers).status_code in (409, 503)
    assert rust.post(path + "/finish", headers=headers).status_code in (409, 503)


@pytest.mark.parametrize("destination", ["s3"], indirect=True)
@pytest.mark.parametrize("staged", [False, True])
def test_project_revocation_is_fenced_until_native_publication(resume, request, monkeypatch, staged):
    import concurrent.futures
    import threading
    import psycopg
    from moto.s3.responses import S3Response
    from photo_fixtures import shared_library, project_folder, set_role
    from test_rust_upload import send

    owner, _, target = resume
    recipient, user = account()
    scope = shared_library(owner, user, role="editor")
    folder = project_folder(owner, scope, "Uploads")
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'", (target["id"],))
    rust = request.getfixturevalue("rust_server")
    arrived, release = threading.Event(), threading.Event()
    original = S3Response._key_response_put

    def delayed(self, query, key_name):
        arrived.set()
        assert release.wait(8)
        return original(self, query, key_name)

    monkeypatch.setattr(S3Response, "_key_response_put", delayed)
    path = None
    if staged:
        body = {
            "name": "Project.txt",
            "size": 3,
            "sha256": hashlib.sha256(b"one").hexdigest(),
            "folder": folder["id"],
        }
        begun = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(recipient), json=body)
        assert begun.status_code == 200, begun.text
        path = "/api/drive/uploads/" + begun.json()["id"]
        assert (
            rust.put(path, headers=auth(recipient), params={"offset": 0}, content=b"one").status_code == 200
        )
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            lambda: (
                rust.post(path + "/finish", headers=auth(recipient), timeout=15)
                if staged
                else send(rust, recipient, name="Project.txt", data=b"one", fields={"folder": folder["id"]})
            )
        )
        try:
            assert arrived.wait(5)
            with pytest.raises(psycopg.errors.LockNotAvailable), connection() as db:
                db.execute("SET LOCAL lock_timeout='150ms'")
                db.execute(
                    "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
                    (scope.project_id, user["id"]),
                )
            release.set()
            saved = future.result(timeout=8)
            assert saved.status_code == 200, saved.text
        finally:
            release.set()
    set_role(owner, scope, user, "reader")
    if staged:
        denied = recipient.post(path + "/finish").status_code
        assert denied in (403, 404)
        assert rust.post(path + "/finish", headers=auth(recipient)).status_code == denied
    else:
        assert (
            send(rust, recipient, name="Denied.txt", data=b"one", fields={"folder": folder["id"]}).status_code
            == 403
        )
    assert owner.get("/api/files/" + saved.json()["id"] + "/content").content == b"one"


@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize("scope_free", [False, True])
def test_native_mobile_review_and_adopt_match_python_receipts(old_upload, request, completed, scope_free):
    c = old_upload
    client = c["mobile"]
    if completed:
        complete(c)
    if scope_free:
        with connection() as db:
            db.execute("UPDATE drive_uploads SET metadata=metadata-'workspace' WHERE id=%s", (c["key"],))
    rust = request.getfixturevalue("rust_server")
    headers = auth(client)
    base = "/api/drive/uploads/" + str(c["request"])
    expected = preview(c)
    actual = rust.post(base + "/review", headers=headers, json=c["expected"])
    assert actual.status_code == 200, actual.text
    assert actual.json() == expected
    assert actual.headers["cache-control"] == "no-store"
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM drive_binding_receipts WHERE user_id=%s", (c["user"]["id"],)
        ).fetchone()
    approved = rust.post(
        base + "/adopt",
        headers=headers,
        json={"expected": c["expected"], "fingerprint": expected["fingerprint"]},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json() == expected
    # Both directions: Python confirms the native receipt, then native resumes it.
    assert approve(c, expected).json() == expected
    headers["X-Lumen-Upload-Approval"] = expected["fingerprint"]
    path = "/api/drive/uploads/" + str(c["key"])
    assert rust.get(path, headers=headers).status_code == 200
    if not completed:
        assert (
            rust.put(path, headers=headers, params={"offset": 4}, content=c["payload"][4:]).status_code == 200
        )
    assert rust.post(path + "/finish", headers=headers).status_code == 200
    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM drive_binding_receipts WHERE user_id=%s", (c["user"]["id"],)
            ).fetchone()["n"]
            == 1
        )
        meta = db.execute("SELECT metadata FROM drive_uploads WHERE id=%s", (c["key"],)).fetchone()[
            "metadata"
        ]
        original = {k: v for k, v in c["metadata"].items() if not (scope_free and k == "workspace")}
        assert meta == original


@pytest.mark.parametrize("change", ["offset", "metadata", "grant", "session", "fingerprint"])
def test_native_mobile_confirmation_rejects_changed_preview(old_upload, request, change):
    c = old_upload
    client = c["mobile"]
    rust = request.getfixturevalue("rust_server")
    headers = auth(client)
    base = "/api/drive/uploads/" + str(c["request"])
    result = rust.post(base + "/review", headers=headers, json=c["expected"])
    assert result.status_code == 200, result.text
    view = result.json()
    with connection() as db:
        if change == "offset":
            db.execute("UPDATE drive_uploads SET received=received+1 WHERE id=%s", (c["key"],))
        elif change == "metadata":
            db.execute(
                "UPDATE drive_uploads SET metadata=jsonb_set(metadata,'{name}','\"Changed.txt\"') WHERE id=%s",
                (c["key"],),
            )
        elif change == "grant":
            db.execute(
                "UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s", (c["device"],)
            )
        elif change == "session":
            db.execute(
                "UPDATE sessions SET expires=now()-interval '1 hour' WHERE csrf=%s",
                (client.headers["X-Lumen-CSRF"],),
            )
        else:
            view["fingerprint"] = "0" * 64
    response = rust.post(
        base + "/adopt", headers=headers, json={"expected": c["expected"], "fingerprint": view["fingerprint"]}
    )
    assert response.status_code in (401, 403, 409), response.text
    assert drive_uploads.stage(c["key"]).read_bytes() == c["payload"][:4]
    with connection() as db:
        assert not db.execute(
            "SELECT 1 FROM drive_binding_receipts WHERE user_id=%s", (c["user"]["id"],)
        ).fetchone()


def test_native_mobile_review_is_mobile_only_and_locks_original_intent(old_upload, request):
    c = old_upload
    rust = request.getfixturevalue("rust_server")
    headers = auth(c["mobile"])
    base = "/api/drive/uploads/" + str(c["request"])
    assert rust.post(base + "/review", headers=auth(c["owner"]), json=c["expected"]).status_code == 403
    other, _, client, device = paired_mobile()
    path = "/api/devices/" + device + "/data-access"
    other.put(
        path, json={"areas": ["drive"], "revision": other.get(path).json()["revision"]}
    ).raise_for_status()
    assert rust.post(base + "/review", headers=auth(client), json=c["expected"]).status_code == 409
    with connection() as db:
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,1))",
            (f"drive-request:{c['user']['id']}:{c['request']}",),
        )
        assert rust.post(base + "/review", headers=headers, json=c["expected"]).status_code == 409
    assert (
        rust.post(base + "/review", headers=headers, json={**c["expected"], "unknown": True}).status_code
        == 422
    )
    assert (
        rust.post(
            base + "/adopt", headers=headers, json={"expected": c["expected"], "fingerprint": "no"}
        ).status_code
        == 422
    )


def test_native_mobile_adopt_validates_existing_receipt_even_for_current_stage(upload_mobile, request):
    from uuid import UUID, uuid5
    from psycopg.types.json import Jsonb

    _, user, client, device = upload_mobile
    intent = uuid4()
    base = "/api/drive/uploads/" + str(intent)
    expected = {
        "name": "Grüezi 🪶.txt",
        "size": 0,
        "sha256": hashlib.sha256(b"").hexdigest(),
        "mime": "text/plain",
    }
    started = client.post(base, json=expected)
    started.raise_for_status()
    rust = request.getfixturevalue("rust_server")
    headers = auth(client)
    preview = rust.post(base + "/review", headers=headers, json=expected)
    assert preview.status_code == 200, preview.text
    assert preview.json() == client.post(base + "/review", json=expected).json()
    fingerprint = preview.json()["fingerprint"]
    key = uuid5(UUID(started.json()["id"]), fingerprint)
    with connection() as db:
        db.execute(
            "INSERT INTO drive_binding_receipts(id,user_id,device_id,fingerprint,request,result) VALUES(%s,%s,%s,%s,%s,%s)",
            (
                key,
                user["id"],
                device,
                fingerprint,
                Jsonb({}),
                Jsonb({"mobile_resume": {"id": started.json()["id"], "proof": "different"}}),
            ),
        )
    body = {"expected": expected, "fingerprint": fingerprint}
    assert rust.post(base + "/adopt", headers=headers, json=body).status_code == 409
    with connection() as db:
        db.execute("DELETE FROM drive_binding_receipts WHERE id=%s", (key,))
    confirmed = rust.post(base + "/adopt", headers=headers, json=body)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json() == client.post(base + "/adopt", json=body).json()
