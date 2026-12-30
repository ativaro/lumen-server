"""Cross-runtime resumable transfer contracts using synthetic actors and storage only."""

import hashlib
import os
import shutil
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest

from psycopg.types.json import Jsonb

from database import DataOwner
from database import connection
from test_auth import account
from test_project_sync import paired
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_mobile_scopes import mobile_storage as mobile_storage
from test_mobile_drive_uploads import upload_mobile as upload_mobile
from test_drive_uploads import stage as upload_stage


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
        upload_stage(key).write_bytes(b"left after commit")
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
    assert not upload_stage(key).exists()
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
    stage = upload_stage(key)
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
    root = upload_stage(key).parent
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
    upload_stage(key).write_bytes(b"x")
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
        assert not upload_stage(key).exists()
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
        assert upload_stage(key).read_bytes() == b"badbad"
        assert owner.get(path).json()["offset"] == 0
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER test_receive_fault ON drive_uploads")
            db.execute("DROP FUNCTION test_receive_fail()")
    assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").status_code == 200
    assert upload_stage(key).read_bytes() == b"one"
    assert owner.put(path, params={"offset": 3}, content=b"two").status_code == 200
    assert owner.post(path + "/finish").status_code == 200


def test_chunk_budget_and_stranger(resume, request, monkeypatch):
    owner, _, _ = resume
    key = owner.post(
        "/api/drive/uploads/" + str(uuid4()), json={"name": "Bounds.txt", "size": 6, "sha256": "0" * 64}
    ).json()["id"]
    path = "/api/drive/uploads/" + key
    rust = request.getfixturevalue("rust_server")
    rust.rust_env["LUMEN_DRIVE_STAGE_BUDGET_BYTES"] = "5"
    rust.rust_restart()
    stranger = account()[0]
    assert rust.put(path, headers=auth(stranger), params={"offset": 0}, content=b"one").status_code == 404
    assert rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").status_code == 507
    assert not upload_stage(key).exists()
    # Waiting does not help a file that is larger than the set limit on its own: it says so.
    alone = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(owner),
                      json={"name": "Alone.txt", "size": 6, "sha256": "0" * 64})
    assert alone.status_code == 507 and "größer" in alone.json()["detail"], alone.text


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
    stage = upload_stage(key)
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
    assert not upload_stage(key).exists()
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
    upload_stage(revoked).write_bytes(b"pending")
    upload_stage(active).write_bytes(b"own")
    orphan = upload_stage(uuid4())
    orphan.write_bytes(b"orphan")
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    rust = request.getfixturevalue("rust_server")
    rust.rust_env["LUMEN_USER_QUOTA_BYTES"] = "8"
    rust.rust_restart()
    headers = auth(owner)
    base = "/api/drive/uploads/"
    response = rust.post(base + str(uuid4()), headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert not orphan.exists() and not upload_stage(revoked).exists()
    assert upload_stage(active).read_bytes() == b"own"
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
    assert upload_stage(key).read_bytes() == b"bad"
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


@pytest.mark.parametrize("destination", [pytest.param("s3-in-process", id="s3")], indirect=True)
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


RETIRED = "Diese ältere Übertragung kann nicht fortgesetzt werden. Bitte die Datei erneut hochladen."


@pytest.mark.parametrize("kind", ["mobile", "bridge"])
@pytest.mark.parametrize("completed", [False, True])
def test_transfer_keyed_to_a_pre_cutover_owner_is_not_resumed(resume, request, kind, completed):
    owner_client, _, _ = resume
    client, headers, base, device = transport(kind, owner_client)
    rust = request.getfixturevalue("rust_server")
    with connection() as db:
        row = db.execute("SELECT user_id FROM devices WHERE id=%s", (device,)).fetchone()
    owner = row["user_id"]
    principal = owner if kind == "mobile" else UUID(str(device))
    intent, payload = uuid4(), b"pre-cutover bytes"
    key = uuid5(principal, str(uuid4()) + ":" + str(intent))
    metadata = dict(name="old.txt", size=len(payload), sha256=hashlib.sha256(payload).hexdigest(), mime="text/plain",
                    folder=None, replaces=None, revision=None, request_id=str(intent))
    with connection() as db:
        db.execute(
            "INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,completed,metadata)"
            " VALUES(%s,%s,%s,%s,%s,2,%s,%s)",
            (key, owner, principal, DataOwner(owner), len(payload), completed, Jsonb(metadata)),
        )
    upload_stage(key).write_bytes(payload[:2])
    path = base + str(key)
    begin = {k: metadata[k] for k in ("name", "size", "sha256", "mime")}
    for response in (
        rust.get(path, headers=headers),
        rust.put(path, headers=headers, params={"offset": 2}, content=payload[2:]),
        rust.post(path + "/finish", headers=headers),
        rust.post(base + str(intent), headers=headers, json=begin),
    ):
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == RETIRED
    assert client.get(path).json() == {"detail": RETIRED}
    with connection() as db:
        assert db.execute("SELECT received,completed FROM drive_uploads WHERE id=%s", (key,)).fetchone() == dict(
            received=2, completed=completed
        )
        assert db.execute("SELECT count(*) n FROM files WHERE id=%s", (key,)).fetchone()["n"] == 0
    # A completed transfer's stage is reclaimed by the ordinary reconciliation.
    assert completed or upload_stage(key).read_bytes() == payload[:2]
    cancelled = rust.delete(path, headers=headers)
    assert cancelled.status_code == 200, cancelled.text


def test_retired_drive_migration_routes_are_absent(resume, request):
    rust = request.getfixturevalue("rust_server")
    owner, _, _ = resume
    native, _ = paired(owner, ["drive"])
    identity = str(uuid4())
    for method, path in (
        ("POST", "/bridge/drive/migrations/preview"),
        ("POST", "/bridge/drive/migrations/uploads/" + identity + "/resume"),
        ("GET", "/bridge/drive/migrations/" + identity),
        ("POST", "/bridge/drive/migrations/" + identity),
        ("DELETE", "/bridge/drive/migrations/" + identity),
    ):
        assert rust.request(method, path, headers=dict(native.headers), json={}).status_code in (404, 405)
    for action in ("review", "adopt"):
        path = "/api/drive/uploads/" + identity + "/" + action
        assert rust.post(path, headers=auth(owner), json={}).status_code in (404, 405)


def test_one_file_over_ten_gibibytes_may_be_transferred(resume, request):
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    size = (10 << 30) + 1
    # Stage and destination share one disk here: finishing needs the file there twice.
    if shutil.disk_usage(os.environ["LUMEN_DATA"]).free < 2 * size + (1 << 30):
        pytest.skip("needs 21 GiB free where the server keeps its data")
    body = {"name": "Large.bin", "size": size, "sha256": "0" * 64}

    def begin():
        return rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(owner), json=body)

    begun = begin()
    assert begun.status_code == 200, begun.text
    rust.delete("/api/drive/uploads/" + begun.json()["id"], headers=auth(owner)).raise_for_status()
    # The deployment passes the setting along, empty while nobody set it.
    rust.rust_env["LUMEN_DRIVE_STAGE_BUDGET_BYTES"] = ""
    rust.rust_restart()
    again = begin()
    assert again.status_code == 200, again.text


def test_publishing_a_transfer_has_no_deadline_of_the_database(resume, request):
    """A large file is read and written while the transaction waits; no timer of the database ends it."""
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    begun = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(owner),
                      json={"name": "Slow.txt", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()})
    path = "/api/drive/uploads/" + begun.json()["id"]
    rust.put(path, headers=auth(owner), params={"offset": 0}, content=b"one").raise_for_status()
    with connection() as db:
        db.execute("CREATE TABLE test_deadline(value text)")
        db.execute("CREATE FUNCTION test_deadline() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$ BEGIN "
                   "INSERT INTO test_deadline VALUES(current_setting('idle_in_transaction_session_timeout'));"
                   "RETURN NEW; END $$")
        db.execute("CREATE TRIGGER test_deadline AFTER INSERT ON files FOR EACH ROW EXECUTE FUNCTION test_deadline()")
    saved = rust.post(path + "/finish", headers=auth(owner))
    assert saved.status_code == 200, saved.text
    with connection() as db:
        assert db.execute("SELECT value FROM test_deadline").fetchall() == [{"value": "0"}]



@pytest.mark.parametrize("keeps", ["transfers", "destination"])
def test_a_file_that_fits_once_but_not_twice_is_refused_at_the_start(resume, request, keeps):
    """Finishing writes the file a second time; where that cannot be, it would be sent for nothing and lie there."""
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    GiB = 1 << 30
    free = shutil.disk_usage(os.environ["LUMEN_DATA"]).free
    if free < 12 * GiB:
        pytest.skip("needs 12 GiB free where the server keeps its data")
    # 11 GiB are left beside what stays free, whichever of the two reserves says so.
    if keeps == "transfers":
        rust.rust_env["LUMEN_DRIVE_STAGE_RESERVE_BYTES"] = str(free - 11 * GiB)
    else:
        with connection() as db:
            db.execute("UPDATE storage_targets SET reserve_bytes=%s WHERE id='local-data'", (free - 11 * GiB,))
    # A set limit counts what is being transferred, not the second copy.
    rust.rust_env["LUMEN_DRIVE_STAGE_BUDGET_BYTES"] = str(8 * GiB)
    rust.rust_restart()

    def refused_or_begun(size):
        response = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(owner),
                             json={"name": "Twice.bin", "size": size, "sha256": "0" * 64})
        if response.status_code == 507:
            assert "zu wenig Speicherplatz" in response.json()["detail"], response.text
        return response.status_code

    assert refused_or_begun(6 * GiB) == 507
    assert refused_or_begun(5 * GiB) == 200
    # Another one that fits twice begins all the same: a large one that is open or being finished holds nobody else up.
    assert refused_or_begun(2 * GiB) == 200


def received(rust, client, data=b"one"):
    """A transfer that has all its bytes and waits to be finished."""
    begun = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(client),
                      json={"name": uuid4().hex + ".txt", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    assert begun.status_code == 200, begun.text
    path = "/api/drive/uploads/" + begun.json()["id"]
    rust.put(path, headers=auth(client), params={"offset": 0}, content=data).raise_for_status()
    return path


@pytest.mark.parametrize("encrypted", [False, True])
def test_the_disk_is_free_for_others_while_a_file_is_written_to_its_place(resume, request, encrypted):
    """The room is taken at once, then the writer gives up its turn: the copy of a large file takes minutes."""
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    size = 256 << 20
    with connection() as db:
        db.execute("UPDATE storage_targets SET encryption_enabled=%s WHERE id='local-data'", (encrypted,))
    digest = hashlib.sha256()
    for _ in range(size >> 20):
        digest.update(bytes(1 << 20))
    begun = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(owner),
                      json={"name": "Large.bin", "size": size, "sha256": digest.hexdigest()})
    assert begun.status_code == 200, begun.text
    key = begun.json()["id"]
    # All of it has arrived: a sparse file of zeros stands for the parts.
    with upload_stage(key).open("wb") as stage:
        stage.truncate(size)
    with connection() as db:
        db.execute("UPDATE drive_uploads SET received=size WHERE id=%s", (key,))
    data = Path(os.environ["LUMEN_DATA"])
    resource = "filesystem:" + str(data.stat().st_dev)
    free, taken = False, []
    with ThreadPoolExecutor(1) as pool:
        finishing = pool.submit(rust.post, "/api/drive/uploads/" + key + "/finish", headers=auth(owner), timeout=120)
        while not finishing.done():
            if not free:
                with connection() as db:
                    # Reserved first: before that the turn is free because nobody has asked for it yet.
                    free = bool(db.execute("SELECT 1 FROM storage_objects WHERE key=%s", (key,)).fetchone()) and db.execute(
                        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok", (resource,)).fetchone()["ok"]
            if free:
                for written in (data / "files").glob(".upload-*"):
                    try:
                        taken.append(written.stat().st_blocks * 512)
                    except FileNotFoundError:
                        pass
            time.sleep(0.002)
        saved = finishing.result()
    assert saved.status_code == 200, saved.text
    assert taken, "another writer had to wait until the file was written"
    assert min(taken) >= size, "its room stays taken while it is written"


def test_finishing_leaves_the_places_for_parts_to_the_others(resume, request):
    """Finishing a large file takes minutes; two of them must not hold both places every part is taken in."""
    rust = request.getfixturevalue("rust_server")
    people = [account() for _ in range(3)]
    paths = [received(rust, client) for client, _ in people[:2]]
    third = people[2][0]
    begun = rust.post("/api/drive/uploads/" + str(uuid4()), headers=auth(third),
                      json={"name": "Third.txt", "size": 3, "sha256": hashlib.sha256(b"one").hexdigest()})
    path = "/api/drive/uploads/" + begun.json()["id"]
    with ThreadPoolExecutor(2) as pool:
        with connection() as db:
            # Holds both finishes where they are: each waits for its owner's turn.
            for _, user in people[:2]:
                db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(user["id"]),))
            finishing = [pool.submit(rust.post, waiting + "/finish", headers=auth(client), timeout=30)
                         for waiting, (client, _) in zip(paths, people)]
            time.sleep(1)
            started = time.monotonic()
            part = rust.put(path, headers=auth(third), params={"offset": 0}, content=b"one")
            waited = time.monotonic() - started
        assert part.status_code == 200 and waited < 3, (waited, part.text)
        assert [done.result().status_code for done in finishing] == [200, 200]


def test_a_slow_line_holds_up_no_other_upload(resume, request):
    """Photos sends three parts at once. On a slow line each takes many seconds, and nobody else may wait for them."""
    owner, _, _ = resume
    rust = request.getfixturevalue("rust_server")
    base, data = "/api/drive/uploads/", b"slow line " * 6400

    def begin(person):
        body = {"name": f"{uuid4()}.bin", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        begun = rust.post(base + str(uuid4()), json=body, headers=auth(person), timeout=4)
        assert begun.status_code == 200, begun.text
        return base + begun.json()["id"]

    slow = [begin(owner) for _ in range(3)]
    lines = []
    try:
        for path in slow:
            line = socket.create_connection((rust.base_url.host, rust.base_url.port), timeout=10)
            lines.append(line)
            head = {"Host": "localhost", "Content-Length": len(data), "Connection": "close", **auth(owner)}
            wire = f"PUT {path}?offset=0 HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in head.items())
            line.sendall(wire.encode() + b"\r\n" + data[:1])
        time.sleep(1)  # All three are on their way in.
        other = account()[0]
        path = begin(other)
        assert rust.put(path, params={"offset": 0}, content=data, headers=auth(other), timeout=4).status_code == 200
        assert rust.post(path + "/finish", headers=auth(other), timeout=8).status_code == 200
        # And both places of an ordinary save are free (Lumen's own saves are refused when they are not).
        assert rust.post("/api/files", json={}, headers=auth(other), timeout=2).status_code == 422
        for line in lines:
            line.sendall(data[1:])
        for line, path in zip(lines, slow):
            assert line.recv(4096).startswith(b"HTTP/1.1 200")
            assert rust.post(path + "/finish", headers=auth(owner), timeout=8).status_code == 200
    finally:
        for line in lines:
            line.close()
