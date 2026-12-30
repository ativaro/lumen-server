from database import DataOwner
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from test_auth import account
from rust_tool_fixture import drive_tools as drive_tools, running as drive_task, invoke as drive_invoke, receipt
import native_tool
from test_project_sync import paired
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
import tool_dispatch as tools
from database import connection
from file_fixtures import immutable_file


def test_drive_search_shared_by_assistant_and_paired_desktop(monkeypatch, tmp_path, isolated_database, drive_tools):
    import paired_mcp as mcp
    from paired_mcp import token_user

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    _, other = account()
    desktop, device = paired(owner, ["drive", "artifacts", "tasks"])
    only = {grant: paired(owner, [grant, "tasks"])[1] for grant in ("drive", "artifacts")}
    _, neither = paired(owner, ["tasks"])
    denied, _ = paired(owner, ["artifacts", "tasks"])

    def create(name, who=user, **kwargs):
        return immutable_file(uuid4(), DataOwner(who['id']), who, name, b"never disclose this body", **kwargs)

    visible = create("Rechnung 100%_Öl.txt")
    create("Rechnung 100abÖl.txt")
    create("Rechnung intern.txt", purpose="context")
    create("Rechnung fremd.txt", other)
    trashed = create("Rechnung Papierkorb.txt")
    old = create("Rechnung alte Version.txt")
    folder = owner.post(
        "/api/file-folders", params={}, json={"name": "Archiv"}
    ).json()
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (folder["id"], visible["id"]))
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (trashed["id"],))
        db.execute("UPDATE files SET current=false WHERE id=%s", (old["id"],))
    task = drive_task(owner, user, device["id"])
    names = {row["name"] for row in tools.catalogue(task)}
    assert "lumen_files_search" in names and "lumen_drive_search" not in names
    for grant, held in only.items():
        run = drive_task(owner, user, held["id"])
        assert "lumen_files_search" in {row["name"] for row in tools.catalogue(run)}, grant
        assert [row["id"] for row in drive_invoke(run, "lumen_files_search", {"query": "100%_öl"})] == [str(visible["id"])], grant
        # The next step of the run checks what it has read; the same grant covers it.
        assert any(step["name"] == "lumen_files_search" for step in tools.history(run)), grant
        assert len(drive_invoke(run, "lumen_files_search", {"query": "Rechnung"})) == 2, grant
        marker = mcp.caller.set(token_user(held["token"]))
        try:
            assert len(mcp.lumen_server_read("lumen_files_search", {"query": "Rechnung"})["result"]) == 2, grant
        finally:
            mcp.caller.reset(marker)
    assert "lumen_files_search" not in {row["name"] for row in tools.catalogue(drive_task(owner, user, neither["id"]))}
    marker = mcp.caller.set(token_user(neither["token"]))
    try:
        with pytest.raises(Exception):
            mcp.lumen_server_read("lumen_files_search", {})
    finally:
        mcp.caller.reset(marker)
    result = drive_invoke(task, "lumen_files_search", {"query": "100%_öl"})
    assert [row["id"] for row in result] == [str(visible["id"])]
    assert set(result[0]) == {"id", "name", "mime", "size", "version", "revision", "folder_id", "updated", "open_url", "download_url", "matches", "total", "match"}
    assert result[0]["total"] == 1 and result[0]["match"] == "words"
    response = desktop.get("/bridge/drive/search", params={"query": "100%_öl"})
    assert response.status_code == 200 and response.json() == [{k:v for k,v in result[0].items() if k not in ("total", "match")}]
    assert len(desktop.get("/bridge/drive/search", params={"query": "Rechnung"}).json()) == 2
    assert denied.get("/bridge/drive/search").status_code == 403
    assert desktop.get("/bridge/drive/search", params={"offset":5001}).status_code == 422
    assert drive_invoke(task, "lumen_files_search", {"offset":5001}) == []
    for params in ({"offset": -1}, {"query": "x" * 201}):
        assert desktop.get("/bridge/drive/search", params=params).status_code == 422
        with pytest.raises(HTTPException) as invalid:
            drive_invoke(task, "lumen_files_search", params)
        assert invalid.value.status_code == 422
    # Paginate the same stable order through both public entry points.
    for i in range(51):
        create(f"Page {i:02d}.txt")
    # The tool body's own page; the dispatcher shortens long answers for the model.
    page = {"query": "Page"}
    first = native_tool.execute(task, "lumen_files_search", page, receipt(task, "lumen_files_search", page))
    second = desktop.get("/bridge/drive/search", params={"query": "Page", "offset": 50}).json()
    assert len(first) == 50 and len(second) == 1
    assert first[0]["total"] == 51 and all(row["match"] == "words" for row in first)
    assert len({r["id"] for r in first + second}) == 51
    # Rights are checked again after discovery, without caching permission grants.
    with connection() as db:
        db.execute(
            "UPDATE devices SET capabilities=ARRAY['tasks']::text[] WHERE id=%s", (UUID(device["id"]),)
        )
    assert desktop.get("/bridge/drive/search").status_code == 403
    with pytest.raises(HTTPException):
        drive_invoke(task, "lumen_files_search", {})


def test_drive_links_open_existing_reader_without_granting_access(monkeypatch, tmp_path, isolated_database, drive_tools):
    from fastapi.testclient import TestClient
    from gateway_app import app
    import paired_mcp as mcp
    from paired_mcp import token_user

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    _, device = paired(owner, ["drive", "artifacts", "tasks"])
    pdf = immutable_file(uuid4(), DataOwner(user['id']), user, "Grize.pdf",
                         b"%PDF-1.7\nSynthetic PDF fixture", mime="application/pdf")
    task = drive_task(owner, user)
    rows = drive_invoke(task, "lumen_files_search", {"query": "Grize"})
    assert len(rows) == 1
    row = rows[0]
    identity = str(pdf["id"])
    assert row["open_url"] == f"/?app=reader&file={identity}"
    assert row["download_url"] == f"/api/files/{identity}/content"
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        assert mcp.lumen_server_read("lumen_files_search", {"query": "Grize"})["result"] == rows
    finally:
        mcp.caller.reset(marker)
    # Following a link checks the current session and file ACL, not possession of the URL.
    for url in (f"/api/files/{identity}", row["download_url"]):
        assert owner.get(url).status_code == 200
        assert stranger.get(url).status_code == 404
        assert TestClient(app).get(url).status_code == 401
    assert owner.get(row["download_url"]).content == b"%PDF-1.7\nSynthetic PDF fixture"
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (pdf["id"],))
    # The earlier run named the trashed file, so its next step is refused; a new run finds nothing.
    with pytest.raises(HTTPException):
        drive_invoke(task, "lumen_files_search", {"query": "Grize"})
    assert drive_invoke(drive_task(owner, user), "lumen_files_search", {"query": "Grize"}) == []
    # Owners retain the existing ability to download their own trashed versions.
    assert stranger.get(row["download_url"]).status_code == 404




def test_an_image_file_comes_with_the_finished_reference_that_shows_it(isolated_database, vault_storage, monkeypatch,
                                                                     tmp_path, drive_tools):
    from test_photo_cache import prepared
    from test_photos import png
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    photo, _, _ = prepared(owner, user)  # in the photo library, with a preview

    def put(name, mime, body=b"Bild"):
        response = owner.post("/api/files", files={"file": (name, body, mime)})
        response.raise_for_status()
        return response.json()["id"]

    plain = put("Bild Diagramm.png", "image/png", png())
    hostile = put("Bild x](evil) ![y`<z>.png", "image/png", png())
    put("Bild Notiz.txt", "text/plain")
    put("Bild Logo.svg", "image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    task = drive_task(owner, user)
    rows = {row["name"]: row for row in drive_invoke(task, "lumen_files_search", {"query": "Bild"})}
    own = f"![](/api/files/{plain}/content?preview=true)[Bild Diagramm.png](/?app=reader&file={plain})"
    assert rows["Bild Diagramm.png"]["picture"] == own
    assert rows["Bild x](evil) ![y`<z>.png"]["picture"] == (
        f"![](/api/files/{hostile}/content?preview=true)[Bild x\\](evil) !\\[y\\`\\<z\\>.png](/?app=reader&file={hostile})")
    assert not [name for name in ("Bild Notiz.txt", "Bild Logo.svg") if "picture" in rows[name]]
    found = {row["id"]: row for row in drive_invoke(task, "lumen_files_search", {"query": "Lake"})}
    shown = f"/api/photos/{photo['id']}/preview"
    assert found[photo["id"]]["picture"] == f"![]({shown})[Lake.png](/?app=reader&file={photo['id']})"
    # The two addresses open with the person's own session and nobody else's.
    for address in (shown, f"/api/files/{plain}/content?preview=true"):
        response = owner.get(address)
        assert response.status_code == 200 and response.headers["content-type"].startswith("image/"), response.text
        assert "attachment" not in response.headers.get("content-disposition", "")
        assert stranger.get(address).status_code in (403, 404)
    info = drive_invoke(task, "lumen_drive_info", {"id": plain})
    assert info["picture"] == own
    with connection() as db:  # a copy in Drive wants a checked storage beside the local one
        db.execute("INSERT INTO storage_classes VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
                   (vault_storage,))
    # A run that has read no file names writes without her yes.
    fresh = drive_task(owner, user)
    copy = drive_invoke(fresh, "lumen_drive_copy", {"id": plain, "revision": info["revision"], "name": "Kopie.png"})
    assert copy["picture"] == f"![](/api/files/{copy['id']}/content?preview=true)[Kopie.png](/?app=reader&file={copy['id']})"


NICE, BERN = (43.7031, 7.2661), (46.948, 7.4474)


def test_photos_are_found_by_who_is_on_them_where_and_the_day_taken(isolated_database, monkeypatch, tmp_path,
                                                                    drive_tools):
    """"Photos of Anna at the sea, summer 2025": the search narrows as Photos does, the model judges the places."""
    from psycopg.types.json import Jsonb
    from test_account_sync import share
    from test_photo_cache import prepared

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    _, other = account()
    people = {}

    def photo(name, taken=None, at=NICE, who="Anna Berg", hidden=False):
        source, _, _ = prepared(owner, user)  # uploaded today, into the photo library
        facts = {"latitude": at[0], "longitude": at[1]} | ({"captured_local": taken} if taken else {})
        with connection() as db:
            db.execute("UPDATE files SET name=%s,taken=%s WHERE id=%s",
                       (name, taken.replace(":", "-", 2) if taken else None, source["id"]))
            db.execute("UPDATE photos SET metadata=metadata||%s WHERE file_id=%s", (Jsonb(facts), source["id"]))
            if who not in people:
                people[who] = uuid4()
                db.execute("INSERT INTO photo_people(id,data_owner,name) VALUES(%s,%s,%s)",
                           (people[who], user["data_owner"], who))
            db.execute("INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding,hidden) "
                       "VALUES(%s,%s,%s,%s,%s,%s,%s)",
                       (uuid4(), user["data_owner"], source["id"], people[who], [0.1, 0.1, 0.2, 0.2], [0.0] * 128, hidden))
        return source

    unknown = photo("Unbekannt.png", who="Unbekannt")
    with connection() as db:
        db.execute("UPDATE files SET updated='2025-07-14T12:00:00Z' WHERE id=%s", (unknown["id"],))
    beach = photo("Strand.png", "2025:07:12 10:00:00")
    photo("Stadt.png", "2025:07:20 09:00:00", at=BERN)
    photo("Winter.png", "2025:01:05 09:00:00")
    photo("Johanna.png", "2025:07:01 09:00:00", who="Johanna")
    photo("Verborgen.png", "2025:07:02 09:00:00", hidden=True)
    binned = photo("Papierkorb.png", "2025:07:03 09:00:00")
    moved = photo("Draussen.png", "2025:07:04 09:00:00")
    # Coordinates no camera writes: such a photo is found like any other and lies nowhere.
    photo("Kaputt.png", "2025:07:05 09:00:00", at=("x", 7.0), who="Johanna")
    photo("Zuweit.png", "2025:07:06 09:00:00", at=(1e12, 7.0), who="Johanna")
    note = immutable_file(uuid4(), DataOwner(user["id"]), user, "Reise.txt", b"Text", mime="text/plain")
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (binned["id"],))
        db.execute("UPDATE files SET folder_id=NULL WHERE id=%s", (moved["id"],))
        db.execute("UPDATE files SET updated='2025-08-31T12:00:00Z' WHERE id=%s", (note["id"],))
        db.execute("INSERT INTO photo_labels(family,data_owner,caption) VALUES(%s,%s,'Abend am Meer')",
                   (beach["family"], user["data_owner"]))

    def find(task, **asked):
        return {row["name"]: row for row in drive_invoke(task, "lumen_files_search", asked)}

    summer = {"from": "2025-06-01", "to": "2025-08-31"}
    task = drive_task(owner, user)
    assert find(task, query="Unbekannt.png")["Unbekannt.png"]["taken"] is None
    assert not find(task, query="Unbekannt.png", **summer)
    found = find(task, person="anna", **summer)
    assert set(found) == {"Strand.png", "Stadt.png"}, found
    row = found["Strand.png"]
    assert (row["taken"], row["people"], row["caption"]) == ("2025-07-12", ["Anna Berg"], "Abend am Meer")
    assert row["place"].endswith(", FR") and found["Stadt.png"]["place"].endswith(", CH")
    # A place as a row names it, its town or its country.
    for place in (row["place"], row["place"].split(",")[0], "fr"):
        assert set(find(task, person="Anna Berg", place=[place], **summer)) == {"Strand.png"}, place
    # The day taken counts for a photo, the day of the last change for any other file; "Am Meer" is in the caption.
    everything = find(task, **summer)
    assert set(everything) == {"Strand.png", "Stadt.png", "Johanna.png", "Verborgen.png", "Kaputt.png", "Zuweit.png",
                               "Reise.txt"}
    assert "place" not in everything["Kaputt.png"] | everything["Zuweit.png"]
    assert set(find(task, kind="docs", **summer)) == {"Reise.txt"}
    assert set(find(task, kind="images", query="meer")) == {"Strand.png"}
    assert set(find(task, folder=beach["folder_id"], person="Anna")) == {"Strand.png", "Stadt.png", "Winter.png"}
    # A name nobody has is said, not answered with nothing; "Ann" is not "Anna".
    for asked, status in (({"person": "Ann"}, 404), ({"person": " "}, 404), ({"place": ["Atlantis"]}, 404),
                          ({"from": "Sommer"}, 422), ({"kind": "videos"}, 422), ({"folder": str(uuid4())}, 404)):
        with pytest.raises(HTTPException) as refused:
            find(drive_task(owner, user), **asked)
        assert refused.value.status_code == status, (asked, refused.value.detail)
    # Drive's own search answers as before: names and words inside, no captions.
    desktop, device = paired(owner, ["drive", "artifacts", "tasks"])
    assert desktop.get("/bridge/drive/search", params={"query": "meer"}).json() == []
    # A computer without Photos learns nothing Photos knows.
    plain = find(drive_task(owner, user, device["id"]), query="Strand")["Strand.png"]
    assert not {"taken", "place", "people", "caption"} & set(plain)
    for asked in ({"person": "Anna"}, {"place": ["fr"]}):
        with pytest.raises(HTTPException) as refused:
            find(drive_task(owner, user, device["id"]), **asked)
        assert refused.value.status_code == 403
    _, photos = paired(owner, ["drive", "artifacts", "tasks", "photos"])
    assert set(find(drive_task(owner, user, photos["id"]), person="Anna", place=["fr"], **summer)) == {"Strand.png"}
    # Where others read the answer, the names of her own library are not even known.
    shared = drive_task(owner, user, destination=share(user, other))
    with pytest.raises(HTTPException) as refused:
        find(shared, person="Anna")
    assert refused.value.status_code == 404
    assert find(shared) == {}


def test_a_city_is_found_by_the_names_its_photos_carry(isolated_database, monkeypatch, tmp_path, drive_tools):
    """A photo carries the nearest town of its cell, in a city often a district: the search says which other names of
    the library lie around the named place, and takes several names, so that Lumen picks what belongs."""
    from psycopg.types.json import Jsonb
    from test_photo_cache import prepared

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    spots = {"Tor.png": (52.5163, 13.3777), "Alex.png": (52.5219, 13.4132), "Kreuzberg.png": (52.4986, 13.4030),
             "Hamburg.png": (53.5511, 9.9937), "Sagrada.png": (41.4036, 2.1744), "Colosseum.png": (41.8902, 12.4922)}
    for name, at in spots.items():
        source, _, _ = prepared(owner, user)
        with connection() as db:
            db.execute("UPDATE files SET name=%s WHERE id=%s", (name, source["id"]))
            db.execute("UPDATE photos SET metadata=metadata||%s WHERE file_id=%s",
                       (Jsonb({"latitude": at[0], "longitude": at[1]}), source["id"]))
            if name == "Kreuzberg.png":
                person = uuid4()
                db.execute("INSERT INTO photo_people(id,data_owner,name) VALUES(%s,%s,'Ben')", (person, user["data_owner"]))
                db.execute("INSERT INTO photo_faces(id,data_owner,file_id,person_id,box,embedding) VALUES(%s,%s,%s,%s,%s,%s)",
                           (uuid4(), user["data_owner"], source["id"], person, [0.1, 0.1, 0.2, 0.2], [0.0] * 128))
    task = drive_task(owner, user)

    def find(**asked):
        return drive_invoke(task, "lumen_files_search", asked)

    def refused(**asked):
        with pytest.raises(HTTPException) as refusal:
            find(**asked)
        assert refusal.value.status_code == 404, refusal.value.detail
        return refusal.value.detail

    town = {row["name"]: row["place"] for row in find()}
    assert town["Alex.png"] == "Berlin, DE" != town["Tor.png"], town
    first = find(place=["Berlin"])
    assert [row["name"] for row in first] == ["Alex.png"]
    around = first[0]["places_nearby"]
    assert sorted(around) == sorted({town["Tor.png"], town["Kreuzberg.png"]}), around
    every = find(place=["Berlin", *around])
    assert {row["name"] for row in every} == {"Alex.png", "Tor.png", "Kreuzberg.png"}
    assert not any("places_nearby" in row for row in every), every
    # A city that names no photo at all is answered with what lies around it, never with „no such name“.
    for city, photo in (("Barcelona", "Sagrada.png"), ("Rome", "Colosseum.png")):
        assert town[photo] in refused(place=[city]), city
    # The same where another condition leaves nothing of the named town.
    assert town["Kreuzberg.png"] in refused(place=["Berlin"], person="Ben")
    assert "Berlin" not in refused(place=["Atlantis"])
