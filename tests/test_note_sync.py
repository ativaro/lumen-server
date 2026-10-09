from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def test_notes_revisions_replay_tombstones_and_device_scope():
    owner, user = account()
    other, stranger = account()
    device = owner.post("/api/devices", json=dict(name="Notes", capabilities=["notes"])).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    denied_device = owner.post("/api/devices", json=dict(name="No notes", capabilities=[])).json()
    denied = TestClient(app, headers={"Authorization": "Bearer " + denied_device["token"]})
    assert denied.get("/bridge/notes").status_code == 403
    identity = str(uuid4())
    route = "/bridge/notes/" + identity
    first = dict(revision=0, title="Hello", body="# Hello\n\n世界")
    created = native.post(route, json=first)
    assert created.status_code == 200, created.text
    assert created.json()["note"]["revision"] == 1
    assert native.post(route, json=first).json()["note"]["revision"] == 1
    web = owner.patch(
        "/api/documents/" + identity, json=dict(revision=1, title="Web edit", body="New text")
    ).json()
    assert web["revision"] == 2
    conflict = native.post(route, json={**first, "revision": 1, "body": "Offline edit"}).json()
    assert not conflict["applied"] and conflict["note"]["body"] == "New text"
    deleted = native.post(route, json={**first, "revision": 2, "deleted": True}).json()
    assert deleted["applied"] and deleted["note"]["revision"] == 3
    assert native.post(route, json={**first, "revision": 2, "deleted": True}).json()["note"]["revision"] == 3
    assert native.get("/bridge/notes").json()["items"][0]["deleted"]
    assert native.get(route).json()["body"] == ""
    foreign = other.post(
        "/api/documents",
        json=dict(workspace_id=str(stranger["workspace_id"]), title="Secret", body="Private"),
    ).json()
    assert native.get("/bridge/notes/" + foreign["id"]).status_code == 404
    assert native.post("/bridge/notes/" + foreign["id"], json=first).status_code == 409
    memory = owner.post(
        "/api/documents",
        json=dict(workspace_id=str(user["workspace_id"]), kind="memory", title="Memory", body="Separate"),
    ).json()
    assert native.get("/bridge/notes/" + memory["id"]).status_code == 404
    assert native.post("/bridge/notes/" + memory["id"], json=first).status_code == 409
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (device["id"],))
    assert native.get("/bridge/notes").status_code == 403
    assert native.post(route, json=first).status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    assert native.get(route).status_code == 401


def test_shared_notebook_requires_current_membership(isolated_database):
    from fastapi.testclient import TestClient
    from server.app import app
    from test_auth import account
    from uuid import uuid4

    owner, user = account()
    member, person = account()
    foreign, _ = account()
    space = owner.post("/api/workspaces", json={"title": "Team notebook"}).json()["id"]
    owner.post("/api/workspaces/" + space + "/members", json={"email": person["email"], "role": "editor"})
    device = member.post("/api/devices", json={"name": "Shared", "capabilities": ["notes"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    assert space in [w["id"] for w in native.get("/bridge/note-workspaces").json()]
    path = "/bridge/notes/" + str(uuid4()) + "?workspace=" + space
    result = native.post(path, json=dict(revision=0, title="Team", body="Shared text"))
    assert result.status_code == 200, result.text
    assert native.get("/bridge/notes").json()["items"] == []
    assert len(native.get("/bridge/notes?workspace=" + space).json()["items"]) == 1
    owner.delete("/api/workspaces/" + space + "/members/" + str(person["id"]))
    assert native.get(path).status_code == 403
    assert native.post(path, json=dict(revision=1, title="Changed", body="No")).status_code == 403


def test_note_paths_and_immutable_assets_are_scoped(isolated_database, monkeypatch, tmp_path):
    import hashlib
    from fastapi.testclient import TestClient
    from server.app import app
    from test_auth import account
    from uuid import uuid4

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    other, _ = account()
    device = owner.post("/api/devices", json={"name": "Assets", "capabilities": ["notes"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    raw = b"attachment"
    checksum = hashlib.sha256(raw).hexdigest()
    path = "/bridge/notes/assets/" + checksum
    asset = native.post(path, content=raw)
    assert asset.status_code == 200, asset.text
    assert native.post(path, content=raw).json()["id"] == asset.json()["id"]
    assert native.post(path, content=b"wrong").status_code == 409
    assert native.get(path).content == raw
    note = "/bridge/notes/" + str(uuid4())
    body = dict(
        title="Attached",
        body="See attachment",
        revision=0,
        path="Team/Plan.md",
        assets=[dict(path="attachments/" + checksum + ".bin", sha256=checksum)],
    )
    result = native.post(note, json=body)
    assert result.status_code == 200, result.text
    assert native.get(note).json()["note_path"] == "Team/Plan.md"
    assert native.post(note, json=body).json()["note"]["revision"] == 1
    moved = native.post(note, json={**body, "revision": 1, "path": "Archive/Plan.md"}).json()["note"]
    assert moved["revision"] == 2 and moved["note_path"] == "Archive/Plan.md"
    assert native.post(note, json={**body, "revision": 2, "path": "../outside.md"}).status_code == 422
    foreign = other.post("/api/devices", json={"name": "Foreign", "capabilities": ["notes"]}).json()
    reader = TestClient(app, headers={"Authorization": "Bearer " + foreign["token"]})
    assert reader.get(path).status_code == 404


def test_empty_collection_sync_cas_and_scope(isolated_database):
    owner, user = account()
    other, stranger = account()
    device = owner.post("/api/devices", json={"name": "Folders", "capabilities": ["notes"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    route = "/bridge/note-collections"
    assert native.get(route).json() == {"names": []}
    body = dict(before=[], after=["Empty", "Nested/Empty"])
    assert native.post(route, json=body).json()["applied"]
    assert native.post(route, json=body).json()["applied"]
    web = "/api/note-collections?workspace=" + str(user["workspace_id"])
    assert {r["name"] for r in owner.get(web).json()} >= set(body["after"])
    owner.post(web, json={"collection": "Web"})
    assert not native.post(route, json=dict(before=body["after"], after=[])).json()["applied"]
    for bad in ["../escape", "attachments", "/absolute", " bad"]:
        assert native.post(route, json=dict(before=[], after=[bad])).status_code == 422
    assert native.get(route + "?workspace=" + str(stranger["workspace_id"])).status_code == 403
    note = owner.post(
        "/api/documents", json=dict(workspace_id=str(user["workspace_id"]), title="Kept", collection="Empty")
    ).json()
    current = native.get(route).json()["names"]
    assert native.post(route, json=dict(before=current, after=[])).status_code == 409
    assert owner.get("/api/documents/" + note["id"]).status_code == 200
    owner.delete("/api/documents/" + note["id"] + "?revision=1")
    assert native.post(route, json=dict(before=current, after=[])).json()["applied"]


def test_collection_rename_keeps_note_identity_and_content(isolated_database):
    owner, user = account()
    space = str(user["workspace_id"])
    path = "/api/note-collections?workspace=" + space
    owner.post(path, json={"collection": "Old/Empty"})
    note = owner.post(
        "/api/documents", json=dict(workspace_id=space, title="Note", body="Keep", collection="Old/Sub")
    ).json()
    response = owner.patch(path, json=dict(collection="Old", target="New"))
    assert response.status_code == 200, response.text
    updated = owner.get("/api/documents/" + note["id"]).json()
    assert updated["collection"] == "New/Sub" and updated["body"] == "Keep"
    assert updated["revision"] == note["revision"] + 1
    names = {row["name"] for row in owner.get(path).json()}
    assert "New/Empty" in names and "Old/Empty" not in names
    assert owner.patch(path, json=dict(collection="New", target="New/Sub")).status_code == 422
    owner.post(path, json={"collection": "Occupied"})
    assert owner.patch(path, json=dict(collection="New", target="Occupied")).status_code == 409
