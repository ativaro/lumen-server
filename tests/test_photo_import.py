import hashlib
import json
from uuid import UUID, uuid4

import pytest
from test_photos import png, configure
from test_auth import account
from server.db import connection
from server.worker import execute
from server import photo_import


def image(color):
    return png({"red": 8, "blue": 9, "yellow": 10}[color], 8)


@pytest.fixture
def source(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "a.png").write_bytes(image("red"))
    (folder / "b.png").write_bytes(image("blue"))
    (folder / "copy.png").write_bytes(image("red"))
    (folder / "unsupported.svg").write_bytes(b"<svg/>")
    (folder / "link.png").symlink_to(folder / "a.png")
    monkeypatch.setenv("LUMEN_SOURCE_ROOTS", json.dumps({"import-test": {"path": str(folder)}}))
    client, user = account()
    configure(client, user["workspace_id"])
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    attached = client.post(
        "/api/sources", json={"root_key": "import-test"}
    )
    attached.raise_for_status()
    return client, user, folder, attached.json()["id"]


def scan(source, **overrides):
    client, user, _, identity = source
    body = {"source_id": identity, **overrides}
    response = client.post("/api/photos/imports", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def start(client, manifest):
    response = client.post(
        "/api/photos/imports/" + manifest["id"] + "/start", json={"request_id": str(uuid4())}
    )
    assert response.status_code == 200, response.text
    return response.json()


def report(client, manifest):
    response = client.get("/api/photos/imports/" + manifest["id"])
    assert response.status_code == 200, response.text
    return response.json()


def test_import_large_original_uses_bounded_copy_and_previews(source):
    client, _, folder, _ = source
    selected = folder/'large'
    selected.mkdir()
    original = selected/'Large.png'
    original.write_bytes(image('red'))
    with original.open('r+b') as stream:
        stream.truncate(64*1024**2+1024)
    with original.open('rb') as stream:
        expected = hashlib.file_digest(stream, 'sha256').hexdigest()
    manifest = scan(source, path='large')
    assert len(manifest['items']) == 1 and manifest['items'][0]['state'] == 'pending'
    task = start(client, manifest)
    execute(task['id'])
    finished = client.get('/api/tasks/'+task['id']).json()
    assert finished['state'] == 'completed', finished
    result = report(client, manifest)
    assert result['previews_pending'] == 0 and result['items'][0]['state'] == 'imported'
    assert result['items'][0]['sha256'] == expected
    assert client.get('/api/photos/'+result['items'][0]['file_id']+'/preview').status_code == 200


def test_preview_import_checksums_album_and_repeated_scan(source):
    client, user, folder, _ = source
    album = client.post(
        "/api/photos/albums", params={"workspace": str(user["workspace_id"])}, json={"title": "Imported"}
    ).json()
    manifest = scan(source, album_id=album["id"])
    assert {r["state"]: r["count"] for r in manifest["summary"]} == {"pending": 3, "skipped": 2}
    assert all(r["file_id"] is None for r in manifest["items"])
    task = start(client, manifest)
    assert (
        client.post(
            "/api/photos/imports/" + manifest["id"] + "/start", json={"request_id": str(uuid4())}
        ).status_code
        == 409
    )
    execute(task["id"])
    done = client.get("/api/tasks/" + task["id"]).json()
    assert done["state"] == "completed", done
    assert report(client, manifest)["previews_pending"] == 0
    rows = report(client, manifest)["items"]
    assert {r["state"] for r in rows} == {"imported", "duplicate", "skipped"}
    for r in rows:
        if r["file_id"]:
            data = client.get("/api/files/" + r["file_id"] + "/content").content
            assert data == (folder / r["path"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == r["sha256"]
            assert client.get("/api/photos/" + r["file_id"] + "/thumbnail").status_code == 200
    assert client.get("/api/photos/albums/" + album["id"]).json()["count"] == 2
    again = scan(source)
    execute(start(client, again)["id"])
    assert {r["state"]: r["count"] for r in report(client, again)["summary"]} == {
        "duplicate": 3,
        "skipped": 2,
    }
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT count(*) AS n FROM files WHERE workspace_id=%s AND purpose='user'",
                (user["workspace_id"],),
            ).fetchone()["n"]
            == 2
        )


def test_scope_revocation_changed_input_and_traversal(source):
    client, user, folder, identity = source
    other, other_user = account()
    configure(other, other_user["workspace_id"])
    for path in ("../", "/etc", "link.png"):
        assert client.post(
            "/api/photos/imports",
            json={"source_id": identity, "path": path},
        ).status_code in (400, 503)
    assert (
        other.post(
            "/api/photos/imports",
            json={"source_id": identity},
        ).status_code
        == 404
    )
    manifest = scan(source)
    assert other.get("/api/photos/imports/" + manifest["id"]).status_code == 404
    assert (
        other.post(
            "/api/photos/imports/" + manifest["id"] + "/start", json={"request_id": str(uuid4())}
        ).status_code
        == 404
    )
    task = start(client, manifest)
    (folder / "a.png").write_bytes(image("yellow"))
    execute(task["id"])
    rows = report(client, manifest)["items"]
    assert next(r for r in rows if r["path"] == "a.png")["state"] == "failed"
    assert next(r for r in rows if r["path"] == "b.png")["state"] == "imported"
    pending = scan(source)
    task = start(client, pending)
    client.delete("/api/sources/" + identity).raise_for_status()
    execute(task["id"])
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert not any(r["file_id"] for r in report(client, pending)["items"])


def test_cancel_resume_keeps_completed_files(source, monkeypatch):
    client, user, _, _ = source
    manifest = scan(source)
    task = start(client, manifest)
    original = photo_import.copy_item
    calls = []

    def interrupted(*args):
        original(*args)
        calls.append(1)
        if len(calls) == 1:
            with connection() as db:
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))

    monkeypatch.setattr(photo_import, "copy_item", interrupted)
    execute(task["id"])
    first = [r["file_id"] for r in report(client, manifest)["items"] if r["file_id"]]
    assert len(first) == 1
    monkeypatch.setattr(photo_import, "copy_item", original)
    followup = start(client, manifest)
    execute(followup["id"])
    assert client.get("/api/tasks/" + followup["id"]).json()["state"] == "completed"
    rows = report(client, manifest)["items"]
    assert first[0] in [r["file_id"] for r in rows]
    assert {r["state"]: r["count"] for r in report(client, manifest)["summary"]} == {
        "imported": 2,
        "duplicate": 1,
        "skipped": 2,
    }
    # Stale worker cannot publish even if it read bytes before cancellation.
    with connection(user["id"]) as db:
        row = photo_import.manifest(db, UUID(manifest["id"]))
        item = db.execute(
            "SELECT * FROM photo_import_items WHERE import_id=%s AND position=0", (row["id"],)
        ).fetchone()
    with pytest.raises(RuntimeError, match="abgebrochen"):
        original(row, item, {**task, "actor_id": user["id"]}, {"id": user["id"]}, lambda: None)


def test_deleted_album_does_not_block_album_lifecycle(source):
    client, user, _, _ = source
    album = client.post(
        "/api/photos/albums", params={"workspace": str(user["workspace_id"])}, json={"title": "Temporary"}
    ).json()
    manifest = scan(source, album_id=album["id"])
    response = client.delete("/api/photos/albums/" + album["id"], params={"revision": album["revision"]})
    assert response.status_code == 200, response.text
    assert (
        client.post(
            "/api/photos/imports/" + manifest["id"] + "/start", json={"request_id": str(uuid4())}
        ).status_code
        == 404
    )
    assert report(client, manifest)["album_id"] == album["id"]


def test_duplicate_rescan_at_quota_and_non_photo_bytes(source, monkeypatch):
    client, user, folder, _ = source
    data = (folder / "a.png").read_bytes()
    existing = client.post(
        "/api/files",
        data={"workspace": str(user["workspace_id"])},
        files={"file": ("opaque.bin", data, "application/octet-stream")},
    )
    existing.raise_for_status()
    manifest = scan(source)
    execute(start(client, manifest)["id"])
    a = next(r for r in report(client, manifest)["items"] if r["path"] == "a.png")
    assert a["state"] == "imported" and a["file_id"] != existing.json()["id"]
    with connection(user["id"]) as db:
        stored = db.execute(
            "SELECT sum(size) AS n FROM files WHERE workspace_id=%s", (user["workspace_id"],)
        ).fetchone()["n"]
    monkeypatch.setenv("LUMEN_WORKSPACE_QUOTA_BYTES", str(stored))
    again = scan(source)
    execute(start(client, again)["id"])
    assert {r["state"]: r["count"] for r in report(client, again)["summary"]} == {
        "duplicate": 3,
        "skipped": 2,
    }


def test_cancel_during_preview_keeps_original_and_resume_repairs_preview(source, monkeypatch):
    from server import photo_jobs

    client, user, _, _ = source
    manifest = scan(source)
    task = start(client, manifest)
    original = photo_jobs.process

    def cancel(*args):
        with connection() as db:
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
        args[1]()

    monkeypatch.setattr(photo_jobs, "process", cancel)
    execute(task["id"])
    report_before = report(client, manifest)
    assert report_before["previews_pending"] == 2
    assert all(r["file_id"] for r in report_before["items"] if r["state"] != "skipped")
    monkeypatch.setattr(photo_jobs, "process", original)
    client.delete("/api/sources/" + source[3]).raise_for_status()
    resumed = start(client, manifest)
    execute(resumed["id"])
    assert report(client, manifest)["previews_pending"] == 0
    assert client.get("/api/tasks/" + resumed["id"]).json()["state"] == "completed"


def test_library_change_blocks_import_and_outside_duplicates_are_not_reused(source):
    client, user, folder, _ = source
    outside = client.post('/api/files', data={'workspace': str(user['workspace_id'])}, files={'file': ('Outside.png', image('red'), 'image/png')}).json()
    manifest = scan(source)
    execute(start(client, manifest)['id'])
    imported = next(r for r in report(client, manifest)['items'] if r['path'] == 'a.png')
    assert imported['file_id'] != outside['id'] and imported['state'] == 'imported'
    legacy = scan(source)
    with connection() as db:
        db.execute('UPDATE photo_imports SET folder_id=NULL WHERE id=%s', (legacy['id'],))
    denied = client.post('/api/photos/imports/' + legacy['id'] + '/start', json={'request_id': str(uuid4())})
    assert denied.status_code == 409, denied.text
    pending = scan(source)
    route = '/api/photos/settings'
    current = client.get(route).json()['libraries'][0]
    client.put(route, json={**{k:current[k] for k in ('folder_id','revision')}, 'library_id':current['id'], 'enabled': False}).raise_for_status()
    denied = client.post('/api/photos/imports/' + pending['id'] + '/start', json={'request_id': str(uuid4())})
    assert denied.status_code == 409, denied.text
