import hashlib
from uuid import uuid4

from database import connection
from test_auth import account
from test_photos import upload
from test_projects import collection, create, save
from photo_fixtures import shared_library,revoke,private_owner


def test_photo_material_is_scoped_versioned_and_never_model_context(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, other = account()
    storage=private_owner(user)
    space = collection(owner, "Photo material")["id"]
    photo = upload(owner, storage, "DO_NOT_SEND_TO_MODEL.png")
    original = owner.get("/api/files/" + photo["id"] + "/content")
    assert original.status_code == 200
    original_hash = hashlib.sha256(original.content).hexdigest()
    hidden=upload(stranger,private_owner(other))
    parent = create(owner, space, space, "Material")
    item = create(owner, space, parent["id"], "Analysis", "analysis")
    ref = dict(id=photo["id"], kind="photo", revision=photo["version"], mode="reference")
    # Another account's photo is refused like a missing one (the native material lock answers 403).
    assert save(owner, space, parent, attachments=[{**ref, "id": hidden["id"]}]).status_code in (403, 404)
    assert save(owner, space, parent, attachments=[{**ref, "revision": 999}]).status_code == 409
    assert save(owner, space, parent, attachments=[{**ref, "mode": "copy"}]).status_code == 422
    parent = save(owner, space, parent, attachments=[ref]).json()
    assert parent["attachments"] == [{**ref, "title": photo["name"], "available": True}]
    item = save(owner, space, item, goal="Use only the text I provide.").json()
    endpoint = f"/api/projects/{space}/items/{item['id']}/runs"
    body = dict(revision=item["revision"], request_id=str(uuid4()))
    task = owner.post(endpoint, json=body)
    assert task.status_code == 200, task.text
    assert task.json()["attachments"] == []
    assert photo["id"] not in task.text and photo["name"] not in task.text
    unchanged = owner.get("/api/files/" + photo["id"] + "/content")
    assert unchanged.status_code == 200 and hashlib.sha256(unchanged.content).hexdigest() == original_hash
    assert owner.post("/api/context/preview", json=ref).status_code == 422
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task.json()["id"],))
    replacement = upload(owner, storage, photo["name"], replaces=photo["id"])
    assert replacement["version"] == 2
    # Never silently substitute the new original; check inherited material before queueing.
    response = owner.post(endpoint, json={**body, "request_id": str(uuid4())})
    assert response.status_code == 404
    assert len(owner.get(endpoint).json()) == 1
    # Stale material must remain removable, and must not prevent unrelated note edits.
    assert save(owner, space, parent, notes="Preserved", attachments=parent["attachments"]).status_code == 200
    parent = next(row for row in owner.get(f"/api/projects/{space}").json()["items"] if row["id"] == parent["id"])
    assert save(owner, space, parent, attachments=[]).status_code == 200


def test_photo_material_preserves_reader_boundary_and_bridge_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    reader, user = account()
    space = collection(owner, "Photo project")["id"]
    members = f"/api/project-collections/{space}/members"
    added = owner.put(members, json={"revision": 1, "email": user["email"], "role": "reader"})
    assert added.status_code == 200, added.text
    # The concrete original belongs to another real project with independent membership.
    photo_storage = shared_library(owner, user)
    photo = upload(owner, photo_storage)
    assert reader.get("/api/photos/" + photo["id"]).status_code == 200
    assert reader.get(f"/api/projects/{space}").status_code == 200
    root = owner.get(f"/api/projects/{space}").json()["project"]
    ref = dict(id=photo["id"], kind="photo", revision=1, mode="reference")
    assert save(reader, space, root, attachments=[ref]).status_code == 404
    assert owner.get(f"/api/projects/{space}").json()["project"] == root
    root = save(owner, space, root, attachments=[ref]).json()
    assert reader.get(f"/api/projects/{space}").json()["project"]["attachments"] == root["attachments"]
    # Native clients round-trip server_attachments even without photo-specific UI.
    from test_project_sync import paired

    bridge, _ = paired(owner, ["projects"])
    path = f"/bridge/projects/{space}/items/{space}"
    update = {**root, "notes": "Edited from desktop"}
    response = bridge.post(path, json=update)
    assert response.status_code == 200, response.text
    assert response.json()["attachments"] == [{**ref, "title": "Inhalt nicht mehr verfügbar", "available": False}]
    assert owner.get(f"/api/projects/{space}").json()["project"]["attachments"] == root["attachments"]
    assert bridge.post(path, json=update).json()["revision"] == response.json()["revision"]
    photo_bridge, _ = paired(owner, ["projects", "photos"])
    assert photo_bridge.get(f"/bridge/projects/{space}").json()["project"]["attachments"] == root["attachments"]
    parent = create(owner, space, space, "Plan")
    item = create(owner, space, parent["id"], "Check", "analysis")
    item = save(owner, space, item, goal="Only text").json()
    membership = owner.get(members).json()
    edited = owner.put(members, json={"revision": membership["revision"], "email": user["email"], "role": "editor"})
    assert edited.status_code == 200, edited.text
    assert reader.get(f"/api/projects/{space}").status_code == 200
    revoke(photo_storage, user)
    # Even an editor of the project cannot use a withdrawn original photo.
    assert reader.get("/api/photos/" + photo["id"]).status_code == 404
    assert reader.get(f"/api/projects/{space}").status_code == 200
    assert owner.delete(members + f"/{user['id']}", params={"revision": edited.json()["revision"]}).status_code == 200
    assert reader.get(f"/api/projects/{space}").status_code == 404
    assert (
        reader.post(
            f"/api/projects/{space}/items/{item['id']}/runs",
            json={"revision": item["revision"], "request_id": str(uuid4())},
        ).status_code
        == 404
    )
    assert owner.get(f"/api/projects/{space}/items/{item['id']}/runs").json() == []
    assert reader.get(f"/api/photos/{photo['id']}").status_code == 404
