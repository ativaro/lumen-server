from photo_fixtures import seed_previews
"""Same accounts, originals and filters at both gallery boundaries."""

from uuid import uuid4
import pytest

from photo_fixtures import private_owner, shared_library, revoke
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_photos import upload, start
from test_rust_api import auth
import test_photo_import
import test_ownership_migrations

pytest_plugins = ("test_rust_api",)
import_source = test_photo_import.source
legacy_database = test_ownership_migrations.legacy_database


def test_gallery_pages_filters_and_revocation(rust_server):
    owner, user = account()
    guest, other = account()
    project = shared_library(owner, other)
    mine = upload(owner, private_owner(user), "Personal.png")
    common = upload(owner, project, "Shared.png")
    task = start(owner, common).json()
    path = "/api/photos"

    def compare(c, **params):
        expected = c.get(path, params=params)
        got = rust_server.get(path, params=params, headers=auth(c))
        assert got.status_code == expected.status_code, (params, got.text, expected.text)
        if got.is_success:
            assert got.json() == expected.json()
        return got

    assert rust_server.get(path).status_code == 401
    page = compare(owner, limit=1).json()
    assert page["items"][0]["task"]["id"] == task["id"]
    assert compare(owner, limit=1, after=page["next_cursor"]).json()["items"][0]["id"] == mine["id"]
    assert [row["id"] for row in compare(guest).json()["items"]] == [common["id"]]
    for params in (
        {"q": "Personal"},
        {"q": "Ä"},
        {"favorites": "yes"},
        {"trash": "true"},
        {"person": str(uuid4())},
        {"year": 2024},
        {"anniversary": "2024-02-29"},
        {"undated": "true"},
        {"category": "pet"},
        {"digest": mine["sha256"]},
        {"series": "0" * 32},
        {"place": "-15:15"},
    ):
        compare(owner, **params)
    assert compare(guest, after=mine["id"]).status_code == 404
    assert compare(guest, album=str(uuid4())).status_code == 404
    for params in (
        {"limit": 101},
        {"series": "X"},
        {"anniversary": "2025-02-29"},
        {"category": "bogus"},
        {"q": "a" * 201},
        {"after": "invalid"},
    ):
        assert compare(owner, **params).status_code == 422
    revoke(project, other)
    assert not compare(guest).json()["items"]


def test_gallery_mobile_requires_photo_grant(rust_server):
    owner, _, mobile, identity = paired_mobile()
    path = "/api/devices/" + identity + "/data-access"
    for caps, expected in ((["drive"], 403), (["photos"], 200)):
        owner.put(
            path, json={"areas": caps, "revision": owner.get(path).json()["revision"]}
        ).raise_for_status()
        ref = mobile.get("/api/photos")
        assert ref.status_code == expected
        got = rust_server.get("/api/photos", headers=auth(mobile))
        assert got.status_code == expected
        if expected == 200:
            assert got.json() == ref.json()


def test_variants_bytes_range_cache_and_binding(rust_server):
    from server.db import connection
    from test_photo_cache import prepared

    owner, user, mobile, device = paired_mobile()
    stranger, _ = account()
    photo, raw, etag = prepared(owner, user)
    for client in (owner, mobile):
        for kind in ("thumbnail", "preview"):
            path = f"/api/photos/{photo['id']}/{kind}"
            for extra in ({}, {"Range": "bytes=1-5"}, {"If-None-Match": etag}):
                ref = client.get(path, headers=extra)
                got = rust_server.get(path, headers={**auth(client), **extra})
                assert got.status_code == ref.status_code and got.content == ref.content
                assert ref.status_code in (200, 206, 304)
                assert (got.headers["cache-control"], got.headers["vary"], got.headers["etag"]) == (
                    ref.headers["cache-control"],
                    "Cookie",
                    etag,
                )
    assert rust_server.get(path, headers={**auth(stranger), "If-None-Match": etag}).status_code == 404
    assert rust_server.get(f"/api/photos/{photo['id']}/playback", headers=auth(owner)).status_code == 404
    path_grant = "/api/devices/" + device + "/data-access"
    owner.put(
        path_grant, json={"areas": [], "revision": owner.get(path_grant).json()["revision"]}
    ).raise_for_status()
    assert rust_server.get(path, headers={**auth(mobile), "If-None-Match": etag}).status_code == 403
    with connection() as db:
        db.execute("UPDATE photos SET preview_id=thumbnail_id WHERE file_id=%s", (photo["id"],))
        db.execute(
            "UPDATE files SET saved_from=NULL WHERE id=(SELECT preview_id FROM photos WHERE file_id=%s)",
            (photo["id"],),
        )
    assert rust_server.get(path, headers={**auth(owner), "If-None-Match": etag}).status_code == 404


def test_batch_bytes_and_authority(rust_server):
    from test_photo_batches import parts, two
    from test_photo_cache import prepared
    from server.db import connection

    owner, user = account()
    guest, other = account()
    first, second, payload = two(owner, user)
    foreign, _, _ = prepared(guest, other)
    route = "/api/photos/thumbnails"
    photos = [first["id"], second["id"]]

    def get(c, ids):
        return rust_server.get(route, params=[("ids", i) for i in ids], headers=auth(c))

    raw = get(owner, photos)
    original = owner.get(route, params=[("ids", i) for i in photos])
    assert raw.status_code == original.status_code == 200
    assert (
        parts(raw.headers["content-type"], raw.content)
        == parts(original.headers["content-type"], original.content)
        == dict.fromkeys(photos, payload)
    )
    assert raw.headers["cache-control"] == "private, no-store" and raw.headers["vary"] == "Cookie"
    for ids, status in (
        ([], 422),
        (photos + photos, 422),
        (photos + [foreign["id"]], 404),
        ([str(uuid4()) for _ in range(33)], 422),
    ):
        assert get(owner, ids).status_code == status
    assert get(guest, photos).status_code == 404
    task = guest.post(
        "/api/tasks",
        json={"kind": "assistant", "prompt": "Synthetic R09 binding", "idempotency_key": str(uuid4())},
    )
    task.raise_for_status()
    with connection() as db:
        db.execute(
            "UPDATE tasks SET artifact_id=(SELECT thumbnail_id FROM photos WHERE file_id=%s) WHERE id=%s",
            (first["id"], task.json()["id"]),
        )
    assert get(owner, photos).status_code == 403


def test_logout_in_the_middle_of_large_thumbnail_batch(rust_server):
    from server.db import connection

    owner, user = account()
    ids = []
    data = b"private thumbnail frame " * 84000
    for idx in range(8):
        f = upload(owner, private_owner(user), f"batch-large-{idx}.png")
        ids.append(f["id"])
        with connection() as db:
            seed_previews(
                db,
                {
                    "id": uuid4(),
                    "generation": 1,
                    "media_file": f["id"],
                    "data_owner": private_owner(user),
                    "actor_id": user["id"],
                },
                {
                    "metadata": {"width": 16, "height": 12},
                    "images": {"thumbnail": data, "preview": b"preview"},
                },
            )
    h = auth(owner)
    with rust_server.stream(
        "GET", "/api/photos/thumbnails", headers=h, params=[("ids", i) for i in ids]
    ) as response:
        response.raise_for_status()
        chunks = response.iter_bytes(65536)
        first = next(chunks)
        assert b"private thumbnail frame" in first
        owner.post("/api/auth/logout").raise_for_status()
        received = first + b"".join(chunks)
        assert b'{"*":401}' in received and len(received) < len(ids) * len(data)
        assert received.endswith(b"--\r\n")
    assert rust_server.get("/api/photos/thumbnails", headers=h, params={"ids": ids[0]}).status_code == 401


def test_photo_library_settings_reads_follow_membership_and_revisions(rust_server):
    owner, user = account()
    guest, other = account()
    path = "/api/photos/settings"

    def compare(client, **params):
        expected = client.get(path, params=params)
        actual = rust_server.get(path, params=params, headers=auth(client))
        assert actual.status_code == expected.status_code, (actual.text, expected.text)
        if expected.is_success:
            assert actual.json() == expected.json()
        return actual

    assert rust_server.get(path).status_code == 401
    assert compare(owner).json()["can_create"]
    upload(owner, private_owner(user))
    assert not compare(owner).json()["can_create"]
    shared = shared_library(owner, other)
    upload(owner, shared)
    visible = compare(guest).json()["libraries"]
    assert len(visible) == 1 and not visible[0]["can_manage"]
    compare(owner)
    identity = visible[0]["id"]
    compare(guest, library_id=identity)
    assert compare(guest, library_id=str(uuid4())).status_code == 404
    assert compare(owner, library_id="invalid").status_code == 422
    revoke(shared, other)
    assert not compare(guest).json()["libraries"]
    assert compare(guest, library_id=identity).status_code == 404


def test_photo_format_registry_matches_native_and_mobile_access(rust_server):
    owner, _, mobile, identity = paired_mobile()
    path = "/api/photos/formats"
    assert rust_server.get(path).status_code == 401
    assert rust_server.get(path, headers=auth(owner)).json() == owner.get(path).json()
    access = "/api/devices/" + identity + "/data-access"
    assert rust_server.put("/api/photos/settings", json={}, headers=auth(mobile)).status_code == 403
    for caps in (["drive"], ["photos"]):
        owner.put(access, json={"areas": caps, "revision": owner.get(access).json()["revision"]}).raise_for_status()
        expected = mobile.get(path)
        actual = rust_server.get(path, headers=auth(mobile))
        assert actual.status_code == expected.status_code
        if expected.is_success:
            assert actual.json() == expected.json()


def test_photo_library_changes_keep_revisions_folders_and_manager_access(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from test_photo_directory import folder

    owner, user = account()
    path = "/api/photos/settings"
    root = folder(owner, private_owner(user), "Native library")
    body = {"enabled": True, "folder_id": root["id"], "auto_analysis": False, "revision": 0}
    created = rust_server.put(path, json=body, headers=auth(owner))
    assert created.status_code == 200, created.text
    record = created.json()
    assert record["enabled"] and not record["auto_analysis"] and record["revision"] == 1
    assert owner.get(path, params={"library_id": record["id"]}).json() == record
    body.update(library_id=record["id"], revision=1, auto_analysis=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: rust_server.put(path, json=body, headers=auth(owner)), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    current = owner.get(path, params={"library_id": record["id"]}).json()
    assert current["revision"] == 2 and current["auto_analysis"]
    mixed = dict(body, revision=2, auto_analysis=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(rust_server.put, path, json=mixed, headers=auth(owner)),
                 pool.submit(owner.put, path, json=mixed)]
        assert sorted(call.result().status_code for call in calls) == [200, 409]
    assert owner.get(path, params={"library_id": record["id"]}).json()["revision"] == 3
    no_csrf = {k: v for k, v in auth(owner).items() if k != "X-Lumen-CSRF"}
    assert rust_server.put(path, json=mixed, headers=no_csrf).status_code == 403
    assert owner.put(path, json=body).status_code == rust_server.put(path, json=body, headers=auth(owner)).status_code == 409
    for bad in ({"enabled": True}, {"revision": -1}, {"unexpected": True}, {"revision": None}):
        assert rust_server.put(path, json=bad, headers=auth(owner)).status_code == owner.put(path, json=bad).status_code == 422
    guest, other = account()
    project = shared_library(owner, other)
    upload(owner, project)
    shared = guest.get(path).json()["libraries"][0]
    denied = {"library_id": shared["id"], "folder_id": shared["folder_id"], "enabled": False, "revision": shared["revision"]}
    assert owner.get(path).status_code == 200
    assert guest.put(path, json=denied).status_code == rust_server.put(path, json=denied, headers=auth(guest)).status_code == 403


def test_album_pages_covers_and_counts_match_current_visible_files(rust_server):
    from server.db import connection
    from server.task_execution import execute
    owner, user = account()
    outsider, _ = account()
    photo = upload(owner, private_owner(user))
    execute(start(owner, photo).json()["id"])
    album = owner.post("/api/photos/albums", json={"title": "Visible album"}).json()
    owner.put("/api/photos/albums/" + album["id"] + "/items", json={"files": [photo["id"]]}).raise_for_status()

    def compare(client, path, **params):
        expected = client.get(path, params=params)
        actual = rust_server.get(path, params=params, headers=auth(client))
        assert actual.status_code == expected.status_code, (actual.text, expected.text)
        if expected.is_success:
            assert actual.json() == expected.json()
        return actual

    path = "/api/photos/albums"
    assert rust_server.get(path).status_code == 401
    assert compare(owner, path + "/" + album["id"]).json()["covers"] == [photo["id"]]
    assert compare(outsider, path + "/" + album["id"]).status_code == 404
    assert compare(owner, path + "/invalid").status_code == 422
    with connection(user["id"]) as db:
        for _ in range(65):
            db.execute("INSERT INTO photo_albums(id,data_owner,title) VALUES(%s,%s,'Pagination')", (uuid4(), private_owner(user)))
    first = compare(owner, path).json()
    assert len(first["items"]) == 60 and first["next_cursor"]
    second = compare(owner, path, after=first["next_cursor"]).json()
    assert len(second["items"]) == 6 and second["next_cursor"] is None
    assert compare(outsider, path, after=album["id"]).status_code == 404
    assert compare(owner, path, after="invalid").status_code == 422
    for action in ("", "/favorite"):
        if action:
            owner.put("/api/files/" + photo["id"] + action, json={"favorite": True}).raise_for_status()
        compare(owner, "/api/photos/collections")
    owner.patch("/api/files/" + photo["id"], json={"name": photo["name"], "folder_id": photo["folder_id"], "revision": photo["revision"], "trashed": True}).raise_for_status()
    assert compare(owner, path + "/" + album["id"]).json()["count"] == 0
    assert compare(owner, "/api/photos/collections").json()["trash"] == 1


def test_native_album_edits_preserve_photos_and_enforce_revisions(rust_server):
    from photo_fixtures import project_album
    owner, user = account()
    guest, other = account()
    photo = upload(owner, private_owner(user))
    shared = shared_library(owner, other)
    project = project_album(owner, shared, "Shared album")
    base = "/api/photos/albums"
    created = rust_server.post(base, json={"title": "  Native album  "}, headers=auth(owner))
    assert created.status_code == 200, created.text
    album = created.json()
    assert album["title"] == "Native album" and album["revision"] == 1
    path = base + "/" + album["id"]
    body = {"files": [photo["id"], photo["id"]]}
    for _ in range(2):
        assert rust_server.put(path + "/items", json=body, headers=auth(owner)).json() == {"updated": True}
    current = owner.get(path).json()
    assert current["revision"] == 2 and current["count"] == 1
    renamed = rust_server.patch(path, json={"title": "Renamed", "revision": 2}, headers=auth(owner))
    assert renamed.status_code == 200 and renamed.json()["revision"] == 3
    assert owner.patch(path, json={"title": "Stale", "revision": 2}).status_code == 409
    assert rust_server.put(path + "/items", json={"files": [photo["id"], str(uuid4())]}, headers=auth(owner)).status_code == 404
    for payload in ({"files": []}, {"files": [photo["id"]] * 201}, {"files": ["invalid"]}):
        expected = owner.put(path + "/items", json=payload)
        actual = rust_server.put(path + "/items", json=payload, headers=auth(owner))
        assert actual.status_code == expected.status_code == 422
    assert owner.get(path).json()["count"] == 1
    shared_path = base + "/" + project["id"]
    for method, suffix, payload in (("patch", "", {"title": "No", "revision": 1}), ("put", "/items", body)):
        assert getattr(rust_server, method)(shared_path + suffix, json=payload, headers=auth(guest)).status_code == 403
    assert rust_server.delete(path, params={"revision": 2}, headers=auth(owner)).status_code == 409
    assert rust_server.delete(path, params={"revision": 3}, headers=auth(owner)).json() == {"deleted": True}
    assert owner.get(path).status_code == 404
    assert owner.get("/api/files/" + photo["id"] + "/content").status_code == 200
    for title in ("", "   ", "a" * 201, "line\nbreak"):
        assert rust_server.post(base, json={"title": title}, headers=auth(owner)).status_code == owner.post(base, json={"title": title}).status_code == 422
    no_csrf = {k: v for k, v in auth(owner).items() if k != "X-Lumen-CSRF"}
    assert rust_server.post(base, json={"title": "Denied"}, headers=no_csrf).status_code == 403
    assert rust_server.get(shared_path, headers=auth(guest)).status_code == 200
    revoke(shared, other)
    assert rust_server.get(shared_path, headers=auth(guest)).status_code == 404
    assert rust_server.patch(shared_path, json={"title": "Revoked", "revision": 1}, headers=auth(guest)).status_code == 404


def test_native_labels_follow_family_and_reject_stale_or_revoked_writes(rust_server):
    owner, user = account()
    guest, other = account()
    photo = upload(owner, private_owner(user))
    path = "/api/photos/" + photo["id"] + "/labels"
    assert rust_server.get(path, headers=auth(owner)).json() == owner.get(path).json()
    body = {"caption": "Unser Ausflug", "rating": 4, "revision": 0}
    saved = rust_server.put(path, json=body, headers=auth(owner))
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 1
    assert owner.get(path).json() == saved.json()
    assert rust_server.put(path, json=body, headers=auth(owner)).status_code == owner.put(path, json=body).status_code == 409
    for bad in (dict(body, rating=True), dict(body, rating=6), dict(body, caption="x" * 5001)):
        assert rust_server.put(path, json=bad, headers=auth(owner)).status_code == owner.put(path, json=bad).status_code == 422
    long = dict(body, caption="🌄" * 5000, revision=1)
    changed = rust_server.put(path, json=long, headers=auth(owner))
    assert changed.status_code == 200 and changed.json()["caption"] == long["caption"]
    assert guest.get(path).status_code == rust_server.get(path, headers=auth(guest)).status_code == 404
    newer = upload(owner, private_owner(user), photo["name"], data=__import__("test_photos").png(32), replaces=photo["id"])
    new_path = "/api/photos/" + newer["id"] + "/labels"
    assert rust_server.get(new_path, headers=auth(owner)).json() == owner.get(new_path).json()
    assert rust_server.get(path, headers=auth(owner)).status_code == 404
    shared = shared_library(owner, other)
    common = upload(owner, shared)
    shared_path = "/api/photos/" + common["id"] + "/labels"
    assert rust_server.get(shared_path, headers=auth(guest)).status_code == 200
    assert rust_server.put(shared_path, json=body, headers=auth(guest)).status_code == 403
    revoke(shared, other)
    assert rust_server.get(shared_path, headers=auth(guest)).status_code == 404


def test_native_detail_duplicates_and_series_match_visible_current_photos(rust_server):
    from server.db import connection
    from server.task_execution import execute
    from psycopg.types.json import Jsonb
    owner, user = account()
    outsider, _ = account()
    first = upload(owner, private_owner(user), "One.png")
    second = upload(owner, private_owner(user), "Two.png")
    for photo in (first, second):
        execute(start(owner, photo).json()["id"])
    with connection(user["id"]) as db:
        db.execute("UPDATE photos SET metadata=metadata || %s", (Jsonb({"captured_local": "2026:01:02 03:04:05", "make": "Synthetic"}),))

    def compare(client, path, **params):
        expected = client.get(path, params=params)
        actual = rust_server.get(path, params=params, headers=auth(client))
        assert actual.status_code == expected.status_code, (actual.text, expected.text)
        if expected.is_success:
            assert actual.json() == expected.json()
        return actual

    for photo in (first, second):
        compare(owner, "/api/photos/" + photo["id"])
        assert compare(outsider, "/api/photos/" + photo["id"]).status_code == 404
    for kind, maximum in (("duplicates", 64), ("series", 32)):
        path = "/api/photos/" + kind
        page = compare(owner, path).json()
        assert len(page["items"]) == 1 and page["items"][0]["count"] == 2
        assert not compare(outsider, path).json()["items"]
        compare(owner, path, after="a")
        assert compare(owner, path, after="A").status_code == 422
        assert compare(owner, path, after="a" * (maximum + 1)).status_code == 422
    owner.patch("/api/files/" + first["id"], json={"name": first["name"], "revision": first["revision"], "folder_id": first["folder_id"], "trashed": True}).raise_for_status()
    assert compare(owner, "/api/photos/" + first["id"]).status_code == 404
    assert not compare(owner, "/api/photos/duplicates").json()["items"]
    assert not compare(owner, "/api/photos/series").json()["items"]


def test_native_timeline_and_comparison_counters_match_scoped_metadata(rust_server):
    from datetime import datetime, timezone
    from server.db import connection
    from server.task_execution import execute
    from psycopg.types.json import Jsonb
    owner, user = account()
    outsider, _ = account()
    photo = upload(owner, private_owner(user))
    undated = upload(owner, private_owner(user), "Undated.png")
    execute(start(owner, photo).json()["id"])
    day = datetime.now(timezone.utc).date()
    with connection(user["id"]) as db:
        db.execute("UPDATE photos SET metadata=metadata || %s WHERE file_id=%s", (Jsonb({"captured_local": f"{day.year - 1:04}:{day.month:02}:{day.day:02} 10:00:00"}), photo["id"]))
    for zone in ("UTC", "Europe/Zurich", "Asia/Tokyo", "America/New_York"):
        for client in (owner, outsider):
            expected = client.get("/api/photos/timeline", params={"timezone": zone})
            actual = rust_server.get("/api/photos/timeline", params={"timezone": zone}, headers=auth(client))
            assert actual.status_code == expected.status_code == 200
            assert actual.json() == expected.json()
    for params in ({"timezone": "No/Such_Zone"}, {"timezone": "a" * 101}, {"after": 0}, {"after": 10001}):
        expected = owner.get("/api/photos/timeline", params=params)
        actual = rust_server.get("/api/photos/timeline", params=params, headers=auth(owner))
        assert actual.status_code == expected.status_code == 422
    for client in (owner, outsider):
        expected = client.get("/api/photos/comparisons")
        actual = rust_server.get("/api/photos/comparisons", headers=auth(client))
        assert actual.status_code == expected.status_code == 200
        assert actual.json() == expected.json()
    prepare = owner.post("/api/photos/comparisons", json={"request_id": str(uuid4())})
    assert prepare.status_code == 200, prepare.text
    expected = owner.get("/api/photos/comparisons")
    actual = rust_server.get("/api/photos/comparisons", headers=auth(owner))
    assert actual.status_code == 200 and actual.json() == expected.json()
    assert actual.json()["attempted"] >= 1
    assert rust_server.get("/api/photos/timeline").status_code == 401
    assert undated["id"] != photo["id"]


def test_native_bulk_organization_is_atomic_and_keeps_originals(rust_server):
    owner, user = account()
    first = upload(owner, private_owner(user), "One.png")
    second = upload(owner, private_owner(user), "Two.png")
    path = "/api/photos/organize"

    def selection():
        return [{"id": f["id"], "revision": owner.get("/api/files/" + f["id"]).json()["revision"]} for f in (first, second)]

    selected = selection()
    owner.patch("/api/files/" + second["id"], json={"name": second["name"], "folder_id": second["folder_id"], "revision": 1, "trashed": False}).raise_for_status()
    stale = rust_server.post(path, json={"files": selected, "action": "trash"}, headers=auth(owner))
    assert stale.status_code == 409
    assert not owner.get("/api/files/" + first["id"]).json()["trashed"]
    assert rust_server.post(path, json={"files": selection(), "action": "trash"}, headers=auth(owner)).json() == {"updated": 2}
    duplicate = upload(owner, private_owner(user), first["name"])
    failed = rust_server.post(path, json={"files": selection(), "action": "restore"}, headers=auth(owner))
    assert failed.status_code == 409
    assert all(owner.get("/api/files/" + f["id"]).json()["trashed"] for f in (first, second))
    owner.patch("/api/files/" + duplicate["id"], json={"name": duplicate["name"], "folder_id": duplicate["folder_id"], "revision": 1, "trashed": True}).raise_for_status()
    assert rust_server.post(path, json={"files": selection(), "action": "restore"}, headers=auth(owner)).json() == {"updated": 2}
    assert all(owner.get("/api/files/" + f["id"] + "/content").status_code == 200 for f in (first, second))
    album = owner.post("/api/photos/albums", json={"title": "Bulk"}).json()
    body = {"files": selection(), "action": "album-add", "album_id": album["id"]}
    assert rust_server.post(path, json=body, headers=auth(owner)).json() == {"updated": 2}
    assert owner.get("/api/photos/albums/" + album["id"]).json()["count"] == 2
    body["action"] = "album-remove"
    assert rust_server.post(path, json=body, headers=auth(owner)).json() == {"updated": 2}
    assert owner.get("/api/photos/albums/" + album["id"]).json()["count"] == 0
    for bad in ({"files": [], "action": "trash"}, {"files": selection()[:1] * 2, "action": "trash"}, {"files": selection(), "action": "album-add"}):
        assert rust_server.post(path, json=bad, headers=auth(owner)).status_code == owner.post(path, json=bad).status_code == 422


def test_native_bulk_reader_can_reference_but_cannot_change_shared_originals(rust_server):
    owner, _ = account()
    reader, guest = account()
    project = shared_library(owner, guest)
    source = upload(owner, project)
    album = reader.post("/api/photos/albums", json={"title": "References"}).json()
    path = "/api/photos/organize"
    body = {"files": [{"id": source["id"], "revision": source["revision"]}], "action": "album-add", "album_id": album["id"]}
    assert rust_server.post(path, json=body, headers=auth(reader)).json() == {"updated": 1}
    assert reader.get("/api/photos/albums/" + album["id"]).json()["count"] == 1
    body.update(action="trash", album_id=None)
    assert rust_server.post(path, json=body, headers=auth(reader)).status_code == 403
    assert not owner.get("/api/files/" + source["id"]).json()["trashed"]
    headers = auth(owner)
    del headers["X-Lumen-CSRF"]
    assert rust_server.post(path, json=body, headers=headers).status_code == 403
    revoke(project, guest)
    body.update(action="album-add", album_id=album["id"])
    assert rust_server.post(path, json=body, headers=auth(reader)).status_code == 409
    assert reader.get("/api/photos/albums/" + album["id"]).json()["count"] == 0


def test_native_similar_photos_matches_rank_bounds_and_visibility(rust_server):
    from server.db import connection
    from photo_fixtures import seed_previews
    from test_photo_cache import JPEG
    from test_photo_similarity import annotated_image

    owner, user = account()
    stranger, _ = account()
    photos = [upload(owner, private_owner(user), f"Frame-{n}.png", data=annotated_image(n)) for n in range(33)]
    source = photos[-1]
    path = "/api/photos/" + source["id"] + "/similar"

    def compare():
        expected = owner.get(path)
        actual = rust_server.get(path, headers=auth(owner))
        assert actual.status_code == expected.status_code == 200, actual.text
        assert actual.json() == expected.json()
        return actual.json()

    assert compare() == {"prepared": False, "comparable": False, "items": [], "more": False}
    with connection() as db:
        for n, photo in enumerate(photos):
            metadata = {"width": 320, "height": 240, "comparison_version": 1, "comparison_hash": "0" * 128 if photo == source else "1" * (n % 4) + "0" * (128 - n % 4)}
            seed_previews(db, dict(id=uuid4(), generation=1, media_file=photo["id"], data_owner=private_owner(user), actor_id=user["id"]), {"metadata": metadata, "images": dict(thumbnail=JPEG, preview=JPEG)})
    result = compare()
    assert result["prepared"] and result["comparable"] and result["more"] and len(result["items"]) == 30
    assert [p["difference"] for p in result["items"]] == sorted(p["difference"] for p in result["items"])
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (photos[0]["id"],))
        db.execute("UPDATE photos SET metadata=jsonb_set(metadata,'{comparison_hash}','\"malformed\"') WHERE file_id=%s", (photos[1]["id"],))
        db.execute("UPDATE photos SET width=100 WHERE file_id=%s", (photos[2]["id"],))
    assert len(compare()["items"]) == 29
    assert rust_server.get(path, headers=auth(stranger)).status_code == 404
    with connection() as db:
        db.execute("UPDATE photos SET metadata=jsonb_set(metadata,'{comparison_hash}','\"bad\"') WHERE file_id=%s", (source["id"],))
    assert compare() == {"prepared": True, "comparable": False, "items": [], "more": False}


def test_native_discovery_corrections_are_scoped_revision_bound_and_read_back(monkeypatch, tmp_path, rust_server):
    from server import photo_analysis
    from test_photo_discover import run, result
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(photo_analysis, "ready", lambda: True)
    monkeypatch.setattr(photo_analysis, "process", lambda *args: result())
    owner, _ = account()
    reader, guest = account()
    outsider, _ = account()
    project = shared_library(owner, guest)
    first = upload(owner, project)
    second = upload(owner, project, "Second.png")
    run(owner, first)
    monkeypatch.setattr(photo_analysis, "process", lambda *args: result(1))
    run(owner, second)
    base = "/api/photos/discover"

    def compare(client, path, **params):
        expected = client.get(path, params=params)
        actual = rust_server.get(path, params=params, headers=auth(client))
        assert actual.status_code == expected.status_code, (actual.text, expected.text)
        if actual.is_success:
            assert actual.json() == expected.json()
        return actual

    people = compare(owner, base + "/people").json()["items"]
    assert len(people) == 2
    a, b = people
    compare(owner, base + "/people", merge_from=a["id"], after=a["id"])
    path = base + "/people/" + a["id"]
    renamed = rust_server.patch(path, json={"title": "Lena", "revision": a["revision"]}, headers=auth(owner))
    assert renamed.status_code == 200, renamed.text
    assert rust_server.patch(path, json={"title": "Stale", "revision": a["revision"]}, headers=auth(owner)).status_code == 409
    assert rust_server.patch(path, json={"title": "Reader", "revision": a["revision"] + 1}, headers=auth(reader)).status_code == 403
    assert rust_server.patch(path, json={"title": "Other", "revision": 1}, headers=auth(outsider)).status_code == 404
    annotation = base + "/photo/" + first["id"]
    details = compare(owner, annotation).json()
    face = details["faces"][0]
    body = {"previous_person": face["person_id"], "revision": face["revision"], "hidden": True}
    visibility = base + "/faces/" + face["id"] + "/visibility"
    assert rust_server.put(visibility, json=body, headers=auth(owner)).json() == {"hidden": True}
    assert rust_server.put(visibility, json=body, headers=auth(owner)).status_code == 409
    details = compare(owner, annotation).json()
    face = details["faces"][0]
    moved = rust_server.patch(base + "/faces/" + face["id"], json={"previous_person": face["person_id"], "revision": face["revision"]}, headers=auth(owner))
    assert moved.status_code == 200, moved.text
    new_person = moved.json()["person_id"]
    details = compare(owner, annotation).json()
    categories = {"categories": ["food"], "revision": details["analysis"]["revision"]}
    assert rust_server.put(annotation + "/categories", json=categories, headers=auth(owner)).json() == {"revision": 2}
    assert rust_server.put(annotation + "/categories", json=categories, headers=auth(owner)).status_code == 409
    assert rust_server.put(annotation + "/categories", json={"categories": ["bad"], "revision": 2}, headers=auth(owner)).status_code == 422
    assert rust_server.put(annotation + "/categories", json={"categories": ["food"], "revision": 2}, headers=auth(reader)).status_code == 403
    compare(reader, annotation)
    target = compare(owner, base + "/photo/" + second["id"]).json()["faces"][0]
    assert rust_server.post(base + "/people/" + new_person + "/merge", json={"target": target["person_id"], "revision": 2, "target_revision": 999}, headers=auth(owner)).status_code == 409
    merged = rust_server.post(base + "/people/" + new_person + "/merge", json={"target": target["person_id"], "revision": 2, "target_revision": target["revision"]}, headers=auth(owner))
    assert merged.status_code == 200, merged.text
    compare(owner, base + "/people")
    revoke(project, guest)
    assert compare(reader, annotation).status_code == 404
    assert compare(reader, base + "/people").json()["items"] == []


def test_native_discovery_mobile_denies_and_concurrent_rename(monkeypatch, tmp_path, rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from server import photo_analysis
    from test_photo_discover import run, result
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(photo_analysis, "ready", lambda: True)
    monkeypatch.setattr(photo_analysis, "process", lambda *args: result())
    owner, user, mobile, _ = paired_mobile()
    photo = upload(owner, private_owner(user))
    run(owner, photo)
    base = "/api/photos/discover"
    person = owner.get(base + "/people").json()["items"][0]
    path = base + "/people/" + person["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda title: rust_server.patch(path, json={"title": title, "revision": person["revision"]}, headers=auth(owner)).status_code, ("One", "Two")))
    assert sorted(statuses) == [200, 409]
    face = owner.get(base + "/photo/" + photo["id"]).json()["faces"][0]
    for method, path, body in (
        ("get", base + "/people", None),
        ("get", base + "/photo/" + photo["id"], None),
        ("get", "/api/photos/imports", None),
        ("get", "/api/photos/imports/" + str(uuid4()), None),
        ("get", "/api/photos/" + photo["id"] + "/variants", None),
        ("get", "/api/photos/" + photo["id"] + "/text", None),
        ("post", "/api/photos/" + photo["id"] + "/text", {"request_id": str(uuid4())}),
        ("get", "/api/photos/text-recognition", None),
        ("post", "/api/photos/" + photo["id"] + "/prepare", {"revision": 1}),
        ("post", "/api/photos/" + photo["id"] + "/process", {"request_id": str(uuid4())}),
        ("get", "/api/photos/locked", None),
        ("get", "/api/photos/locked/assets", None),
        ("get", "/api/photos/locked/assets/" + str(uuid4()) + "/header", None),
        ("get", "/api/photos/locked/assets/" + str(uuid4()) + "/content", None),
        ("patch", "/api/photos/locked", {"revision": 1, "passkey": {}}),
        ("patch", "/api/photos/locked/assets/" + str(uuid4()), {"revision": 1, "trashed": True}),
        ("patch", base + "/people/" + person["id"], {"title": "Mobile", "revision": 3}),
        ("post", base + "/people/" + person["id"] + "/merge", {"target": str(uuid4()), "revision": 3, "target_revision": 1}),
        ("patch", base + "/faces/" + face["id"], {"previous_person": person["id"], "revision": 3}),
        ("put", base + "/faces/" + face["id"] + "/visibility", {"previous_person": person["id"], "revision": 3, "hidden": True}),
        ("put", base + "/photo/" + photo["id"] + "/categories", {"categories": [], "revision": 1}),
    ):
        options = {"json": body} if body is not None else {}
        assert getattr(rust_server, method)(path, headers=auth(mobile), **options).status_code == 403
    no_csrf = auth(owner)
    del no_csrf["X-Lumen-CSRF"]
    assert rust_server.patch(base + "/people/" + person["id"], json={"title": "No CSRF", "revision": 3}, headers=no_csrf).status_code == 403


def test_native_import_reports_keep_preview_paging_and_account_scope(import_source, rust_server):
    from test_photo_import import scan, image, start
    from server.task_execution import execute
    owner, _, directory, _ = import_source
    other, _ = account()
    for n in range(102):
        (directory / f"Page-{n}.png").write_bytes(image("red"))
    manifest = scan(import_source)
    base = "/api/photos/imports"
    assert rust_server.get(base, headers=auth(owner)).json() == owner.get(base).json()
    assert rust_server.get(base, headers=auth(other)).json() == []
    path = base + "/" + manifest["id"]
    for params in ({}, {"after": 99}, {"after": 106}):
        expected = owner.get(path, params=params).json()
        actual = rust_server.get(path, params=params, headers=auth(owner))
        assert actual.status_code == 200, actual.text
        actual = actual.json()
        for response in (expected, actual):
            response["summary"].sort(key=lambda row: row["state"])
        assert actual == expected
    assert rust_server.get(path, headers=auth(other)).status_code == 404
    assert rust_server.get(path, params={"after": -2}, headers=auth(owner)).status_code == 422
    completed = directory / "completed"
    completed.mkdir()
    (completed / "One.png").write_bytes(image("red"))
    small = scan(import_source, path="completed")
    execute(start(owner, small)["id"])
    path = base + "/" + small["id"]
    actual = rust_server.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(path).json()
    assert actual.json()["task"]["state"] == "completed" and actual.json()["previews_pending"] == 0


def test_native_variant_history_keeps_descendants_and_original_visibility(monkeypatch, tmp_path, rust_server):
    from server.task_execution import execute
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    other, _ = account()
    original = upload(owner, private_owner(user))
    source = original
    for _ in range(2):
        path = "/api/photos/" + source["id"] + "/variants"
        task = owner.post(path, json={"request_id": str(uuid4()), "recipe": {"rotation": 1}})
        assert task.status_code == 200, task.text
        execute(task.json()["id"])
        source = {"id": owner.get(path).json()[0]["file_id"]}
    path = "/api/photos/" + original["id"] + "/variants"
    actual = rust_server.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(path).json() and len(actual.json()) == 2
    assert rust_server.get(path, headers=auth(other)).status_code == 404
    descendant = owner.get("/api/files/" + source["id"]).json()
    owner.patch("/api/files/" + source["id"], json={"name": descendant["name"], "folder_id": descendant["folder_id"], "revision": descendant["revision"], "trashed": True}).raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).json() == owner.get(path).json()


def test_native_locked_folder_metadata_keeps_opaque_keys_paging_and_revisions(monkeypatch, tmp_path, rust_server):
    from copy import deepcopy
    from test_photo_locked import config, envelope
    from server.db import connection
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    other, _ = account()
    base = "/api/photos/locked"
    assert rust_server.get(base, headers=auth(owner)).json() is None
    setup = config()
    initial = owner.post(base, json=setup)
    assert initial.status_code == 200, initial.text
    assert rust_server.get(base, headers=auth(owner)).json() == initial.json()
    assert rust_server.get(base, headers=auth(other)).json() is None
    body = {"revision": 1, "passkey": config()["passkey"]}
    changed = rust_server.patch(base, json=body, headers=auth(owner))
    assert changed.status_code == 200, changed.text
    assert changed.json() == owner.get(base).json() and changed.json()["recovery"] == setup["recovery"]
    assert rust_server.patch(base, json=body, headers=auth(owner)).status_code == 409
    for key, invalid in (("iv", "bad"), ("salt", "AAAA"), ("version", 2), ("ciphertext", "!")):
        bad = deepcopy(body)
        bad["revision"] = 2
        bad["passkey"][key] = invalid
        assert rust_server.patch(base, json=bad, headers=auth(owner)).status_code == 422
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    for _ in range(32):
        path = base + "/assets/" + str(uuid4())
        assert owner.put(path, content=envelope(), headers={"Content-Type": "application/octet-stream"}).status_code == 200
    first = rust_server.get(base + "/assets", headers=auth(owner))
    assert first.status_code == 200, first.text
    assert first.json() == owner.get(base + "/assets").json()
    after = first.json()["next_cursor"]
    assert after and len(first.json()["items"]) == 30
    assert rust_server.get(base + "/assets", params={"after": after}, headers=auth(owner)).json() == owner.get(base + "/assets", params={"after": after}).json()
    asset = first.json()["items"][0]
    path = base + "/assets/" + asset["id"]
    assert rust_server.patch(path, json={"trashed": True, "revision": asset["revision"]}, headers=auth(owner)).json() == {"id": asset["id"], "trashed": True, "revision": 2}
    assert rust_server.patch(path, json={"trashed": False, "revision": 1}, headers=auth(owner)).status_code == 409
    assert rust_server.get(base + "/assets", params={"trash": True}, headers=auth(owner)).json() == owner.get(base + "/assets", params={"trash": True}).json()
    assert owner.get(path + "/content").content == envelope()
    assert rust_server.patch(path, json={"trashed": True, "revision": 2}, headers=auth(other)).status_code == 404
    assert rust_server.patch(path, json={"trashed": False, "revision": 2}, headers=auth(owner)).json() == {"id": asset["id"], "trashed": False, "revision": 3}
    assert owner.get(path + "/content").content == envelope()
    owner_before = owner.get(base).json()
    no_csrf = auth(owner)
    del no_csrf["X-Lumen-CSRF"]
    assert rust_server.patch(base, json={"revision": 2, "passkey": config()["passkey"]}, headers=no_csrf).status_code == 403
    assert owner.get(base).json() == owner_before
    other.post(base, json=config()).raise_for_status()
    assert rust_server.get(base + "/assets", params={"after": asset["id"]}, headers=auth(other)).status_code == 404


def test_native_locked_envelopes_keep_prefix_ranges_and_live_authority(rust_server):
    from test_photo_locked import config, envelope
    from server.db import connection
    owner, _ = account()
    other, _ = account()
    owner.post("/api/photos/locked", json=config()).raise_for_status()
    with connection() as db:
        db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    path = "/api/photos/locked/assets/" + str(uuid4())
    owner.put(path, content=envelope(), headers={"Content-Type": "application/octet-stream"}).raise_for_status()
    for kind in ("header", "content"):
        for extra in ({}, {"Range": "bytes=5-10"}, {"Range": "bytes=-20"}):
            actual = rust_server.get(path + "/" + kind, headers={**auth(owner), **extra})
            expected = owner.get(path + "/" + kind, headers=extra)
            assert actual.status_code == expected.status_code, (actual.text, expected.text)
            assert actual.content == expected.content
            assert actual.headers["cache-control"] == "no-store"
        assert rust_server.get(path + "/" + kind, headers=auth(other)).status_code == 404
        assert rust_server.get(path + "/" + kind).status_code == 401
    revoked = auth(owner)
    owner.post("/api/auth/logout").raise_for_status()
    assert rust_server.get(path + "/content", headers=revoked).status_code == 401


def test_native_latest_photo_text_keeps_public_task_and_original_scope(rust_server):
    from pathlib import Path
    from server.task_execution import execute
    owner, user = account()
    other, _ = account()
    photo = upload(owner, private_owner(user), data=Path("tests/fixtures/photo-ocr.png").read_bytes())
    path = "/api/photos/" + photo["id"] + "/text"
    assert rust_server.get(path, headers=auth(owner)).json() is None
    task = owner.post(path, json={"request_id": str(uuid4())})
    assert task.status_code == 200, task.text
    for completed in (False, True):
        if completed:
            execute(task.json()["id"])
        actual = rust_server.get(path, headers=auth(owner))
        assert actual.status_code == 200, actual.text
        assert actual.json() == owner.get(path).json()
    assert "Lumen Workshop" in actual.json()["result"] and actual.json()["state"] == "completed"
    assert not {"data_owner", "owner_user_id", "owner_project_id", "photo_background"}.intersection(actual.json())
    assert rust_server.get(path, headers=auth(other)).status_code == 404
    owner.patch("/api/files/" + photo["id"], json={"name": photo["name"], "folder_id": photo["folder_id"], "revision": 1, "trashed": True}).raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).status_code == 404


def test_native_ocr_capabilities_match_the_installed_engine(rust_server):
    owner, _ = account()
    path = "/api/photos/text-recognition"
    actual = rust_server.get(path, headers=auth(owner))
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(path).json()
    assert rust_server.get(path).status_code == 401


def test_native_ocr_request_keeps_receipt_worker_result_and_source_checks(rust_server):
    from pathlib import Path
    from server.task_execution import execute
    from server.db import connection
    owner, user = account()
    other, _ = account()
    photo = upload(owner, private_owner(user), "Été 😀.png", data=Path("tests/fixtures/photo-ocr.png").read_bytes())
    path = "/api/photos/" + photo["id"] + "/text"
    body = {"request_id": str(uuid4())}
    preview = rust_server.post("/api/photos/" + photo["id"] + "/process", json={"request_id": str(uuid4())}, headers=auth(owner))
    assert preview.status_code == 200, preview.text
    created = rust_server.post(path, json=body, headers=auth(owner))
    assert created.status_code == 200, created.text
    assert created.json() == owner.post(path, json=body).json()
    assert created.json()["kind"] == "photo_ocr"
    assert created.json()["id"] != preview.json()["id"]
    execute(created.json()["id"])
    replay = rust_server.post(path, json=body, headers=auth(owner))
    assert replay.status_code == 200 and replay.json() == owner.post(path, json=body).json()
    assert replay.json()["state"] == "completed" and "Lumen Workshop" in replay.json()["result"], replay.json().get("error")
    assert rust_server.post(path, json=body, headers=auth(other)).status_code == 404
    second = upload(owner, private_owner(user), "Other.png")
    assert rust_server.post("/api/photos/" + second["id"] + "/text", json=body, headers=auth(owner)).status_code == 409
    with connection() as db:
        db.execute("UPDATE files SET mime='video/mp4' WHERE id=%s", (second["id"],))
    denied = rust_server.post("/api/photos/" + second["id"] + "/text", json={"request_id": str(uuid4())}, headers=auth(owner))
    assert denied.status_code == 422


def test_native_ocr_missing_engine_fails_without_queuing(monkeypatch, request, tmp_path):
    from server.db import connection
    monkeypatch.setenv("LUMEN_PHOTO_OCR_BIN", str(tmp_path / "missing-tesseract"))
    native = request.getfixturevalue("rust_server")
    owner, user = account()
    photo = upload(owner, private_owner(user))
    path = "/api/photos/" + photo["id"] + "/text"
    body = {"request_id": str(uuid4())}
    assert native.get("/api/photos/text-recognition", headers=auth(owner)).json() == {"ready": False, "languages": ["deu", "eng"]}
    assert native.post(path, json=body, headers=auth(owner)).status_code == owner.post(path, json=body).status_code == 503
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE media_file=%s", (photo["id"],)).fetchone()["n"] == 0


def test_native_preview_requests_keep_receipts_legacy_retry_and_worker_handoff(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from server.db import connection
    from server.task_execution import execute
    owner, user = account()
    photo = upload(owner, private_owner(user), "Été 😀.png")
    path = "/api/photos/" + photo["id"]
    body = {"request_id": str(uuid4())}
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(lambda: rust_server.post(path + "/process", json=body, headers=auth(owner)))
        b = pool.submit(lambda: owner.post(path + "/process", json=body))
        native, legacy = a.result(), b.result()
    assert native.status_code == legacy.status_code == 200, (native.text, legacy.text)
    assert native.json() == legacy.json()
    identity = native.json()["id"]
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s", (identity,)).fetchone()["n"] == 1
    execute(identity)
    replay = rust_server.post(path + "/process", json=body, headers=auth(owner))
    assert replay.status_code == 200 and replay.json() == owner.post(path + "/process", json=body).json()
    assert replay.json()["state"] == "completed", replay.json().get("error")
    artifact = owner.get("/api/files/" + replay.json()["artifact_id"] + "/content")
    assert artifact.status_code == 200 and artifact.content == replay.json()["result"].encode()
    assert rust_server.post(path + "/prepare", json={"revision": 1}, headers=auth(owner)).json() == {"ready": True, "task": None}
    changed = owner.patch("/api/files/" + photo["id"], json={"name": "Renamed.png", "folder_id": photo["folder_id"], "revision": 1, "trashed": False})
    assert changed.status_code == 200, changed.text
    assert rust_server.post(path + "/process", json=body, headers=auth(owner)).status_code == 409


@pytest.mark.parametrize("kind,prefix,suffix,key_prefix", [
    ("photo_process", "Fotovorschau erstellen", "/process", "photo"),
    ("photo_ocr", "Text aus Foto erkennen", "/text", "photo-ocr"),
])
def test_native_photo_request_rejects_receipt_created_before_cutover(legacy_database, request, kind, prefix, suffix, key_prefix, monkeypatch):
    # Readiness is checked before the receipt; any executable satisfies it here.
    monkeypatch.setenv("LUMEN_PHOTO_BIN", "/usr/bin/true")
    monkeypatch.setenv("LUMEN_PHOTO_OCR_BIN", "/usr/bin/true")
    from fastapi.testclient import TestClient
    from server.app import app
    from server.identity import digest
    import hashlib
    import json
    from test_ownership_migrations import seed_legacy
    db = legacy_database
    seeded = seed_legacy(db)
    photo, task, request_id = seeded.files[0], uuid4(), uuid4()
    token, csrf = str(uuid4()), str(uuid4())
    name = "Été 😀.png"
    prompt, key = prefix + ": " + name, key_prefix + ":" + str(request_id)
    # The pre-cutover preimage named the old owner; replaying it is no longer recognized.
    preimage = dict(prompt=prompt, kind=kind, target="server", context_ids=[], idempotency_key=key,
                    media_file=str(photo), workspace_id=str(seeded.scopes[0]))
    fingerprint = hashlib.sha256(json.dumps(preimage, sort_keys=True).encode()).hexdigest()
    db.execute("UPDATE files SET name=%s,mime='image/png',folder_id=%s WHERE id=%s", (name, seeded.folders[0], photo))
    db.execute("INSERT INTO sessions(token_hash,user_id,csrf,expires) VALUES(%s,%s,%s,now()+interval '1 hour')", (digest(token), seeded.owner, csrf))
    db.execute("INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,idempotency_key,request_hash,conversation_id,media_file,tools_enabled,state) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,false,'completed')", (task, seeded.scopes[0], seeded.owner, prompt[:100], prompt, kind, key, fingerprint, task, photo))
    from test_rust_api import migrate as migrate_all
    db.close()  # The real operator guard also requires the synthetic seed client to disconnect.
    migrate_all(ownership_cutover=True)
    # Start against the current schema only after the isolated historical fixture was preserved.
    native = request.getfixturevalue("rust_server")
    owner = TestClient(app)
    owner.cookies.set("lumen_session", token)
    owner.headers.update({"Origin": "http://testserver", "X-Lumen-CSRF": csrf})
    path = "/api/photos/" + str(photo) + suffix
    response = native.post(path, json={"request_id": str(request_id)}, headers=auth(owner))
    assert response.status_code == 409, response.text
    assert response.json() == {"detail": "Auftrags-ID wurde bereits anders verwendet."}
    from server.db import connection
    with connection() as current:
        stored = current.execute("SELECT request_hash,state FROM tasks WHERE id=%s", (task,)).fetchone()
        assert (stored["request_hash"], stored["state"]) == (fingerprint, "completed")
        assert current.execute("SELECT count(*) n FROM tasks WHERE idempotency_key=%s", (key,)).fetchone()["n"] == 1


def test_native_prepare_is_revision_bound_reuses_active_work_and_denies_readers(rust_server):
    from server.db import connection
    owner, user = account()
    reader, guest = account()
    target = shared_library(owner, guest)
    photo = upload(owner, target)
    path = "/api/photos/" + photo["id"]
    assert rust_server.post(path + "/prepare", json={"revision": 2}, headers=auth(owner)).status_code == 409
    first = rust_server.post(path + "/prepare", json={"revision": 1}, headers=auth(owner))
    assert first.status_code == 200, first.text
    assert not first.json()["ready"] and first.json()["task"]["state"] == "queued"
    assert first.json() == owner.post(path + "/prepare", json={"revision": 1}).json()
    ongoing = rust_server.post(path + "/process", json={"request_id": str(uuid4())}, headers=auth(owner))
    assert ongoing.status_code == 200, ongoing.text
    assert ongoing.json()["id"] == first.json()["task"]["id"]
    for suffix, body in (("/prepare", {"revision": 1}), ("/process", {"request_id": str(uuid4())})):
        assert rust_server.post(path + suffix, json=body, headers=auth(reader)).status_code == 403
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE media_file=%s", (photo["id"],)).fetchone()["n"] == 1
    revoke(target, guest)
    assert rust_server.post(path + "/process", json={"request_id": str(uuid4())}, headers=auth(reader)).status_code == 404


def test_native_preview_limits_preserve_replay_and_cancel_frees_capacity(monkeypatch, request):
    from server.db import connection
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "2")
    native = request.getfixturevalue("rust_server")
    owner, user = account()
    photos = [upload(owner, private_owner(user), f"Limit-{n}.png") for n in range(3)]
    bodies = [{"request_id": str(uuid4())} for _ in photos]
    paths = ["/api/photos/" + photo["id"] + "/process" for photo in photos]
    created = [native.post(paths[n], json=bodies[n], headers=auth(owner)) for n in range(2)]
    assert all(response.status_code == 200 for response in created), [response.text for response in created]
    assert native.post(paths[2], json=bodies[2], headers=auth(owner)).status_code == 429
    assert owner.post(paths[2], json=bodies[2]).status_code == 429
    assert native.post(paths[0], json=bodies[0], headers=auth(owner)).json()["id"] == created[0].json()["id"]
    owner.post("/api/tasks/" + created[0].json()["id"] + "/cancel").raise_for_status()
    assert native.post(paths[2], json=bodies[2], headers=auth(owner)).status_code == 200
    no_csrf = auth(owner)
    del no_csrf["X-Lumen-CSRF"]
    assert native.post(paths[0], json={"request_id": str(uuid4())}, headers=no_csrf).status_code == 403
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s", (user["id"],)).fetchone()["n"] == 3


def test_native_discovery_and_editing_capabilities_match_current_libraries(monkeypatch, tmp_path, request):
    from server import photo_analysis, photo_edit_models
    from server.db import connection
    from pathlib import Path
    model_root = tmp_path / 'models'; model_root.mkdir()
    import sys
    interpreter = Path(sys.executable)
    monkeypatch.setenv('LUMEN_PHOTO_AI_PYTHON', str(interpreter))
    monkeypatch.setenv('LUMEN_PHOTO_MODELS', str(model_root))
    monkeypatch.setenv('LUMEN_PHOTO_EDIT_MODELS', str(model_root))
    rust = request.getfixturevalue('rust_server')
    owner, user = account(); other, _ = account()
    first=upload(owner, private_owner(user))
    upload(other, private_owner(other.get('/api/me').json()['user']))
    def compare():
        for path in ('/api/photos/discover','/api/photos/editing'):
            expected=owner.get(path);got=rust.get(path,headers=auth(owner))
            assert got.status_code==expected.status_code==200, got.text
            assert got.json()==expected.json(), (got.json(),expected.json())
    compare()
    for name in {*photo_analysis.MODEL_FILES,*photo_edit_models.MODEL_FILES}: (model_root/name).touch()
    compare()
    with connection() as db: db.execute("INSERT INTO service_health(name) VALUES('photos-producer-paused') ON CONFLICT(name) DO UPDATE SET seen=now()")
    compare()
    task=owner.post('/api/photos/discover/analyze/'+first['id'],json={'request_id':str(uuid4())})
    task.raise_for_status()
    compare()
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',error='Synthetic stopped inference' WHERE id=%s",(task.json()['id'],))
        db.execute('UPDATE photo_libraries SET auto_analysis=false WHERE data_owner=%s',(private_owner(user),))
    compare()
    assert rust.get('/api/photos/discover').status_code==401


def test_native_foreground_analysis_shares_receipts_and_publishes(monkeypatch, tmp_path, request):
    from server import photo_analysis, task_execution
    from server.db import connection
    model_root=tmp_path/'models';model_root.mkdir()
    import sys
    interpreter=sys.executable
    monkeypatch.setenv('LUMEN_PHOTO_AI_PYTHON',str(interpreter))
    monkeypatch.setenv('LUMEN_PHOTO_MODELS',str(model_root))
    for name in photo_analysis.MODEL_FILES:(model_root/name).touch()
    monkeypatch.setattr(photo_analysis,'process',lambda *_:{'faces':[],'categories':[]})
    rust=request.getfixturevalue('rust_server');owner,user=account();other,_=account()
    photo=upload(owner,private_owner(user));path='/api/photos/discover/analyze/'+photo['id'];body={'request_id':str(uuid4())}
    task=rust.post(path,json=body,headers=auth(owner));assert task.status_code==200,task.text
    assert owner.post(path,json=body).json()['id']==task.json()['id']
    assert rust.post(path,json={'request_id':str(uuid4())},headers=auth(owner)).json()['id']==task.json()['id']
    assert rust.post(path,json=body,headers=auth(other)).status_code==404
    with connection() as db: assert db.execute('SELECT count(*) n FROM outbox WHERE task_id=%s',(task.json()['id'],)).fetchone()['n']==1
    task_execution.execute(task.json()['id'])
    assert owner.get('/api/tasks/'+task.json()['id']).json()['state']=='completed', owner.get('/api/tasks/'+task.json()['id']).json().get('error')
    assert rust.get('/api/photos/discover',headers=auth(owner)).json()==owner.get('/api/photos/discover').json()
    assert rust.post(path,json=body,headers=auth(owner)).json()['id']==task.json()['id']


def test_native_analysis_rechecks_shared_rights_and_missing_models(monkeypatch, tmp_path, request):
    from photo_fixtures import set_role
    owner,user=account();guest,other=account();project=shared_library(owner,other)
    photo=upload(owner,project);path='/api/photos/discover/analyze/'+photo['id'];body={'request_id':str(uuid4())}
    monkeypatch.setenv('LUMEN_PHOTO_MODELS',str(tmp_path/'unconfigured'))
    rust=request.getfixturevalue('rust_server')
    assert rust.post(path,json=body,headers=auth(owner)).status_code==503
    assert rust.post(path,json=body,headers=auth(guest)).status_code==403
    overview=rust.get('/api/photos/discover',headers=auth(guest));assert overview.json()==guest.get('/api/photos/discover').json()
    assert overview.json()['analysis']['read_only']==1
    set_role(owner,project,other,'editor')
    assert rust.post(path,json=body,headers=auth(guest)).status_code==503
    revoke(project,other)
    assert rust.get('/api/photos/discover',headers=auth(guest)).json()['total']==0
    assert rust.post(path,json=body,headers=auth(guest)).status_code==404


@pytest.mark.parametrize('recipe', [
    {}, {'brightness':12.5}, {'x':0.000001,'width':99.0}, {'x':-0.0,'warmth':0.0},
    {'x':1e-300,'width':90}, {'operation':'mask','marks':[{'x':5e-7,'y':20.0,'radius':0.5,'visible':True}]},
    {'flip_horizontal':True,'warmth':2.5,'straighten':-0.5},
    {'brightness':'12.5','rotation':1.0,'flip_horizontal':'yes'},
    {'x':False,'brightness':True},
])
def test_native_edit_recipes_match_python_receipts_and_existing_worker(monkeypatch, tmp_path, rust_server, recipe):
    from server.task_execution import execute
    owner,user=account();photo=upload(owner,private_owner(user));path='/api/photos/'+photo['id']+'/variants';body={'request_id':str(uuid4()),'recipe':recipe}
    task=rust_server.post(path,json=body,headers=auth(owner));assert task.status_code==200,task.text
    legacy=owner.post(path,json=body);assert legacy.status_code==200,legacy.text
    assert legacy.json()==task.json()
    assert rust_server.post(path,json=body,headers=auth(owner)).json()['id']==task.json()['id']
    if recipe.get('operation','basic')=='basic':
        execute(task.json()['id']);done=owner.get('/api/tasks/'+task.json()['id']).json();assert done['state']=='completed',done['error']
        assert owner.get('/api/files/'+photo['id']+'/content').content.startswith(b'\x89PNG')


@pytest.mark.parametrize('recipe',[{'x':50,'width':51},{'operation':'cutout','rotation':1},{'operation':'mask'}, {'marks':[{'x':1,'y':1,'radius':1,'visible':True}]},{'strength':2},{'marks':[{'x':1,'y':1,'radius':0,'visible':True}]},{'unknown':True}])
def test_native_edit_rejects_invalid_recipes_before_task_creation(rust_server,recipe):
    from server.db import connection
    owner,user=account();photo=upload(owner,private_owner(user));path='/api/photos/'+photo['id']+'/variants';body={'request_id':str(uuid4()),'recipe':recipe}
    assert owner.post(path,json=body).status_code==422
    rejected=rust_server.post(path,json=body,headers=auth(owner));assert rejected.status_code==422
    with connection() as db:assert db.execute("SELECT count(*) n FROM tasks WHERE media_file=%s",(photo['id'],)).fetchone()['n']==0


def test_native_locked_setup_and_deposit_keep_ciphertext_and_private_scope(rust_server):
    from test_photo_locked import config,deposit_config
    from copy import deepcopy
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    owner,user=account();other,_=account();setup=config();setup['deposit']=deposit_config();base='/api/photos/locked'
    created=rust_server.post(base,json=setup,headers=auth(owner));assert created.status_code==200,created.text
    assert created.json()==owner.get(base).json()
    assert rust_server.post(base,json=setup,headers=auth(owner)).status_code==409
    assert rust_server.get(base,headers=auth(other)).json() is None
    assert owner.get(base).json()['deposit']==setup['deposit']
    collision=rust_server.post(base,json=setup,headers=auth(other));assert collision.status_code==409
    another,unused=account();initial=rust_server.post(base,json=config(),headers=auth(another));assert initial.status_code==200
    body={'revision':initial.json()['revision'],'deposit':deposit_config()};path=base+'/deposit'
    changed=rust_server.put(path,json=body,headers=auth(another));assert changed.status_code==200,changed.text
    assert changed.json()==another.get(base).json()
    assert rust_server.put(path,json={**body,'revision':changed.json()['revision']},headers=auth(another)).status_code==409
    no_csrf=auth(owner);del no_csrf['X-Lumen-CSRF']
    assert rust_server.post(base,json=setup,headers=no_csrf).status_code==403
    for part,field in [('recovery','iv'),('passkey','credential'),('deposit','public_key')]:
        invalid=deepcopy(setup);invalid[part][field]=''
        rejected=rust_server.post(base,json=invalid,headers=auth(other));assert rejected.status_code==422
    for part in ('recovery','passkey','deposit'):
        invalid=deepcopy(setup);invalid[part]['unknown']=True
        assert rust_server.post(base,json=invalid,headers=auth(other)).status_code==422
    racer,unused=account();gate=Barrier(2);body=config()
    def create(native):
        gate.wait()
        return rust_server.post(base,json=body,headers=auth(racer)) if native else racer.post(base,json=body)
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows=list(pool.map(create,(True,False)))
    assert sorted(x.status_code for x in rows)==[200,409]
    assert rust_server.get(base,headers=auth(racer)).json()==racer.get(base).json()


def test_native_locked_upload_is_opaque_immutable_and_python_readable(rust_server):
    from test_photo_locked import config,envelope
    from server.db import connection
    owner,user=account();other,_=account();owner.post('/api/photos/locked',json=config()).raise_for_status()
    with connection() as db:db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    path='/api/photos/locked/assets/'+str(uuid4());headers={**auth(owner),'Content-Type':'application/octet-stream'};raw=envelope()
    response=rust_server.put(path,content=raw,headers=headers);assert response.status_code==200,response.text
    assert owner.get(path+'/content').content==raw
    assert rust_server.get(path+'/header',headers=auth(owner)).content==raw[:88]
    assert owner.put(path,content=raw,headers={'Content-Type':'application/octet-stream'}).json()==response.json()
    assert rust_server.put(path,content=raw,headers=headers).json()==response.json()
    changed=rust_server.put(path,content=raw[:-1]+b'x',headers=headers);assert changed.status_code==409
    assert owner.get(path+'/content').content==raw
    assert rust_server.get(path+'/content',headers=auth(other)).status_code==404
    with connection() as db:
        row=db.execute('SELECT * FROM files WHERE id=%s',(response.json()['id'],)).fetchone();assert row['purpose']=='photo_locked'
        assert not db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s',(row['storage_target'],row['storage_key'])).fetchone()
    for payload in (b'plain text',raw[:-1],raw+b'x'):
        rejected=rust_server.put('/api/photos/locked/assets/'+str(uuid4()),content=payload,headers=headers);assert rejected.status_code==422
    assert owner.get('/api/files').json()==[]


def test_native_locked_upload_checks_quota_and_session_before_publication(monkeypatch,request):
    from test_photo_locked import config,envelope
    from server.db import connection
    monkeypatch.setenv('LUMEN_USER_QUOTA_BYTES','1')
    rust=request.getfixturevalue('rust_server');owner,user=account();owner.post('/api/photos/locked',json=config()).raise_for_status()
    with connection() as db:db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    path='/api/photos/locked/assets/'+str(uuid4());headers={**auth(owner),'Content-Type':'application/octet-stream'}
    denied=rust.put(path,content=envelope(),headers=headers);assert denied.status_code==413,denied.text
    with connection() as db:assert db.execute('SELECT count(*) n FROM files WHERE data_owner=%s',(private_owner(user),)).fetchone()['n']==0
    owner.post('/api/auth/logout').raise_for_status()
    assert rust.put(path,content=envelope(),headers=headers).status_code==401


def test_native_deposit_upload_over_64mib_keeps_complete_opaque_envelope(rust_server):
    import struct,hashlib
    from test_photo_locked import config,deposit_config
    from server.db import connection
    owner,user=account();setup=config();setup['deposit']=deposit_config();owner.post('/api/photos/locked',json=setup).raise_for_status()
    with connection() as db:db.execute("INSERT INTO storage_classes VALUES('photos','local-data') ON CONFLICT(name) DO NOTHING")
    size=65*1024**2+7
    body=b'LMPHOT02'+struct.pack('>IIQ',416,32,size)+bytes(416+32+size+((size+1024**2-1)//1024**2)*16)
    route='/api/photos/locked/assets/'+str(uuid4());headers={**auth(owner),'Content-Type':'application/octet-stream'}
    result=rust_server.put(route,content=body,headers=headers);assert result.status_code==200,result.text
    assert owner.get(route+'/header').content==body[:472]
    assert hashlib.sha256(owner.get(route+'/content').content).digest()==hashlib.sha256(body).digest()
    missing=rust_server.put('/api/photos/locked/assets/'+str(uuid4()),content=body[:-1],headers=headers);assert missing.status_code==422
    assert len(owner.get('/api/photos/locked/assets').json()['items'])==1


def test_native_lock_transfers_remove_plaintext_and_preserve_verified_return(rust_server):
    from test_photo_locked import config,envelope
    from server.db import connection
    from test_photos import png
    owner,user=account();other,_=account();source=upload(owner,private_owner(user));owner.post('/api/photos/locked',json=config()).raise_for_status()
    path='/api/photos/locked/assets/'+str(uuid4());owner.put(path,content=envelope(),headers={'Content-Type':'application/octet-stream'}).raise_for_status()
    body={'source_id':source['id'],'revision':source['revision'],'sha256':source['sha256']}
    forbidden=rust_server.post(path+'/move-in',json=body,headers=auth(other));assert forbidden.status_code==404
    stale=rust_server.post(path+'/move-in',json={**body,'revision':999},headers=auth(owner));assert stale.status_code==409
    moved=rust_server.post(path+'/move-in',json=body,headers=auth(owner));assert moved.status_code==200,moved.text
    assert owner.get('/api/files/'+source['id']+'/content').status_code==404
    assert owner.post(path+'/move-in',json=body).status_code==200
    assert rust_server.post(path+'/move-in',json=body,headers=auth(owner)).status_code==200
    assert owner.get(path+'/content').content==envelope()
    with connection() as db:
        row=db.execute('SELECT * FROM files WHERE id=%s',(source['id'],)).fetchone();assert row['size']==0 and row['purpose']=='photo_locked' and row['trashed']
    restored=upload(owner,private_owner(user),'Restored.png');out={'file_id':restored['id'],'revision':1,'sha256':restored['sha256']}
    wrong=rust_server.post(path+'/move-out',json={**out,'sha256':'0'*64},headers=auth(owner));assert wrong.status_code==409
    returned=rust_server.post(path+'/move-out',json=out,headers=auth(owner));assert returned.status_code==200,returned.text
    assert returned.json()['id']==restored['id']
    assert owner.post(path+'/move-out',json=out).status_code==200
    assert owner.get('/api/files/'+restored['id']+'/content').content==png()
    assert owner.get('/api/photos/locked/assets',params={'trash':True}).json()['items'][0]['revision']==2


def test_native_lock_moves_respect_shared_roles_and_active_tasks(rust_server):
    from test_photo_locked import config,envelope
    from photo_fixtures import set_role
    owner,user=account();guest,other=account();project=shared_library(owner,other);source=upload(owner,project)
    guest.post('/api/photos/locked',json=config()).raise_for_status();path='/api/photos/locked/assets/'+str(uuid4())
    guest.put(path,content=envelope(),headers={'Content-Type':'application/octet-stream'}).raise_for_status()
    body={'source_id':source['id'],'sha256':source['sha256'],'revision':source['revision']}
    reader=rust_server.post(path+'/move-in',json=body,headers=auth(guest));assert reader.status_code==403
    set_role(owner,project,other,'editor')
    active=owner.post('/api/photos/'+source['id']+'/process',json={'request_id':str(uuid4())});active.raise_for_status()
    busy=rust_server.post(path+'/move-in',json=body,headers=auth(guest));assert busy.status_code==409
    assert owner.get('/api/files/'+source['id']+'/content').status_code==200
    owner.post('/api/tasks/'+active.json()['id']+'/cancel').raise_for_status()
    moved=rust_server.post(path+'/move-in',json=body,headers=auth(guest));assert moved.status_code==200,moved.text
    assert owner.get('/api/files/'+source['id']+'/content').status_code==404
    assert guest.get(path+'/content').content==envelope()


@pytest.mark.parametrize('path', ['native', 'python', 'generic'])
def test_photo_admission_rechecks_source_after_concurrent_removal(rust_server,path):
    from concurrent.futures import ThreadPoolExecutor
    import time
    from server.db import connection
    owner,user=account();source=upload(owner,private_owner(user))
    def request():
        if path=='generic':
            return owner.post('/api/tasks',json={'kind':'photo_process','media_file':source['id'],'prompt':'Preview','idempotency_key':str(uuid4())})
        route='/api/photos/'+source['id']+'/process';body={'request_id':str(uuid4())}
        return rust_server.post(route,json=body,headers=auth(owner)) if path=='native' else owner.post(route,json=body)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as blocker:
            blocker.execute('UPDATE files SET trashed=true WHERE id=%s',(source['id'],))
            future=pool.submit(request)
            deadline=time.monotonic()+2
            while True:
                with connection() as observer:
                    waiting=observer.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid() AND wait_event_type='Lock' AND query LIKE '%%FROM files%%FOR SHARE%%') AS value").fetchone()['value']
                if waiting:break
                assert not future.done(), 'Photo admission did not lock the current source'
                assert time.monotonic()<deadline, 'Photo source lock was not reached'
                time.sleep(.01)
        result=future.result(timeout=3)
    assert result.status_code==404,result.text
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM tasks WHERE media_file=%s',(source['id'],)).fetchone()['n']==0


def test_native_places_keep_local_names_visible_groups_and_cursors(rust_server):
    from server.db import connection
    from psycopg.types.json import Jsonb
    from test_photo_cache import prepared
    owner,user=account();other,_=account();photo,_,_=prepared(owner,user)
    with connection() as db:
        db.execute('UPDATE photos SET metadata=metadata||%s WHERE file_id=%s',(Jsonb({'latitude':47.37,'longitude':8.54}),photo['id']))
    for client in (owner,other):
        for params in ({},{'after':'473:85'},{'after':'zzz'},{'after':'x'*21}):
            ref=client.get('/api/photos/places',params=params);got=rust_server.get('/api/photos/places',params=params,headers=auth(client))
            assert got.status_code==ref.status_code,(got.text,ref.text)
            if got.is_success:assert got.json()==ref.json()
    locality=rust_server.get('/api/photos/places',headers=auth(owner)).json()['items'][0]['locality']
    assert locality['country']=='CH' and locality['distance_km']<2


def test_native_comparison_batch_preserves_receipts_limits_and_scope(rust_server):
    owner,user=account();stranger,_=account()
    originals=[upload(owner,private_owner(user),f'Compare {n}.png') for n in range(3)]
    route='/api/photos/comparisons';body={'request_id':str(uuid4())}
    response=rust_server.post(route,json=body,headers=auth(owner));assert response.status_code==200,response.text
    tasks=response.json();assert {t['media_file'] for t in tasks}=={f['id'] for f in originals}
    assert all(t['prompt'].startswith('Fotovergleich vorbereiten: ') for t in tasks)
    replay=owner.post(route,json=body);assert replay.status_code==200,replay.text
    assert {t['id'] for t in replay.json()}=={t['id'] for t in tasks}
    assert rust_server.post(route,json=body,headers=auth(owner)).json()==replay.json()
    assert rust_server.post(route,json={'request_id':str(uuid4())},headers=auth(owner)).json()==[]
    assert rust_server.post(route,json=body,headers=auth(stranger)).json()==[]
    assert rust_server.post(route,json=body,headers={"Origin":"http://testserver"}).status_code==401


def test_native_import_preview_and_start_keep_manifest_receipts_and_worker_handoff(import_source,rust_server):
    from server.task_execution import execute
    from test_photo_import import scan
    owner,user,folder,source_id=import_source;stranger,outsider=account();base='/api/photos/imports'
    from test_photos import configure
    configure(stranger,private_owner(outsider))
    body={'source_id':source_id};old=scan(import_source)
    result=rust_server.post(base,json=body,headers=auth(owner));assert result.status_code==200,result.text
    manifest=result.json();assert manifest['items']==old['items'] and manifest['summary']==old['summary']
    assert [i['state'] for i in manifest['items']].count('pending')==3
    assert rust_server.post(base,json=body,headers=auth(stranger)).status_code==404
    for extra,code in (({'path':'../'},400),({'path':'link.png'},503),({'unknown':True},422)):
        got=rust_server.post(base,json={**body,**extra},headers=auth(owner));assert got.status_code==code,got.text
    route=base+'/'+manifest['id']+'/start';request={'request_id':str(uuid4())}
    task=rust_server.post(route,json=request,headers=auth(owner));assert task.status_code==200,task.text
    task=task.json();old_retry=owner.post(route,json=request);assert old_retry.status_code==200,old_retry.text
    assert old_retry.json()['id']==task['id']
    assert rust_server.post(route,json={'request_id':str(uuid4())},headers=auth(owner)).status_code==409
    execute(task['id']);done=owner.get('/api/tasks/'+task['id']).json();assert done['state']=='completed',done.get('error')
    final=owner.get(base+'/'+manifest['id']).json();assert sum(v['count'] for v in final['summary'] if v['state']=='imported')==2
    assert rust_server.post(route,json=request,headers=auth(owner)).json()['id']==task['id']
    assert (folder/'a.png').read_bytes()==__import__('test_photo_import').image('red')


def test_native_import_rejects_replaced_source_before_queuing(import_source,rust_server):
    owner,_,folder,source_id=import_source
    preview=rust_server.post('/api/photos/imports',json={'source_id':source_id},headers=auth(owner));assert preview.status_code==200,preview.text
    moved=folder.with_name('retired-source');folder.rename(moved);folder.mkdir()
    response=rust_server.post('/api/photos/imports/'+preview.json()['id']+'/start',json={'request_id':str(uuid4())},headers=auth(owner))
    assert response.status_code==409,response.text


def test_native_ocr_note_preserves_source_receipt_path_and_revocation(rust_server):
    from server.db import connection
    from server.task_execution import execute
    from pathlib import Path
    owner,user=account();other,_=account();pixels=Path('tests/fixtures/photo-ocr.png').read_bytes()
    photo=upload(owner,private_owner(user),data=pixels)
    task=owner.post('/api/photos/'+photo['id']+'/text',json={'request_id':str(uuid4())});task.raise_for_status();execute(task.json()['id'])
    current=owner.get('/api/tasks/'+task.json()['id']).json();assert current['state']=='completed',current.get('error')
    route='/api/photos/text/'+current['id']+'/note';body={'request_id':str(uuid4()),'title':'Workshop','text':'Corrected text.  \n','collection':'Photos/Checked','ai_allowed':True}
    assert rust_server.post(route,json=body,headers=auth(other)).status_code==404
    got=rust_server.post(route,json=body,headers=auth(owner));assert got.status_code==200,got.text
    old=owner.post(route,json=body);assert old.status_code==200,old.text
    assert got.json()==old.json()
    note=got.json();assert note['collection']==body['collection'] and not note['ai_allowed'] and not note['ai_override']
    assert 'Corrected text.\n\n---' in note['body'] and photo['id'] in note['body']
    assert rust_server.post(route,json={**body,'text':'Different'},headers=auth(owner)).status_code==409
    for collection in ('../Hidden','attachments/Photos',' Invalid','Photos//Checked','Photo\\Hidden'):
        assert rust_server.post(route,json={**body,'request_id':str(uuid4()),'collection':collection},headers=auth(owner)).status_code==422
    with connection() as db:db.execute('UPDATE files SET trashed=true WHERE id=%s',(photo['id'],))
    assert rust_server.post(route,json={**body,'request_id':str(uuid4())},headers=auth(owner)).status_code==409


def test_native_lock_withdraws_generated_ocr_reports_alongside_plaintext(rust_server):
    from test_photo_locked import config,envelope
    from pathlib import Path
    from server.task_execution import execute
    from server.db import connection
    owner,user=account();photo=upload(owner,private_owner(user),data=Path('tests/fixtures/photo-ocr.png').read_bytes())
    task=owner.post('/api/photos/'+photo['id']+'/text',json={'request_id':str(uuid4())});task.raise_for_status();execute(task.json()['id'])
    done=owner.get('/api/tasks/'+task.json()['id']).json();assert done['state']=='completed',done.get('error')
    report=done['artifact_id'];assert 'Lumen Workshop' in owner.get('/api/files/'+report+'/content').text
    owner.post('/api/photos/locked',json=config()).raise_for_status();path='/api/photos/locked/assets/'+str(uuid4())
    owner.put(path,content=envelope(),headers={'Content-Type':'application/octet-stream'}).raise_for_status()
    moved=rust_server.post(path+'/move-in',json={'source_id':photo['id'],'sha256':photo['sha256'],'revision':photo['revision']},headers=auth(owner));assert moved.status_code==200,moved.text
    assert owner.get('/api/files/'+report+'/content').status_code==404
    current=owner.get('/api/tasks/'+done['id']).json();assert current['result']=='' and current['artifact_id'] is None
    with connection() as db:
        row=db.execute('SELECT size,purpose FROM files WHERE id=%s',(report,)).fetchone();assert row['size']==0 and row['purpose']=='photo_locked'


def test_native_import_album_must_match_destination_owner(import_source, rust_server):
    from photo_fixtures import project_album
    from test_photo_import import scan
    from server.db import connection

    owner, _, _, source_id = import_source
    project = shared_library(owner)
    album = project_album(owner, project, "Different destination")
    base = "/api/photos/imports"
    rejected = rust_server.post(base, json={"source_id": source_id, "album_id": album["id"]}, headers=auth(owner))
    assert rejected.status_code == 404, rejected.text
    manifest = scan(import_source)
    with connection() as db:
        db.execute("UPDATE photo_imports SET album_id=%s WHERE id=%s", (album["id"], manifest["id"]))
    rejected = rust_server.post(base + "/" + manifest["id"] + "/start", json={"request_id": str(uuid4())}, headers=auth(owner))
    assert rejected.status_code == 404, rejected.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM tasks WHERE photo_import_id=%s", (manifest["id"],)).fetchone()
