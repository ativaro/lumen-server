"""Same accounts, originals and filters at both gallery boundaries."""

from uuid import uuid4

from photo_fixtures import private_owner, shared_library, revoke
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_photos import upload, start
from test_rust_api import auth

pytest_plugins = ("test_rust_api",)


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
