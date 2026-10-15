from legacy_photo_fixtures import shared_library, revoke
from uuid import uuid4

from test_auth import account
from test_photos import upload


def test_collections_preserve_originals_versions_and_workspace_boundaries(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    reader, guest = account()
    space = shared_library(owner, guest)
    photo = upload(owner, space)
    foreign = upload(reader, guest["workspace_id"])
    response = owner.post("/api/photos/albums", params={"workspace": space}, json={"title": "Holiday"})
    assert response.status_code == 200, response.text
    album = response.json()
    from server.db import connection
    with connection() as db:
        db.execute("INSERT INTO memberships VALUES(%s,%s,'reader')",(user["workspace_id"],guest["id"]))
    route = "/api/photos/albums/" + album["id"]
    assert owner.put(route + "/items", json={"files": [photo["id"]]}).status_code == 200
    assert owner.put(route + "/items", json={"files": [photo["id"]]}).status_code == 200
    assert owner.put(route + "/items", json={"files": [foreign["id"]]}).status_code == 404
    assert reader.put(route + "/items", json={"files": [photo["id"]]}).status_code == 403
    assert reader.post("/api/photos/albums", json={"title": "Personal album"}).status_code == 200
    owner.put(f"/api/files/{photo['id']}/favorite", json={"favorite": True})
    def feed(client=owner, **params):
        r = client.get("/api/photos", params={"workspace": space, **params})
        assert r.status_code == 200, r.text
        return r.json()["items"]
    assert len(feed(album=album["id"])) == 1
    assert len(feed(favorites=True)) == 1
    assert feed(reader, favorites=True) == []
    newer = upload(owner, space, replaces=photo["id"], expected_revision=photo["revision"])
    assert feed(album=album["id"])[0]["id"] == newer["id"]
    assert feed(favorites=True)[0]["id"] == newer["id"]
    trashed = owner.patch("/api/files/" + newer["id"], json={"name": newer["name"], "folder_id": newer["folder_id"], "revision": newer["revision"], "trashed": True}).json()
    assert feed(album=album["id"]) == []
    assert len(feed(trash=True)) == 1
    owner.patch("/api/files/" + newer["id"], json={"name": newer["name"], "folder_id": newer["folder_id"], "revision": trashed["revision"], "trashed": False})
    assert len(feed(album=album["id"])) == 1
    assert owner.delete(route, params={"revision": album["revision"]}).status_code == 409
    album = owner.get(route).json()
    updated = owner.patch(route, json={"title": "Journey", "revision": album["revision"]})
    assert updated.status_code == 200, updated.text
    assert owner.patch(route, json={"title": "Stale", "revision": album["revision"]}).status_code == 409
    revision = updated.json()["revision"]
    assert reader.delete(route, params={"revision": revision}).status_code == 403
    assert owner.delete(route, params={"revision": revision}).status_code == 200
    assert len(feed()) == 1
    assert owner.get(f"/api/files/{newer['id']}/content").status_code == 200
    assert owner.get("/api/photos", params={"workspace": space, "album": album["id"]}).status_code == 404


def test_places_group_only_visible_current_gps_and_filter_the_same_cells(monkeypatch, tmp_path):
    from psycopg.types.json import Jsonb
    from server.db import connection
    from server.worker import execute
    from test_photos import start

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, other = account()
    photo = upload(owner, user["workspace_id"])
    execute(start(owner, photo).json()["id"])
    with connection() as db:
        db.execute("UPDATE photos SET metadata=metadata || %s WHERE file_id=%s", (Jsonb({"latitude": 47.37, "longitude": 8.54}), photo["id"]))
    params = {"workspace": str(user["workspace_id"])}
    response = owner.get("/api/photos/places", params=params)
    assert response.status_code == 200, response.text
    places = response.json()["items"]
    assert len(places) == 1 and places[0]["count"] == 1
    place = places[0]
    assert place["locality"]["country"] == "CH"
    assert place["locality"]["distance_km"] < 2
    found = owner.get("/api/photos", params={**params, "place": place["id"]})
    assert found.status_code == 200, found.text
    assert [f["id"] for f in found.json()["items"]] == [photo["id"]]
    assert owner.get("/api/photos", params={**params, "place": "invalid"}).status_code == 422
    assert stranger.get("/api/photos/places").json()["items"] == []
    assert stranger.get("/api/photos/places", params={"workspace": str(other["workspace_id"])}).json()["items"] == []
    assert owner.get("/api/photos/albums/" + str(uuid4())).status_code == 404
