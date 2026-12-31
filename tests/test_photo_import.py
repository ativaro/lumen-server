from photo_fixtures import private_owner
import hashlib
import json
from uuid import uuid4

import pytest
from test_photos import png, configure
from test_auth import account
from database import connection
from native_worker import execute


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
    configure(client, private_owner(user))
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    attached = client.post("/api/sources", json={"root_key": "import-test"})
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
    selected = folder / "large"
    selected.mkdir()
    original = selected / "Large.png"
    original.write_bytes(image("red"))
    with original.open("r+b") as stream:
        stream.truncate(64 * 1024**2 + 1024)
    with original.open("rb") as stream:
        expected = hashlib.file_digest(stream, "sha256").hexdigest()
    manifest = scan(source, path="large")
    assert len(manifest["items"]) == 1 and manifest["items"][0]["state"] == "pending"
    task = start(client, manifest)
    execute(task["id"])
    finished = client.get("/api/tasks/" + task["id"]).json()
    assert finished["state"] == "completed", finished
    result = report(client, manifest)
    assert result["previews_pending"] == 0 and result["items"][0]["state"] == "imported"
    assert result["items"][0]["sha256"] == expected
    assert client.get("/api/photos/" + result["items"][0]["file_id"] + "/preview").status_code == 200


def test_preview_import_checksums_album_and_repeated_scan(source):
    client, user, folder, _ = source
    album = client.post("/api/photos/albums", params={}, json={"title": "Imported"}).json()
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
                "SELECT count(*) AS n FROM files WHERE data_owner=%s AND purpose='user'",
                (private_owner(user),),
            ).fetchone()["n"]
            == 2
        )


def test_scope_revocation_changed_input_and_traversal(source):
    client, user, folder, identity = source
    other, other_user = account()
    configure(other, private_owner(other_user))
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


def cancel_on_progress(task, prefix):
    from contextlib import contextmanager
    from psycopg import sql

    @contextmanager
    def installed():
        with connection() as db:
            db.execute(
                sql.SQL(
                    "CREATE FUNCTION cancel_import_probe() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.id={} AND NEW.state='running' AND NEW.result LIKE {} THEN NEW.state='cancelled'; END IF; RETURN NEW; END $$"
                ).format(sql.Literal(task["id"]), sql.Literal(prefix + "%"))
            )
            db.execute(
                "CREATE TRIGGER cancel_import_probe BEFORE UPDATE ON tasks FOR EACH ROW EXECUTE FUNCTION cancel_import_probe()"
            )
        try:
            yield
        finally:
            with connection() as db:
                db.execute("DROP TRIGGER cancel_import_probe ON tasks")
                db.execute("DROP FUNCTION cancel_import_probe()")

    return installed()




def test_deleted_album_does_not_block_album_lifecycle(source):
    client, user, _, _ = source
    album = client.post("/api/photos/albums", params={}, json={"title": "Temporary"}).json()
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
        data={},
        files={"file": ("opaque.bin", data, "application/octet-stream")},
    )
    existing.raise_for_status()
    manifest = scan(source)
    execute(start(client, manifest)["id"])
    a = next(r for r in report(client, manifest)["items"] if r["path"] == "a.png")
    assert a["state"] == "imported" and a["file_id"] != existing.json()["id"]
    with connection(user["id"]) as db:
        stored = db.execute(
            "SELECT sum(size) AS n FROM files WHERE data_owner=%s", (private_owner(user),)
        ).fetchone()["n"]
    monkeypatch.setenv("LUMEN_USER_QUOTA_BYTES", str(stored))
    again = scan(source)
    execute(start(client, again)["id"])
    assert {r["state"]: r["count"] for r in report(client, again)["summary"]} == {
        "duplicate": 3,
        "skipped": 2,
    }


def test_cancel_during_preview_keeps_original_and_resume_repairs_preview(source):
    client, _, _, _ = source
    manifest = scan(source)
    task = start(client, manifest)
    with cancel_on_progress(task, "Vorschau wird"):
        execute(task["id"])
    report_before = report(client, manifest)
    assert report_before["previews_pending"] == 2
    assert all(r["file_id"] for r in report_before["items"] if r["state"] != "skipped")
    client.delete("/api/sources/" + source[3]).raise_for_status()
    resumed = start(client, manifest)
    execute(resumed["id"])
    assert report(client, manifest)["previews_pending"] == 0
    assert client.get("/api/tasks/" + resumed["id"]).json()["state"] == "completed"


def test_library_change_blocks_import_and_outside_duplicates_are_not_reused(source):
    client, user, folder, _ = source
    outside = client.post(
        "/api/files", data={}, files={"file": ("Outside.png", image("red"), "image/png")}
    ).json()
    manifest = scan(source)
    execute(start(client, manifest)["id"])
    imported = next(r for r in report(client, manifest)["items"] if r["path"] == "a.png")
    assert imported["file_id"] != outside["id"] and imported["state"] == "imported"
    legacy = scan(source)
    with connection() as db:
        db.execute("UPDATE photo_imports SET folder_id=NULL WHERE id=%s", (legacy["id"],))
    denied = client.post("/api/photos/imports/" + legacy["id"] + "/start", json={"request_id": str(uuid4())})
    assert denied.status_code == 409, denied.text
    pending = scan(source)
    route = "/api/photos/settings"
    current = client.get(route).json()["libraries"][0]
    client.put(
        route,
        json={
            **{k: current[k] for k in ("folder_id", "revision")},
            "library_id": current["id"],
            "enabled": False,
        },
    ).raise_for_status()
    denied = client.post("/api/photos/imports/" + pending["id"] + "/start", json={"request_id": str(uuid4())})
    assert denied.status_code == 409, denied.text


def test_native_import_rejects_changed_root_symlink_and_wrong_header(source, tmp_path):
    client, _, folder, _ = source
    (folder / "bad.png").write_bytes(b"This is not an image")
    manifest = scan(source)
    task = start(client, manifest)
    outside = tmp_path / "outside.png"
    outside.write_bytes(image("yellow"))
    (folder / "a.png").unlink()
    (folder / "a.png").symlink_to(outside)
    execute(task["id"])
    rows = {r["path"]: r for r in report(client, manifest)["items"]}
    assert rows["a.png"]["state"] == rows["bad.png"]["state"] == "failed"
    assert rows["a.png"]["file_id"] is rows["bad.png"]["file_id"] is None
    assert rows["b.png"]["state"] == rows["copy.png"]["state"] == "imported"
    assert outside.read_bytes() == image("yellow")
    (folder / "a.png").unlink()
    (folder / "a.png").write_bytes(image("red"))
    manifest = scan(source)
    task = start(client, manifest)
    folder.rename(folder.with_name("detached-source"))
    folder.mkdir()
    (folder / "a.png").write_bytes(image("yellow"))
    execute(task["id"])
    assert client.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert all(r["file_id"] is None for r in report(client, manifest)["items"])


def test_native_import_database_failure_keeps_only_gc_markers(source):
    client, user, _, _ = source
    manifest = scan(source)
    task = start(client, manifest)
    with connection() as db:
        db.execute(
            "CREATE FUNCTION reject_import_file() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.purpose='user' THEN RAISE EXCEPTION 'Synthetic import publication failure'; END IF; RETURN NEW; END $$"
        )
        db.execute(
            "CREATE TRIGGER reject_import_file BEFORE INSERT ON files FOR EACH ROW EXECUTE FUNCTION reject_import_file()"
        )
    try:
        execute(task["id"])
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER reject_import_file ON files")
            db.execute("DROP FUNCTION reject_import_file()")
    result = report(client, manifest)
    assert all(r["file_id"] is None and r["sha256"] is None for r in result["items"])
    assert {r["state"]: r["count"] for r in result["summary"]} == {"failed": 3, "skipped": 2}
    with connection(user["id"]) as db:
        assert not db.execute(
            "SELECT 1 FROM files WHERE data_owner=%s AND purpose='user'", (private_owner(user),)
        ).fetchone()
    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) AS n FROM storage_gc g JOIN storage_objects o ON o.target_id=g.target_id AND o.key=g.key WHERE NOT EXISTS(SELECT 1 FROM files f WHERE f.storage_target=g.target_id AND coalesce(f.storage_key,f.id::text)=g.key)"
            ).fetchone()["n"]
            >= 3
        )
    execute(start(client, manifest)["id"])
    assert report(client, manifest)["previews_pending"] == 0
    assert {r["state"]: r["count"] for r in report(client, manifest)["summary"]} == {
        "imported": 2,
        "duplicate": 1,
        "skipped": 2,
    }


def test_a_folder_import_gives_way_file_by_file_and_a_new_start_tries_the_failed_again(isolated_database, source):
    import native_worker
    from test_photo_arrivals import arrival, receive
    from test_photo_parts import archive
    from test_photo_upload import library
    from test_photos import upload

    client, user, folder, _ = source
    owner = private_owner(user)
    (folder / "copy.png").unlink()
    (folder / "c.png").write_bytes(png(11, 8))
    (folder / "d.png").write_bytes(png(12, 8))
    root = configure(client, owner)
    # Two names are taken in Photos: these two fail in the first run.
    blockers = [upload(client, owner, name, png(13, 8 + n)) for n, name in enumerate(("c.png", "d.png"))]
    manifest = scan(source)
    execute(start(client, manifest)["id"])

    def states():
        return {i["path"]: i["state"] for i in report(client, manifest)["items"] if i["path"][0] in "abcd"}

    assert states() == {"a.png": "imported", "b.png": "imported", "c.png": "failed", "d.png": "failed"}
    for file in blockers:
        client.patch(
            "/api/files/" + file["id"],
            json=dict(name=file["name"], folder_id=root, revision=file["revision"], trashed=True),
        ).raise_for_status()
    other, person = account()
    short = arrival(other, library(other, person), 1)
    receive(other, short, "one.zip", archive(("w.png", png(9, 21))))
    ahead, behind = start(client, manifest), start(other, short)
    with connection() as db:
        native_worker.apply_schema(db)

    def state(task):
        with connection() as db:
            return db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]

    native_worker.dispatch()
    native_worker.step("drain:photo-previews")
    assert (state(behind), state(ahead)) == ("completed", "queued")
    # One file, then the place went to who waited.
    assert (states()["c.png"], states()["d.png"]) == ("imported", "pending")
    for _ in range(20):
        if state(ahead) != "queued":
            break
        native_worker.dispatch()
        native_worker.step("drain:photo-previews")
    assert state(ahead) == "completed"
    assert states() == dict.fromkeys(("a.png", "b.png", "c.png", "d.png"), "imported")
    with connection() as db:
        names = db.execute(
            "SELECT name FROM files WHERE author_id=%s AND purpose='user' AND NOT trashed ORDER BY name", (user["id"],)
        ).fetchall()
    assert [row["name"] for row in names] == ["a.png", "b.png", "c.png", "d.png"]
