"""A Drive grant can expose a library subtree, never its owner's private annotations."""
import pytest
from fastapi import HTTPException
from database import connection
from photo_fixtures import private_owner
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_auth import account
from test_drive_sharing import endpoint, grant
from test_mobile_audio import scopes
from test_mobile_scopes import paired_mobile
from test_photo_cache import prepared
from test_photos import png, upload
from test_rust_drive_edit import discard

pytestmark = pytest.mark.usefixtures("isolated_database")


def folder(client, name, parent=None):
    return client.post("/api/file-folders", json={"name": name, "parent_id": parent}).json()


def ids(client):
    page = client.get("/api/photos?months=true").json()
    assert sum(m["count"] for m in page["months"]) == len(page["items"])
    return [p["id"] for p in page["items"]]


def test_work_folder_stays_outside_photos():
    anna, _ = account()
    bert, b = account()
    work = folder(anna, "Work")
    logo = anna.post("/api/files", data={"folder": work["id"]},
                     files={"file": ("Logo.png", png(), "image/png")}).json()
    grant(anna, work, b, "folder")
    assert bert.get("/api/files/" + logo["id"] + "/content").content == png()
    assert not ids(bert)
    assert bert.get("/api/photos/" + logo["id"]).status_code == 404
    assert not anna.get(endpoint("folder", work["id"])).json()["photos"]


def test_shared_library_without_personal_library_and_revoke(tmp_path, monkeypatch, drive_tools):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, a = account()
    bert, b = account()
    c, third = account()
    outsider, _ = account()
    pic, jpeg, etag = prepared(anna, a)
    image = pic["id"]
    path = "/api/photos/" + image
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    child = folder(anna, "Lake", root)
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s,taken='2020-05-13' WHERE id=%s", (child["id"], image))
        db.execute("""UPDATE photos SET metadata=metadata||
                      '{"latitude":47,"longitude":9,"make":"Private","captured_source":"name"}'
                      WHERE file_id=%s""", (image,))
    anna.put(path + "/labels", json={"caption": "Secret", "rating": 5, "revision": 0}).raise_for_status()
    anna.put("/api/files/" + image + "/favorite", json={"favorite": True}).raise_for_status()
    share = grant(anna, child, b, "folder")
    grant(anna, child, third, "folder", "editor")
    assert [ids(x) for x in (anna, bert, c, outsider)] == [[image], [image], [image], []]
    assert anna.get(endpoint("folder", child["id"])).json()["photos"]
    detail = bert.get(path).json()
    assert detail["shared_by"] == a["name"] and not detail["can_write"] and not detail["favorite"]
    assert detail["metadata"]["latitude"] == 47 and "Private" not in str(detail)
    assert detail["metadata"]["captured_source"] == "name"
    assert "Secret" not in str(detail) and not bert.get("/api/photos?favorites=true").json()["items"]
    assert bert.get(path + "/preview").content == jpeg
    assert bert.get("/api/photos/thumbnails?ids=" + image).status_code == 200
    archive = "/api/files-zip?folder=" + child["id"]
    reader = "/api/files/" + image
    assert bert.get(archive).status_code == bert.get(reader).status_code == 200
    toggle = "/api/photos/settings/shared/" + child["id"]
    assert outsider.put(toggle, json={"visible": False}).status_code == 404
    bert.put(toggle, json={"visible": False}).raise_for_status()
    assert not ids(bert) and ids(c) == [image] and bert.get(path + "/preview").status_code == 404
    bert.put(toggle, json={"visible": True}).raise_for_status()
    assert ids(bert) == [image]
    task = running(bert, b)
    found = invoke(task, "lumen_files_search", {"kind": "images"})
    assert found[0]["shared_by"] == a["name"] and found[0]["taken"] == "2020-05-13"
    assert "Secret" not in str(found)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s WHERE id=%s",
                   ("Lake " + found[0]["taken"], task["id"]))
    quote = dict(view="turn", conversation=str(task["conversation_id"]), id=str(task["id"]))
    follow = running(bert, b)
    assert "Lake 2020-05-13" in invoke(follow, "lumen_conversation_read", quote)["text"]
    active = running(bert, b)
    assert invoke(active, "lumen_files_search", {"kind": "images"})[0]["id"] == image
    body = {"action": "trash", "files": [{"id": image, "revision": detail["revision"]}]}
    assert bert.post("/api/photos/organize", json=body).status_code == 403
    with connection() as db:
        cursor = db.execute("SELECT max(id) n FROM events").fetchone()["n"]
    anna.delete(endpoint("folder", child["id"]) + "/" + share["id"], params={"revision": 1}).raise_for_status()
    assert not ids(bert)
    with connection(b["id"]) as db:
        notice = db.execute("SELECT payload FROM events WHERE id>%s AND kind='photos.settings'", (cursor,)).fetchone()
        assert notice and notice["payload"] == {}
    for url in [path, path + "/preview", path + "/thumbnail", "/api/photos/thumbnails?ids=" + image,
                reader, reader + "/content", reader + "/content?preview=true", archive, "/api/photos?after=" + image]:
        assert bert.get(url, headers={"If-None-Match": etag}).status_code == 404, url
    with pytest.raises(HTTPException) as refused:
        invoke(running(bert, b), "lumen_conversation_read", quote)
    assert refused.value.status_code == 404
    assert not invoke(follow, "lumen_files_search", {"kind": "images"})
    with pytest.raises(HTTPException) as stopped:
        invoke(active, "lumen_files_search", {"kind": "images"})
    assert (stopped.value.status_code, stopped.value.detail) == (503, "Die Werkzeugverbindung ist beendet.")
    assert c.get(path).json()["can_write"]
    c.post("/api/photos/organize", json=body).raise_for_status()
    assert not ids(anna) and not ids(c)


def test_overlap_upload_move_and_disable():
    anna, a = account()
    bert, b = account()
    photo = upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    child = folder(anna, "Family", root)
    grant(anna, {"id": root, "revision": 1}, b, "folder")
    grant(anna, child, b, "folder")
    new = anna.post("/api/files", data={"folder": child["id"]},
                    files={"file": ("New.png", png(), "image/png")}).json()
    assert ids(bert) == [new["id"], photo["id"]]
    with connection() as db:
        db.execute("UPDATE files SET folder_id=NULL WHERE id=%s", (new["id"],))
    assert ids(bert) == [photo["id"]]
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (b["id"],))
    assert bert.get("/api/photos").status_code in (401, 403)


def test_revocation_between_months_and_page():
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    anna, a = account()
    bert, b = account()
    upload(bert, private_owner(b))
    upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    share = grant(anna, {"id": root, "revision": 1}, b, "folder")
    # Only the page needs imports. Hold it after counting but before reading any details.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute("LOCK TABLE photo_import_items IN ACCESS EXCLUSIVE MODE")
            page = pool.submit(bert.get, "/api/photos?months=true")
            deadline = monotonic() + 10
            while not db.execute("""SELECT 1 FROM pg_locks WHERE relation='photo_import_items'::regclass
                                 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                                 AND NOT granted""").fetchone():
                assert not page.done() and monotonic() < deadline
                sleep(.01)
            anna.delete(endpoint("folder", root) + "/" + share["id"], params={"revision": 1}).raise_for_status()
        response = page.result(timeout=10)
    assert response.status_code == 409 and "months" not in response.json()
    assert len(ids(bert)) == 1


def test_a_picture_is_served_without_reading_every_file(tmp_path, monkeypatch):
    """Each thumbnail, preview and 128 KB block of a video asks this: it must not grow with the library."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, a = account()
    pic, _, _ = prepared(anna, a)
    with connection() as db:
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,folder_id,name,mime,size,sha256)
                      SELECT n.id,n.id,data_owner,author_id,folder_id,n.id::text,mime,size,sha256
                      FROM files,(SELECT gen_random_uuid() id FROM generate_series(1,5000)) n
                      WHERE files.id=%s""", (pic["id"],))
        db.execute("ANALYZE files")
    with connection(a["id"]) as db:
        plan = "\n".join(row["QUERY PLAN"] for row in db.execute(
            "EXPLAIN SELECT f.id FROM lumen_photo_media(ARRAY[%s::uuid],'thumbnail') v "
            "JOIN files f ON f.id=v.saved_from", (pic["id"],)))
    assert "Seq Scan on files f" not in plan, plan


def test_the_anchor_of_a_jump_may_be_the_picture_just_thrown_away():
    anna, a = account()
    editor, e = account()
    photo = upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    grant(anna, {"id": root, "revision": 1}, e, "folder", "editor")
    revision = anna.get("/api/photos/" + photo["id"]).json()["revision"]
    anna.post("/api/photos/organize", json={
        "action": "trash", "files": [{"id": photo["id"], "revision": revision}]}).raise_for_status()
    # The list was on screen with it on top: owner and editor still know the place in time it had.
    for person in (anna, editor):
        for anchor in ("at", "after", "before"):
            response = person.get(f"/api/photos?{anchor}={photo['id']}")
            assert response.status_code == 200 and not response.json()["items"], (anchor, response.text)


def test_hiding_from_a_picture_closes_every_grant_that_shows_it():
    anna, a = account()
    bert, b = account()
    upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    child = folder(anna, "Lake", root)
    grant(anna, {"id": root, "revision": 1}, b, "folder")
    grant(anna, child, b, "folder")
    inner = anna.post("/api/files", data={"folder": child["id"]},
                      files={"file": ("Inner.png", png(), "image/png")}).json()
    shared_folder = bert.get("/api/photos/" + inner["id"]).json()["shared_folder"]
    bert.put("/api/photos/settings/shared/" + shared_folder,
             json={"visible": False, "photo": inner["id"]}).raise_for_status()
    assert not ids(bert)
    # The settings still show and restore one grant at a time.
    bert.put("/api/photos/settings/shared/" + root, json={"visible": True}).raise_for_status()
    assert inner["id"] in ids(bert)


def test_sharing_a_folder_above_the_library_names_photos():
    anna, a = account()
    upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    above, beside = folder(anna, "Above"), folder(anna, "Beside")
    with connection() as db:
        db.execute("UPDATE file_folders SET parent_id=%s WHERE id=%s", (above["id"], root))
    assert anna.get(endpoint("folder", above["id"])).json()["photos"]
    assert not anna.get(endpoint("folder", beside["id"])).json()["photos"]


def test_only_a_picture_of_the_library_is_kept_out_of_later_imports():
    anna, a = account()
    upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    album = folder(anna, "Album", root)
    put = lambda data, **to: anna.post("/api/files", data=to, files={"file": ("P.png", data, "image/png")}).json()
    inside, outside = put(png() + b"in", folder=album["id"]), put(png() + b"out")
    discard(anna, outside)
    discard(anna, inside)
    # Each trash empties its own: Drive the one that was never a photo, Photos the one of the library.
    library = anna.get("/api/photos/settings").json()["libraries"][0]["id"]
    for target in ({"all": True}, {"library": library, "all": True}):
        review = anna.post("/api/drive/trash", json=target)
        assert review.status_code == 200, review.text
        anna.post("/api/drive/trash", json={**target, "confirmation": review.json()["confirmation"]}).raise_for_status()
    with connection() as db:
        kept = [r["sha256"] for r in db.execute("SELECT sha256 FROM photo_import_exclusions")]
    assert kept == [inside["sha256"]]


def test_a_phone_without_photos_still_finds_a_shared_picture(drive_tools):
    anna, a = account()
    upload(anna, private_owner(a), "Shared.png")
    bert, b, _, phone = paired_mobile()
    own = upload(bert, private_owner(b), "Own.png")
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    grant(anna, {"id": root, "revision": 1}, b, "folder")
    scopes(bert, phone, ["drive", "tasks"])
    found = invoke(running(bert, b, phone), "lumen_files_search", {"query": "png"})
    assert [r["name"] for r in found] == ["Shared.png"], (own["id"], found)


def test_a_new_folder_while_reading_keeps_the_list():
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    anna, a = account()
    bert, b = account()
    upload(anna, private_owner(a))
    root = anna.get("/api/photos/settings").json()["libraries"][0]["folder_id"]
    grant(anna, {"id": root, "revision": 1}, b, "folder")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute("LOCK TABLE photo_import_items IN ACCESS EXCLUSIVE MODE")
            page = pool.submit(bert.get, "/api/photos?months=true")
            deadline = monotonic() + 10
            while not db.execute("""SELECT 1 FROM pg_locks WHERE relation='photo_import_items'::regclass
                                 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                                 AND NOT granted""").fetchone():
                assert not page.done() and monotonic() < deadline
                sleep(.01)
            folder(anna, "New", root)
        response = page.result(timeout=10)
    assert response.status_code == 200, response.text
