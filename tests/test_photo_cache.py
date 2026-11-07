from photo_fixtures import seed_previews
"""Private photo validators must save bytes without bypassing current authorization."""
from photo_fixtures import private_owner
import hashlib
import base64
from uuid import uuid4

import pytest

from server import photos
from server.db import connection
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_photos import upload

pytestmark = pytest.mark.usefixtures("isolated_database")

# Tiny synthetic JPEG; endpoint tests exercise authorization and transfer, not the decoder.
JPEG = base64.b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgICAgMCAgIDAwMDBAYEBAQEBAgGBgUGCQgKCgkICQkKDA8MCgsOCwkJDRENDg8QEBEQCgwSExIQEw8QEBD/2wBDAQMDAwQDBAgEBAgQCwkLEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBD/wAARCAAMABADAREAAhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAf/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFgEBAQEAAAAAAAAAAAAAAAAAAAYI/8QAFBEBAAAAAAAAAAAAAAAAAAAAAP/aAAwDAQACEQMRAD8AjS7ZUAAAf//Z")


def prepared(client, user):
    source = upload(client, private_owner(user))
    payload = JPEG
    task = dict(id=uuid4(), generation=1, media_file=source["id"], data_owner=private_owner(user), actor_id=user["id"])
    with connection() as db:
        seed_previews(db, task, {"metadata": {"width": 16, "height": 12}, "images": dict(thumbnail=payload, preview=payload)})
    return source, payload, '"' + hashlib.sha256(payload).hexdigest() + '"'


def test_private_photo_validator_saves_body_and_does_not_open_storage(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    assert owner.get("/api/me").headers["cache-control"] == "no-store"
    source, content, etag = prepared(owner, user)
    for kind in ("thumbnail", "preview"):
        path = f"/api/photos/{source['id']}/{kind}"
        initial = owner.get(path)
        assert initial.status_code == 200 and initial.content == content
        assert initial.headers["etag"] == etag
        assert initial.headers["cache-control"] == "private, no-store"
        assert initial.headers["vary"] == "Cookie"
        with monkeypatch.context() as patch:
            patch.setattr(photos, "_download", lambda *a, **k: pytest.fail("304 opened object storage"))
            cached = owner.get(path, headers={"If-None-Match": etag})
        assert cached.status_code == 304 and cached.content == b""
        assert cached.headers["etag"] == etag
        assert owner.get(path, headers={"If-None-Match": '"' + "0" * 64 + '"'}).content == content


def test_cached_photo_validator_cannot_escape_account_or_current_original(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    source, _, etag = prepared(owner, user)
    path = f"/api/photos/{source['id']}/thumbnail"
    assert stranger.get(path, headers={"If-None-Match": etag}).status_code == 404
    with connection() as db:
        db.execute("UPDATE photo_libraries SET enabled=false WHERE data_owner=%s", (private_owner(user),))
    assert owner.get(path, headers={"If-None-Match": etag}).status_code == 404
    with connection() as db:
        db.execute("UPDATE photo_libraries SET enabled=true WHERE data_owner=%s", (private_owner(user),))
        db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))
    assert owner.get(path, headers={"If-None-Match": etag}).status_code == 404


def test_mobile_photo_grant_is_checked_before_not_modified(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, mobile, identity = paired_mobile()
    source, _, etag = prepared(owner, user)
    path = f"/api/photos/{source['id']}/thumbnail"
    initial = mobile.get(path)
    assert initial.status_code == 200 and initial.headers["cache-control"] == "private, no-cache"
    cached = mobile.get(path, headers={"If-None-Match": etag})
    assert cached.status_code == 304 and cached.headers["cache-control"] == "private, no-cache"
    assert not cached.content
    assert owner.get(path).headers["cache-control"] == "private, no-store"
    grants = "/api/devices/" + identity + "/data-access"
    revision = owner.get(grants).json()["revision"]
    assert owner.put(grants, json=dict(areas=["notes"], revision=revision)).status_code == 200
    assert mobile.get(path, headers={"If-None-Match": etag}).status_code == 403


def test_reprocessed_photo_invalidates_old_validator(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source, _, etag = prepared(owner, user)
    replacement = JPEG[:-2] + b"\xff\xfe\x00\x05new" + JPEG[-2:]
    with connection() as db:
        seed_previews(db, dict(id=uuid4(), generation=1, media_file=source["id"], data_owner=private_owner(user), actor_id=user["id"]),
                           {"metadata": {"width": 16, "height": 12}, "images": dict(thumbnail=replacement, preview=replacement)})
    response = owner.get(f"/api/photos/{source['id']}/thumbnail", headers={"If-None-Match": etag})
    assert response.status_code == 200 and response.content == replacement
    assert response.headers["etag"] != etag
