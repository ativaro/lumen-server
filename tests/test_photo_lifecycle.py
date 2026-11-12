"""Versions keep authored metadata but never inherit old image-derived results."""
from photo_fixtures import private_owner

from copy import deepcopy
from test_auth import account
from test_photos import upload, png, start
from test_photo_discover import result, run
from server import photo_analysis
from server.task_execution import execute
def test_replacement_trash_restore_and_album_removal_keep_the_right_data(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(photo_analysis, "ready", lambda: True)
    monkeypatch.setattr(photo_analysis, "process", lambda *args: deepcopy(result()))
    owner, user = account()
    params = {}
    old = upload(owner, private_owner(user), "Lifecycle.png")
    run(owner, old)
    owner.put(
        f"/api/photos/{old['id']}/labels", json={"caption": "User caption", "rating": 4, "revision": 0}
    ).raise_for_status()
    owner.put(f"/api/files/{old['id']}/favorite", json={"favorite": True}).raise_for_status()
    album = owner.post("/api/photos/albums", params=params, json={"title": "Lifecycle"}).json()
    album_url = "/api/photos/albums/" + album["id"]
    owner.put(album_url + "/items", json={"files": [old["id"]]}).raise_for_status()
    person = owner.get("/api/photos/discover/people", params=params).json()["items"][0]

    new = upload(
        owner,
        private_owner(user),
        "Lifecycle.png",
        data=png(32),
        replaces=old["id"],
        expected_revision=old["revision"],
    )
    assert new["version"] == 2 and new["family"] == old["family"]
    current = owner.get("/api/photos", params={**params, "album": album["id"]}).json()["items"]
    assert len(current) == 1 and current[0]["id"] == new["id"]
    assert current[0]["favorite"] and not current[0]["ready"]
    for suffix in ("", "/thumbnail", "/preview", "/labels"):
        assert owner.get(f"/api/photos/{old['id']}" + suffix).status_code == 404
    assert owner.get(f"/api/photos/{new['id']}/preview").status_code == 404
    assert owner.get(f"/api/photos/{new['id']}/labels").json()["caption"] == "User caption"
    assert owner.get("/api/photos", params={**params, "person": person["id"]}).json()["items"] == []
    assert owner.get("/api/photos", params={**params, "category": "landscape"}).json()["items"] == []
    assert owner.get("/api/photos/discover/people", params=params).json()["items"] == []
    assert owner.get("/api/photos/discover", params=params).json()["analyzed"] == 0
    # Explicit version references still read their immutable original.
    assert owner.get(f"/api/files/{old['id']}/content").content == png()
    assert owner.get(f"/api/files/{new['id']}/content").content == png(32)

    patch = {"name": new["name"], "folder_id": new["folder_id"], "revision": new["revision"], "trashed": True}
    assert owner.patch(f"/api/files/{old['id']}", json=patch).status_code == 409
    trashed = owner.patch(f"/api/files/{new['id']}", json=patch)
    trashed.raise_for_status()
    assert owner.get("/api/photos", params=params).json()["items"] == []
    assert owner.get(album_url).json()["count"] == 0
    assert owner.get("/api/photos", params={**params, "trash": True}).json()["items"][0]["id"] == new["id"]
    assert owner.get(f"/api/photos/{new['id']}/labels").status_code == 404
    assert owner.patch(f"/api/files/{new['id']}", json={**patch, "trashed": False}).status_code == 409
    owner.patch(
        f"/api/files/{new['id']}", json={**patch, "revision": trashed.json()["revision"], "trashed": False}
    ).raise_for_status()
    assert owner.get(album_url).json()["count"] == 1
    assert owner.get(f"/api/photos/{new['id']}/labels").json()["rating"] == 4
    task = start(owner, new).json()
    execute(task["id"])
    assert owner.get(f"/api/tasks/{task['id']}").json()["state"] == "completed"
    assert owner.get(f"/api/photos/{new['id']}").json()["width"] == 32

    owner.put(album_url + "/items", json={"files": [new["id"]], "remove": True}).raise_for_status()
    assert owner.get(album_url).json()["count"] == 0
    assert owner.get(f"/api/files/{new['id']}/content").content == png(32)
    latest_album = owner.get(album_url).json()
    owner.delete(album_url, params={"revision": latest_album["revision"]}).raise_for_status()
    assert owner.get(f"/api/photos/{new['id']}").status_code == 200
