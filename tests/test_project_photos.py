from uuid import uuid4

from server.db import connection
from test_auth import account
from test_photos import upload
from test_projects import create, save


def test_photo_material_is_scoped_versioned_and_never_model_context(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, other = account()
    space = str(user["workspace_id"])
    photo = upload(owner, space, "DO_NOT_SEND_TO_MODEL.png")
    hidden = upload(stranger, other["workspace_id"])
    parent = create(owner, space, space, "Material")
    item = create(owner, space, parent["id"], "Analysis", "analysis")
    ref = dict(id=photo["id"], kind="photo", revision=photo["version"], mode="reference")
    assert save(owner, space, parent, attachments=[{**ref, "id": hidden["id"]}]).status_code == 404
    assert save(owner, space, parent, attachments=[{**ref, "revision": 999}]).status_code == 409
    assert save(owner, space, parent, attachments=[{**ref, "mode": "copy"}]).status_code == 422
    parent = save(owner, space, parent, attachments=[ref]).json()
    assert parent["attachments"] == [{**ref, "title": photo["name"]}]
    item = save(owner, space, item, goal="Use only the text I provide.").json()
    endpoint = f"/api/projects/{space}/items/{item['id']}/runs"
    body = dict(revision=item["revision"], request_id=str(uuid4()))
    task = owner.post(endpoint, json=body)
    assert task.status_code == 200, task.text
    assert task.json()["attachments"] == []
    assert photo["id"] not in task.text and photo["name"] not in task.text
    assert owner.post("/api/context/preview", params={"workspace": space}, json=ref).status_code == 422
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task.json()["id"],))
    replacement = upload(owner, space, photo["name"], replaces=photo["id"])
    assert replacement["version"] == 2
    # Never silently substitute the new original; check inherited material before queueing.
    response = owner.post(endpoint, json={**body, "request_id": str(uuid4())})
    assert response.status_code == 404
    assert len(owner.get(endpoint).json()) == 1
    # Stale material must remain removable, and must not prevent unrelated note edits.
    assert save(owner, space, parent, notes="Preserved", attachments=parent["attachments"]).status_code == 200
    parent = owner.get(f"/api/projects/{space}").json()["items"][0]
    assert save(owner, space, parent, attachments=[]).status_code == 200


def test_photo_material_preserves_reader_boundary_and_bridge_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    reader, user = account()
    space = owner.post("/api/workspaces", json={"title": "Photo project"}).json()["id"]
    owner.post(f"/api/workspaces/{space}/members", json={"email": user["email"], "role": "reader"})
    photo = upload(owner, space)
    root = owner.get(f"/api/projects/{space}").json()["project"]
    ref = dict(id=photo["id"], kind="photo", revision=1, mode="reference")
    assert save(reader, space, root, attachments=[ref]).status_code == 403
    root = save(owner, space, root, attachments=[ref]).json()
    assert reader.get(f"/api/projects/{space}").json()["project"]["attachments"] == root["attachments"]
    # Native clients round-trip server_attachments even without photo-specific UI.
    from test_project_sync import paired

    bridge, _ = paired(owner, ["projects"])
    path = f"/bridge/projects/{space}/items/{space}"
    update = {**root, "notes": "Edited from desktop"}
    response = bridge.post(path, json=update)
    assert response.status_code == 200, response.text
    assert response.json()["attachments"] == root["attachments"]
    assert bridge.post(path, json=update).json()["revision"] == response.json()["revision"]
    parent = create(owner, space, space, "Plan")
    item = create(owner, space, parent["id"], "Check", "analysis")
    item = save(owner, space, item, goal="Only text").json()
    owner.post(f"/api/workspaces/{space}/members", json={"email": user["email"], "role": "editor"})
    assert reader.get(f"/api/projects/{space}").status_code == 200
    assert owner.delete(f"/api/workspaces/{space}/members/{user['id']}").status_code == 200
    assert (
        reader.post(
            f"/api/projects/{space}/items/{item['id']}/runs",
            json={"revision": item["revision"], "request_id": str(uuid4())},
        ).status_code
        == 403
    )
    assert reader.get(f"/api/photos/{photo['id']}").status_code == 404
