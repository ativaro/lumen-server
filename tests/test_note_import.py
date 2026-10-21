"""One immutable native note export, against real device auth, PostgreSQL and storage."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account
from test_project_sync import paired


@pytest.fixture
def imported_note(isolated_database, tmp_path, monkeypatch):
    owner, user = account()
    native, device = paired(owner, ["notes"])
    # Real separate filesystem, not a bypass of the dedicated-storage guard.
    local = Path(os.environ["LUMEN_NOTE_IMPORT_LOCAL"]) / uuid4().hex
    local.mkdir()
    monkeypatch.setenv("LUMEN_DATA", str(local))
    root = tmp_path / "external"
    root.mkdir()
    (root / ".lumen-storage").write_text("note-import-fixture")
    monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({"notes": {"path": str(root), "marker": "note-import-fixture"}}))
    monkeypatch.setenv("LUMEN_EXTERNAL_CONTENT_ONLY", "true")
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    target = owner.post("/api/storage/targets", json={"name": "Notes fixture", "kind": "filesystem", "root": "notes"})
    assert target.status_code == 200, target.text
    chosen = owner.put("/api/storage/classes/app_data", json={"target_id": target.json()["id"]})
    assert chosen.status_code == 200, chosen.text
    identity = str(uuid4())
    current = b'<!-- lumen: {"source":"synthetic"} -->\r\n# Current\r\n\r\nNew text\r\n'
    previous = b"\xef\xbb\xbf# Previous\r\n\r\nOld text\r\n"
    attachment = b"synthetic attachment"
    blobs = {hashlib.sha256(raw).hexdigest(): raw for raw in (current, previous, attachment)}
    checksums = [hashlib.sha256(raw).hexdigest() for raw in (current, previous, attachment)]
    body = dict(source_id=str(uuid4()), original_sha256=checksums[0],
                note=dict(revision=0, title="Current", body="New text", path="Private/Current.md",
                          assets=[dict(path="attachments/" + checksums[2] + ".bin", sha256=checksums[2])]),
                history=[dict(id=uuid4().hex, title="Previous.md", data='{"created":1700000000}',
                              archived=True, updated=1700000001.25, sha256=checksums[1])],
                source_assets=[dict(path="attachments/original.bin", sha256=checksums[2])])
    for checksum, raw in blobs.items():
        uploaded = native.post("/bridge/notes/assets/" + checksum, content=raw)
        assert uploaded.status_code == 200, uploaded.text
    yield owner, user, native, device, identity, body, blobs, root
    assert list(local.iterdir()) == [], "No note import payload may fall back to the control disk."
    local.rmdir()


def test_note_import_preserves_history_and_replay_after_later_edit(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    route = "/bridge/notes/" + identity + "/import"
    result = native.post(route, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["manifest"] == body
    assert result.json()["note"]["revision"] == 1
    assert native.get(route).json()["manifest"] == body
    assert native.post(route, json=body).json()["note"]["revision"] == 1
    for checksum, raw in blobs.items():
        assert native.get("/bridge/notes/assets/" + checksum, params={"note": identity}).content == raw
    edited = owner.patch("/api/documents/" + identity, json=dict(revision=1, title="Edited", body="Server edit"))
    assert edited.status_code == 200, edited.text
    replay = native.post(route, json=body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["note"]["body"] == "Server edit"
    assert replay.json()["note"]["revision"] == 2
    assert replay.json()["manifest"] == body
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM note_imports").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM documents WHERE kind='note'").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM events WHERE kind='document.changed'").fetchone()["n"] == 2


def test_import_conflict_foreign_account_and_revoked_device(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    route = "/bridge/notes/" + identity + "/import"
    assert native.post(route, json=body).status_code == 200
    changed = {**body, "note": {**body["note"], "body": "Different intent"}}
    assert native.post(route, json=changed).status_code == 409
    other, _ = account()
    foreign, _ = paired(other, ["notes"])
    assert foreign.get(route).status_code == 404
    assert foreign.post(route, json=body).status_code == 409
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert native.get(route).status_code == 401
    assert native.post(route, json=body).status_code == 401


def test_import_rejects_missing_snapshot_existing_note_and_legacy_target(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    route = "/bridge/notes/" + identity + "/import"
    broken = {**body, "original_sha256": "0" * 64}
    assert native.post(route, json=broken).status_code == 409
    assert native.get("/bridge/notes/" + identity).status_code == 404
    assert native.post(route + "?workspace=" + str(user["workspace_id"]), json=body).status_code == 410
    existing = native.post("/bridge/notes/" + identity, json=body["note"])
    assert existing.status_code == 200, existing.text
    assert native.post(route, json=body).status_code == 409


def test_import_requires_explicit_live_storage_even_with_uploaded_blobs(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    root.rename(root.with_name("offline"))
    route = "/bridge/notes/" + identity + "/import"
    assert native.post(route, json=body).status_code == 503
    assert native.get("/bridge/notes/" + identity).status_code == 404


def test_import_rejects_duplicate_history_identity_and_nonfinite_time(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    route = "/bridge/notes/" + identity + "/import"
    duplicate = {**body, "history": body["history"] * 2}
    assert native.post(route, json=duplicate).status_code == 422
    invalid = {**body, "history": [{**body["history"][0], "updated": -1}]}
    assert native.post(route, json=invalid).status_code == 422
    invalid = {**body, "source_assets": [{**body["source_assets"][0], "path": "attachments/../private"}]}
    assert native.post(route, json=invalid).status_code == 422


def test_import_lost_response_and_concurrent_retries_create_one_note(imported_note):
    from concurrent.futures import ThreadPoolExecutor
    owner, user, native, device, identity, body, blobs, root = imported_note
    route = "/bridge/notes/" + identity + "/import"
    def send(_):
        client = TestClient(app, headers={"Authorization": native.headers["Authorization"]})
        return client.post(route, json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert all(r.json()["note"]["revision"] == 1 for r in results)
    assert native.get(route).json()["manifest"] == body
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM note_imports").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM documents WHERE kind='note'").fetchone()["n"] == 1


def test_import_rechecks_capability_during_source_io(imported_note, monkeypatch):
    from contextlib import contextmanager
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from server import note_import
    owner, user, native, device, identity, body, blobs, root = imported_note
    original = note_import.open_content
    entered, release = threading.Event(), threading.Event()
    @contextmanager
    def delayed(file_id):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        with original(file_id) as stream:
            yield stream
    monkeypatch.setattr(note_import, "open_content", delayed)
    route = "/bridge/notes/" + identity + "/import"
    def revoke():
        with connection() as db:
            db.execute("SET LOCAL lock_timeout='100ms'")
            db.execute("UPDATE devices SET capabilities='{}',permissions_revision=permissions_revision+1 WHERE id=%s", (device["id"],))
    with ThreadPoolExecutor(max_workers=2) as pool:
        transfer = pool.submit(native.post, route, json=body)
        try:
            assert entered.wait(5)
            from psycopg.errors import LockNotAvailable
            with pytest.raises(LockNotAvailable):
                pool.submit(revoke).result(timeout=3)
        finally:
            release.set()
        result = transfer.result(timeout=5)
    assert result.status_code == 200, result.text
    revoke()
    assert native.get(route).status_code == 403
    assert native.post(route, json=body).status_code == 403


def test_real_native_export_to_server_history_attachment_and_retry(imported_note, tmp_path, monkeypatch):
    source = Path(os.environ["LUMEN_NOTE_MIGRATION_SOURCE"])
    monkeypatch.syspath_prepend(str(source))
    from notes_migration import build_intent, transfer
    owner, user, native, device, identity, body, blobs, root = imported_note
    note = tmp_path / "Synthetic.md"
    raw = ('\ufeff<!-- lumen: {"note_id":"' + identity + '", "created":1700000000} -->\r\n'
           '# Synthetic\r\n\r\n[file](attachments/original.bin)\r\n').encode()
    old = b'\xef\xbb\xbf# Original\r\n[older](attachments/history.bin)\r\n'
    note.write_bytes(raw)
    before = note.stat()
    history = [dict(id="old-original", title="Synthetic.md", data=' {"created":1700000001} ',
                    archived=True, updated=1700000002.5, raw=old)]
    intent = build_intent(note, source_id=str(uuid4()), note_id=identity, history=history,
                          attachments={Path("attachments/original.bin"): b"current attachment",
                                       Path("attachments/history.bin"): b"historical attachment"})
    def request(method, path, payload=None):
        result = native.request(method, path, json=payload) if payload is not None else native.request(method, path)
        result.raise_for_status()
        return result.json()
    def upload(path, content):
        result = native.post(path, content=content)
        result.raise_for_status()
        return result.json()
    first = transfer(intent, request, upload)
    repeated = transfer(intent, request, upload)
    assert first == repeated
    assert repeated["note"]["revision"] == 1
    assert repeated["manifest"] == intent["manifest"]
    assert repeated["manifest"]["history"][0]["updated"] == history[0]["updated"]
    assert len(repeated["manifest"]["source_assets"]) == 2
    for checksum, content in intent["blobs"].items():
        downloaded = native.get("/bridge/notes/assets/" + checksum, params={"note": identity})
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == content
    assert note.read_bytes() == raw
    assert note.stat().st_mtime_ns == before.st_mtime_ns
    updated = owner.patch("/api/documents/" + identity, json=dict(revision=1, title="Server", body="Keep server edit"))
    assert updated.status_code == 200, updated.text
    assert transfer(intent, request, upload)["note"]["body"] == "Keep server edit"


def test_import_tampered_snapshot_never_creates_note(imported_note):
    from server.storage import RawObjects, target
    from uuid import uuid5
    owner, user, native, device, identity, body, blobs, root = imported_note
    file_id = uuid5(user["workspace_id"], "note-asset:" + body["history"][0]["sha256"])
    with connection() as db:
        row = db.execute("SELECT * FROM files WHERE id=%s", (file_id,)).fetchone()
    objects = RawObjects(target(row["storage_target"]))
    # Simulate on-disk corruption; the normal writer correctly forbids an overwrite.
    stored = root / str(row["storage_target"]) / objects.key(str(file_id))
    stored.write_bytes(b"changed bytes")
    route = "/bridge/notes/" + identity + "/import"
    assert native.post(route, json=body).status_code == 409
    assert native.get("/bridge/notes/" + identity).status_code == 404


def test_import_bounds_unicode_manifest_before_publication(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    route = "/bridge/notes/" + identity + "/import"
    oversized = {**body, "history": [{**body["history"][0], "id": str(index), "data": "😀" * 8192}
                                     for index in range(100)]}
    with connection(user["id"]) as db:
        before = db.execute("SELECT count(*) n FROM files").fetchone()["n"]
    result = native.post(route, json=oversized)
    assert result.status_code == 413, result.text
    assert native.get("/bridge/notes/" + identity).status_code == 404
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM files").fetchone()["n"] == before
        assert db.execute("SELECT count(*) n FROM note_imports").fetchone()["n"] == 0


def test_import_unconfigured_destination_keeps_control_plane_and_originals(imported_note):
    owner, user, native, device, identity, body, blobs, root = imported_note
    with connection() as db:
        db.execute("DELETE FROM storage_classes WHERE name='app_data'")
        before = db.execute("SELECT count(*) n FROM files").fetchone()["n"]
    result = native.post("/bridge/notes/" + identity + "/import", json=body)
    assert result.status_code == 409, result.text
    assert native.get("/bridge/notes/" + identity).status_code == 404
    assert owner.get("/api/status").status_code == 200
    assert owner.get("/api/me").status_code == 200
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files").fetchone()["n"] == before
        assert db.execute("SELECT count(*) n FROM note_imports").fetchone()["n"] == 0
