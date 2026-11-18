from uuid import uuid4
import pytest
from test_auth import account
from database import connection
from database import DataOwner
from test_photos import upload
from test_drive_uploads import stage as upload_stage


@pytest.fixture(autouse=True)
def synthetic_storage_capacity(request):
    request.getfixturevalue('isolated_database')
    # Temporary contract data must not depend on the host's production reserve budget.
    with connection() as db:
        db.execute("UPDATE storage_targets SET reserve_bytes=0,reserve_percent=0 WHERE id='local-data'")


def project_owner(owner,guest,role='reader'):
    project=uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Shared materials')",(project,owner['id']))
        db.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s)',(project,guest['id'],role))
    return DataOwner(owner['id'],project)




def test_resource_destinations_and_unavailable_personal_owner_fail_closed(isolated_database, monkeypatch, tmp_path):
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
    with connection() as db:
        grant=uuid4()
        db.execute("INSERT INTO drive_shares(id,resource_kind,resource_id,owner_id,recipient_id,role) VALUES(%s,'folder',%s,%s,%s,'reader')",(grant,folder_id,a['id'],b['id']))
    assert upload_to(reader, folder=folder_id).status_code == 403
    folders = reader.get("/api/file-folders").json()
    assert next(row for row in folders if row["id"] == folder_id)["can_write"] is False
    with connection() as db:
        db.execute(
            "UPDATE drive_shares SET role='editor' WHERE id=%s",
            (grant,),
        )
    child = reader.post("/api/file-folders", json={"name": "Child", "parent_id": folder_id})
    child.raise_for_status()
    assert "workspace_id" not in child.json()
    with connection() as db:
        assert (
            db.execute("SELECT data_owner FROM file_folders WHERE id=%s", (child.json()["id"],)).fetchone()[
                "data_owner"
            ]
            == DataOwner(a["id"])
        )
    assert upload_to(reader, folder=child.json()["id"]).status_code == 200
    with connection() as db:
        db.execute(
            "DELETE FROM drive_shares WHERE id=%s", (grant,)
        )
    assert upload_to(reader, folder=child.json()["id"]).status_code == 404
    with connection() as db:
        kept = db.execute(
            "SELECT data_owner,size FROM files WHERE id=%s", (target.json()["id"],)
        ).fetchone()
    assert kept["data_owner"] == DataOwner(a["id"]) and kept["size"] == 8


def test_album_references_preserve_source_acl_and_hide_revoked_titles(isolated_database):
    owner, a = account()
    collector, b = account()
    stranger, c = account()
    source_owner=project_owner(a,b)
    album_owner=project_owner(b,c)
    photo = upload(owner, source_owner, "Private title.png")
    foreign = upload(stranger, DataOwner(c["id"]), "Never disclosed.png")
    album = collector.post("/api/photos/albums", json={"title": "My references"})
    album.raise_for_status()
    album = album.json()
    with connection() as db:
        db.execute('UPDATE photo_albums SET data_owner=%s WHERE id=%s',(album_owner,album['id']))
    route = "/api/photos/albums/" + album["id"]
    assert collector.put(route + "/items", json={"files": [foreign["id"]]}).status_code == 404
    added = collector.put(route + "/items", json={"files": [photo["id"]]})
    added.raise_for_status()
    selection = {"files": [{"id": photo["id"], "revision": photo["revision"]}], "album_id": album["id"]}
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
    assert stranger.get(route).json()["count"] == 0
    assert stranger.get(route).json()["covers"] == []
    assert stranger.get("/api/photos", params={"album": album["id"]}).json()["items"] == []
    assert stranger.get("/api/photos/" + photo["id"]).status_code == 404
    with connection() as db:
        db.execute(
            "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (source_owner.project_id, b["id"])
        )
    assert collector.get(route).json()["count"] == 0
    assert collector.get("/api/photos", params={"album": album["id"]}).json()["items"] == []
    with connection() as db:
        original = db.execute("SELECT id,data_owner,name FROM files WHERE id=%s", (photo["id"],)).fetchone()
        ref = db.execute(
            "SELECT source_id,data_owner FROM photo_album_items WHERE album_id=%s", (album["id"],)
        ).fetchone()
    assert str(original["id"]) == photo["id"] and original["data_owner"] == source_owner
    assert ref["source_id"] == original["id"] and ref["data_owner"] == source_owner


def test_photo_settings_use_library_identity_and_preserve_revision(isolated_database):
    owner, a = account()
    reader, b = account()
    source_owner=project_owner(a,b)
    photo = upload(owner, source_owner)
    before = owner.get("/api/photos/settings").json()["libraries"][0]
    assert "workspace_id" not in before and before["can_manage"]
    seen = reader.get("/api/photos/settings", params={"library_id": before["id"]})
    seen.raise_for_status()
    assert not seen.json()["can_manage"]
    body = {
        "library_id": before["id"],
        "revision": before["revision"],
        "enabled": False,
        "folder_id": before["folder_id"],
    }
    assert reader.put("/api/photos/settings", json=body).status_code == 403
    updated = owner.put("/api/photos/settings", json=body)
    updated.raise_for_status()
    assert updated.json()["id"] == before["id"] and updated.json()["revision"] == before["revision"] + 1
    assert owner.put("/api/photos/settings", json=body).status_code == 409
    assert owner.get("/api/photos").json()["items"] == []
    assert owner.get("/api/files/" + photo["id"] + "/content").status_code == 200
