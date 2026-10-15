from uuid import uuid4
import pytest
from test_auth import account
from server.db import connection
from test_photos import upload


@pytest.fixture(autouse=True)
def synthetic_storage_capacity(isolated_database):
    # Temporary contract data must not depend on the host's production reserve budget.
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")


def test_account_lists_preserve_rights_pagination_and_legacy_filters(
    isolated_database, monkeypatch, tmp_path
):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, a = account()
    reader, b = account()
    foreign, c = account()
    shared = str(uuid4())
    with connection() as db:
        db.execute(
            "INSERT INTO workspaces(id,title,owner_id,private) VALUES(%s,'Legacy shared',%s,false)",
            (shared, a["id"]),
        )
        db.execute(
            "INSERT INTO memberships VALUES(%s,%s,'manager'),(%s,%s,'reader')",
            (shared, a["id"], shared, b["id"]),
        )
    scopes = [
        (owner, str(a["workspace_id"])),
        (owner, shared),
        (reader, str(b["workspace_id"])),
        (foreign, str(c["workspace_id"])),
    ]
    notes, photos, conversations = {}, {}, {}
    for client, scope in scopes:
        from server.content import Document, store_document

        actor = a if client is owner else b if client is reader else c
        note = store_document(
            Document(workspace_id=scope, title="Note", body="#plan", collection="Collection"), actor
        )
        notes[scope] = {**note, "id": str(note["id"])}
        photos[scope] = upload(client, scope)
        conversations[scope] = []
        for _ in range(4):
            result = client.post("/api/tasks", json={"prompt": "Synthetic", "idempotency_key": str(uuid4())})
            result.raise_for_status()
            conversations[scope].append(result.json()["id"])
            with connection() as db:
                db.execute("UPDATE tasks SET workspace_id=%s WHERE id=%s", (scope, result.json()["id"]))
    own = str(b["workspace_id"])
    profile = reader.get("/api/me").json()
    assert profile["can_create"] is True
    assert "workspaces" not in profile and "default_storage_id" not in profile
    assert owner.post("/api/workspaces", json={"title": "Removed"}).status_code == 404
    assert owner.get(f"/api/workspaces/{shared}/members").status_code == 404
    result = reader.get("/api/documents", params={"q": "#plan"})
    result.raise_for_status()
    assert {r["id"] for r in result.json()} == {notes[own]["id"], notes[shared]["id"]}
    assert {r["id"]: r["can_write"] for r in result.json()} == {
        notes[own]["id"]: True,
        notes[shared]["id"]: False,
    }
    assert reader.get("/api/documents/" + notes[shared]["id"]).json()["can_write"] is False
    collection = reader.get("/api/note-collections").json()[0]
    assert (collection["name"], collection["count"]) == ("Collection", 2)
    assert collection["can_write"] is False and "storage_ids" not in collection
    assert reader.get("/api/files-storage").status_code == 200
    created = reader.post("/api/documents", json={"title": "Default", "body": "personal"})
    created.raise_for_status()
    assert "workspace_id" not in created.json()
    with connection() as db:
        assert (
            str(
                db.execute(
                    "SELECT workspace_id FROM documents WHERE id=%s", (created.json()["id"],)
                ).fetchone()["workspace_id"]
            )
            == own
        )
    assert (
        reader.patch(
            "/api/documents/" + notes[shared]["id"], json={"revision": 1, "title": "Denied", "body": "no"}
        ).status_code
        == 403
    )
    seen = []
    after = None
    while True:
        page = reader.get("/api/drive/inventory", params={"limit": 1, **({"after": after} if after else {})})
        page.raise_for_status()
        seen += page.json()["items"]
        after = page.json()["next"]
        if not after:
            break
    assert {r["id"] for r in seen} == {photos[own]["id"], photos[shared]["id"]}
    first = reader.get("/api/photos", params={"limit": 1})
    first.raise_for_status()
    second = reader.get("/api/photos", params={"limit": 1, "after": first.json()["next_cursor"]})
    second.raise_for_status()
    assert {r["id"] for r in first.json()["items"] + second.json()["items"]} == {
        photos[own]["id"],
        photos[shared]["id"],
    }
    assert reader.get("/api/photos/settings").json()["available"]
    assert reader.get("/api/photos/albums").status_code == 200
    first = reader.get("/api/conversations")
    first.raise_for_status()
    second = reader.get("/api/conversations", params={"before": first.json()["next"]})
    second.raise_for_status()
    assert len(first.json()["items"]) == 5 and len(second.json()["items"]) == 3
    assert {r["conversation_id"] for r in first.json()["items"] + second.json()["items"]} == set(
        conversations[own] + conversations[shared]
    )
    assert (
        owner.post("/api/documents", json={"workspace_id": shared, "title": "Old client"}).status_code == 422
    )
    schema = owner.get("/openapi.json").json()
    for route in ("documents", "photos", "photos/albums", "note-collections"):
        assert not any(
            p["name"] == "workspace" for p in schema["paths"]["/api/" + route]["get"].get("parameters", [])
        )
    with connection() as db:
        db.execute("DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s", (shared, b["id"]))
    assert {r["id"] for r in reader.get("/api/documents").json()} == {notes[own]["id"], created.json()["id"]}
    assert {r["id"] for r in reader.get("/api/drive/inventory").json()["items"]} == {photos[own]["id"]}
    assert reader.get("/api/documents/" + notes[shared]["id"]).status_code == 404
    with connection() as db:
        assert db.execute(
            "SELECT workspace_id FROM documents WHERE id=%s", (notes[shared]["id"],)
        ).fetchone()["workspace_id"] == __import__("uuid").UUID(shared)


def test_resource_destinations_and_missing_default_fail_closed(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, a = account()
    reader, b = account()
    folder = owner.post("/api/file-folders", json={"name": "Existing destination"})
    folder.raise_for_status()
    folder_id = folder.json()["id"]

    def upload_to(client, **fields):
        return client.post("/api/files", data=fields, files={"file": ("test.txt", b"preserve", "text/plain")})

    assert upload_to(reader, folder=folder_id).status_code == 404
    assert upload_to(owner, folder=str(uuid4())).status_code == 404
    target = upload_to(owner, folder=folder_id, request_id=str(uuid4()))
    target.raise_for_status()
    assert "workspace_id" not in target.json()
    assert target.json()["folder_id"] == folder_id
    assert upload_to(owner, workspace=str(b["workspace_id"]), folder=folder_id).status_code in (403, 404)
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (a["workspace_id"], b["id"]))
    assert upload_to(reader, folder=folder_id).status_code == 403
    folders = reader.get("/api/file-folders").json()
    assert next(row for row in folders if row["id"] == folder_id)["can_write"] is False
    with connection() as db:
        db.execute(
            "UPDATE memberships SET role='editor' WHERE workspace_id=%s AND user_id=%s",
            (a["workspace_id"], b["id"]),
        )
    child = reader.post("/api/file-folders", json={"name": "Child", "parent_id": folder_id})
    child.raise_for_status()
    assert "workspace_id" not in child.json()
    with connection() as db:
        assert (
            db.execute("SELECT workspace_id FROM file_folders WHERE id=%s", (child.json()["id"],)).fetchone()[
                "workspace_id"
            ]
            == a["workspace_id"]
        )
    assert upload_to(reader, folder=child.json()["id"]).status_code == 200
    with connection() as db:
        db.execute(
            "DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s", (a["workspace_id"], b["id"])
        )
    assert upload_to(reader, folder=child.json()["id"]).status_code == 404
    # Missing personal default must not block reads or select a different accessible destination.
    with connection() as db:
        db.execute("UPDATE workspaces SET private=false WHERE id=%s", (a["workspace_id"],))
    assert owner.get("/api/me").json()["can_create"] is False
    assert owner.get("/api/files/" + target.json()["id"]).status_code == 200
    assert upload_to(owner).status_code == 409
    assert owner.post("/api/documents", json={"title": "No fallback"}).status_code == 409
    with connection() as db:
        kept = db.execute(
            "SELECT workspace_id,size FROM files WHERE id=%s", (target.json()["id"],)
        ).fetchone()
    assert kept["workspace_id"] == a["workspace_id"] and kept["size"] == 8


def test_legacy_upload_only_replays_existing_receipts_or_checks_resource_target(
    isolated_database, monkeypatch, tmp_path
):
    import asyncio
    import io
    from fastapi import UploadFile
    from server.files import accept_upload

    owner, user = account()
    legacy = uuid4()
    with connection() as db:
        db.execute(
            "INSERT INTO workspaces(id,title,owner_id,private) VALUES(%s,'Historical',%s,false)",
            (legacy, user["id"]),
        )
        db.execute("INSERT INTO memberships VALUES(%s,%s,'manager')", (legacy, user["id"]))
    request_id = uuid4()
    original = asyncio.run(
        accept_upload(
            UploadFile(filename="queued.txt", file=io.BytesIO(b"keep")),
            legacy,
            None,
            user,
            request_id=request_id,
        )
    )

    def send(request, content=b"keep", **fields):
        return owner.post(
            "/api/files",
            data={"workspace": str(legacy), "request_id": str(request), **fields},
            files={"file": ("queued.txt", content, "application/octet-stream")},
        )

    replay = send(request_id)
    replay.raise_for_status()
    assert replay.json()["id"] == str(original["id"])
    assert send(request_id, b"changed").status_code == 409
    assert send(uuid4()).status_code == 409
    assert (
        owner.post(
            "/api/files", data={"workspace": str(legacy)}, files={"file": ("new.txt", b"new")}
        ).status_code
        == 409
    )
    folder = uuid4()
    with connection() as db:
        db.execute(
            "INSERT INTO file_folders(id,workspace_id,name) VALUES(%s,%s,'Explicit')", (folder, legacy)
        )
    explicit = send(uuid4(), folder=str(folder))
    explicit.raise_for_status()
    with connection() as db:
        assert (
            db.execute("SELECT count(*) n FROM files WHERE workspace_id=%s", (legacy,)).fetchone()["n"] == 2
        )
        assert (
            db.execute("SELECT workspace_id FROM files WHERE id=%s", (original["id"],)).fetchone()[
                "workspace_id"
            ]
            == legacy
        )


def test_album_references_preserve_source_acl_and_hide_revoked_titles(isolated_database):
    owner, a = account()
    collector, b = account()
    stranger, c = account()
    photo = upload(owner, a["workspace_id"], "Private title.png")
    foreign = upload(stranger, c["workspace_id"], "Never disclosed.png")
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (a["workspace_id"], b["id"]))
    album = collector.post("/api/photos/albums", json={"title": "My references"})
    album.raise_for_status()
    album = album.json()
    route = "/api/photos/albums/" + album["id"]
    assert collector.put(route + "/items", json={"files": [foreign["id"]]}).status_code == 404
    added = collector.put(route + "/items", json={"files": [photo["id"]]})
    added.raise_for_status()
    selection = {"files": [{"id": photo["id"], "revision": photo["revision"]}], "album_id": album["id"]}
    assert (
        collector.post(
            "/api/photos/organize",
            json={**selection, "action": "album-add", "workspace_id": str(a["workspace_id"])},
        ).status_code
        == 422
    )
    removed = collector.post("/api/photos/organize", json={**selection, "action": "album-remove"})
    removed.raise_for_status()
    assert collector.get(route).json()["count"] == 0
    readded = collector.post("/api/photos/organize", json={**selection, "action": "album-add"})
    readded.raise_for_status()
    assert (
        collector.post(
            "/api/photos/organize", json={"files": selection["files"], "action": "trash"}
        ).status_code
        == 403
    )
    assert collector.get(route).json()["count"] == 1
    assert [p["id"] for p in collector.get("/api/photos", params={"album": album["id"]}).json()["items"]] == [
        photo["id"]
    ]
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (b["workspace_id"], c["id"]))
    assert stranger.get(route).json()["count"] == 0
    assert stranger.get(route).json()["covers"] == []
    assert stranger.get("/api/photos", params={"album": album["id"]}).json()["items"] == []
    assert stranger.get("/api/photos/" + photo["id"]).status_code == 404
    with connection() as db:
        db.execute(
            "DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s", (a["workspace_id"], b["id"])
        )
    assert collector.get(route).json()["count"] == 0
    assert collector.get("/api/photos", params={"album": album["id"]}).json()["items"] == []
    with connection() as db:
        original = db.execute("SELECT id,workspace_id,name FROM files WHERE id=%s", (photo["id"],)).fetchone()
        ref = db.execute(
            "SELECT source_id,workspace_id FROM photo_album_items WHERE album_id=%s", (album["id"],)
        ).fetchone()
    assert str(original["id"]) == photo["id"] and original["workspace_id"] == a["workspace_id"]
    assert ref["source_id"] == original["id"] and ref["workspace_id"] == a["workspace_id"]


def test_photo_settings_use_library_identity_and_preserve_revision(isolated_database):
    owner, a = account()
    reader, b = account()
    photo = upload(owner, a["workspace_id"])
    before = owner.get("/api/photos/settings").json()["libraries"][0]
    assert "workspace_id" not in before and before["can_manage"]
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (a["workspace_id"], b["id"]))
    seen = reader.get("/api/photos/settings", params={"library_id": before["id"]})
    seen.raise_for_status()
    assert not seen.json()["can_manage"]
    body = {
        "library_id": before["id"],
        "revision": before["revision"],
        "enabled": False,
        "folder_id": before["folder_id"],
    }
    assert (
        owner.put("/api/photos/settings", json={**body, "workspace_id": str(a["workspace_id"])}).status_code
        == 422
    )
    assert (
        owner.post(
            "/api/photos/imports", json={"source_id": str(uuid4()), "workspace_id": str(a["workspace_id"])}
        ).status_code
        == 422
    )
    assert reader.put("/api/photos/settings", json=body).status_code == 403
    updated = owner.put("/api/photos/settings", json=body)
    updated.raise_for_status()
    assert updated.json()["id"] == before["id"] and updated.json()["revision"] == before["revision"] + 1
    assert owner.put("/api/photos/settings", json=body).status_code == 409
    assert owner.get("/api/photos").json()["items"] == []
    assert owner.get("/api/files/" + photo["id"] + "/content").status_code == 200


def test_ocr_copy_uses_personal_target_and_replays_legacy_receipt(isolated_database, monkeypatch):
    from server import photo_ocr, photos

    monkeypatch.setattr(photo_ocr, "ready", lambda: True)
    monkeypatch.setattr(photos, "ready", lambda: True)
    owner, a = account()
    reader, b = account()
    photo = upload(owner, a["workspace_id"])
    job = owner.post("/api/photos/" + photo["id"] + "/text", json={"request_id": str(uuid4())})
    job.raise_for_status()
    with connection() as db:
        db.execute(
            "UPDATE tasks SET state='completed',result='synthetic text' WHERE id=%s", (job.json()["id"],)
        )
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')", (a["workspace_id"], b["id"]))
    route = "/api/photos/text/" + job.json()["id"] + "/note"
    request = {"request_id": str(uuid4()), "title": "Reviewed", "text": "synthetic text"}
    copied = reader.post(route, json=request)
    copied.raise_for_status()
    note = copied.json()
    assert note["can_write"] and "workspace_id" not in note
    with connection() as db:
        assert (
            db.execute("SELECT workspace_id FROM documents WHERE id=%s", (note["id"],)).fetchone()[
                "workspace_id"
            ]
            == b["workspace_id"]
        )
        legacy = note["body"].replace(
            "(?app=photos&photo=", f"(?app=photos&workspace={a['workspace_id']}&photo="
        )
        db.execute("UPDATE documents SET body=%s WHERE id=%s", (legacy, note["id"]))
    replay = reader.post(route, json=request)
    replay.raise_for_status()
    assert replay.json()["id"] == note["id"] and replay.json()["body"] == legacy
    assert reader.post(route, json={**request, "text": "changed"}).status_code == 409
    with connection() as db:
        db.execute(
            "DELETE FROM memberships WHERE workspace_id=%s AND user_id=%s", (a["workspace_id"], b["id"])
        )
    assert reader.post(route, json=request).status_code == 404
