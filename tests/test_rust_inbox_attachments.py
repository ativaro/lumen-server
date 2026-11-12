"""Native draft attachments reuse encrypted objects and current Inbox authority."""

from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest
from server.db import connection
from test_auth import account
from test_inbox import setup
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server


def prepared(request, monkeypatch, tmp_path, data=b"private attachment", name="Überblick.txt", inline=False):
    import os
    from pathlib import Path
    if inline and not Path(os.environ.get("LUMEN_PHOTO_BIN", "/usr/local/bin/lumen-media")).is_file():
        # inbox-calendar: the native upload validates inline images with the media helper.
        pytest.skip("Inline image upload needs the lumen-media helper (LUMEN_PHOTO_BIN).")
    owner, user, cfg = setup(monkeypatch, tmp_path)
    draft = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["reader@example.test"],
        subject="Attachment",
        body="Text",
    )
    owner.post("/api/inbox/drafts", json=draft).raise_for_status()
    attachment = str(uuid4())
    path = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + attachment
    result = owner.post(
        path, params={"revision": 1, "name": name, "size": len(data), "inline": inline}, content=data
    )
    result.raise_for_status()
    return owner, user, draft, attachment, path, result.json(), request.getfixturevalue("rust_server")


def test_encrypted_attachment_read_range_and_removal(inbox_target, request, monkeypatch, tmp_path):
    raw = bytes(range(256)) * 1300
    owner, user, draft, attach, path, value, native = prepared(request, monkeypatch, tmp_path, raw)
    reply = native.get(path, headers=auth(owner))
    assert reply.status_code == 200, reply.text[:200]
    assert reply.content == raw and reply.headers["cache-control"] == "no-store"
    assert reply.headers["content-type"] == "application/octet-stream"
    assert reply.headers["content-disposition"].startswith("attachment; filename*=UTF-8''%C3%9Cberblick.txt")
    part = native.get(path, headers={**auth(owner), "Range": "bytes=17-255"})
    assert part.status_code == 206 and part.content == raw[17:256]
    assert native.get(path, headers=auth(owner), params={"preview": True}).status_code == 415
    foreign, _ = account()
    assert native.get(path, headers=auth(foreign)).status_code == 404
    assert native.delete(path, headers=auth(owner), params={"revision": 1}).status_code == 409
    result = native.delete(path, headers=auth(owner), params={"revision": value["revision"]})
    assert result.status_code == 200, result.text
    assert not result.json()["attachments"] and result.json()["revision"] == value["revision"] + 1
    assert native.get(path, headers=auth(owner)).status_code == 404
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM inbox_draft_attachments WHERE id=%s", (attach,)).fetchone()
        assert row["removed"]
    with connection() as db:
        assert db.execute(
            "SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s", (row["target_id"], row["object_key"])
        ).fetchone()


def test_inline_image_preview_and_reference_protection(inbox_target, request, monkeypatch, tmp_path):
    output = BytesIO()
    Image.new("RGB", (3, 2), "blue").save(output, format="PNG")
    raw = output.getvalue()
    owner, user, draft, attach, path, value, native = prepared(
        request, monkeypatch, tmp_path, raw, "image.png", True
    )
    reply = native.get(path, headers=auth(owner), params={"preview": "true"})
    assert reply.status_code == 200 and reply.content == raw and reply.headers["content-type"] == "image/png"
    assert reply.headers["content-disposition"].startswith("inline;")
    body = {
        **draft,
        "revision": value["revision"],
        "body_html": f'<p>Photo</p><img src="cid:{attach}@lumen.invalid">',
    }
    saved = owner.put("/api/inbox/drafts/" + draft["id"], json=body)
    saved.raise_for_status()
    assert (
        native.delete(path, headers=auth(owner), params={"revision": saved.json()["revision"]}).status_code
        == 409
    )
    body.update(revision=saved.json()["revision"], body_html="<p>Photo removed</p>")
    changed = owner.put("/api/inbox/drafts/" + draft["id"], json=body)
    changed.raise_for_status()
    assert (
        native.delete(path, headers=auth(owner), params={"revision": changed.json()["revision"]}).status_code
        == 200
    )


def test_missing_encryption_header_never_releases_ciphertext(inbox_target, request, monkeypatch, tmp_path):
    owner, user, draft, attach, path, value, native = prepared(request, monkeypatch, tmp_path)
    with connection() as db:
        row = db.execute(
            "SELECT target_id,object_key FROM inbox_draft_attachments WHERE id=%s", (attach,)
        ).fetchone()
        db.execute(
            "DELETE FROM storage_objects WHERE target_id=%s AND key=%s", (row["target_id"], row["object_key"])
        )
    reply = native.get(path, headers=auth(owner))
    assert reply.status_code == 503 and b"LUMOBJ01" not in reply.content


def test_native_upload_is_encrypted_exact_and_idempotent(inbox_target, request, monkeypatch, tmp_path):
    import hashlib

    owner, user, draft, attach, path, value, native = prepared(request, monkeypatch, tmp_path)
    identity = str(uuid4())
    path = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + identity
    raw = bytes(range(256)) * 1200
    query = {"revision": value["revision"], "name": "Native.bin", "size": len(raw)}
    result = native.post(path, headers=auth(owner), params=query, content=raw)
    assert result.status_code == 200, result.text
    assert result.json()["revision"] == value["revision"] + 1
    assert owner.get(path).content == native.get(path, headers=auth(owner)).content == raw
    assert native.post(path, headers=auth(owner), params=query, content=raw).json() == result.json()
    assert native.post(path, headers=auth(owner), params=query, content=raw[::-1]).status_code == 409
    assert owner.post(path, params=query, content=raw).json() == result.json()
    with connection() as db:
        row = db.execute("SELECT * FROM inbox_draft_attachments WHERE id=%s", (identity,)).fetchone()
        stored = db.execute(
            "SELECT * FROM storage_objects WHERE target_id=%s AND key=%s",
            (row["target_id"], row["object_key"]),
        ).fetchone()
        assert row["ready"] and row["sha256"] == hashlib.sha256(raw).hexdigest()
        assert bytes(stored["header"]).startswith(b"LUMOBJ01")
        assert not db.execute(
            "SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s", (row["target_id"], row["object_key"])
        ).fetchone()


@pytest.mark.parametrize("format", ["PNG", "JPEG", "GIF", "WEBP"])
def test_native_inline_upload_uses_bounded_image_decoder(
    inbox_target, request, monkeypatch, tmp_path, format
):
    owner, user, draft, attach, path, value, native = prepared(request, monkeypatch, tmp_path)
    output = BytesIO()
    Image.new("RGB", (4, 3), "red").save(output, format=format)
    raw = output.getvalue()
    identity = str(uuid4())
    path = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + identity
    result = native.post(
        path,
        headers=auth(owner),
        params={"revision": value["revision"], "name": "photo.bin", "size": len(raw), "inline": True},
        content=raw,
    )
    assert result.status_code == 200, result.text
    image = next(item for item in result.json()["attachments"] if item["id"] == identity)
    assert image["inline"] and image["content_type"] == "image/" + format.lower()
    assert native.get(path, headers=auth(owner), params={"preview": True}).content == raw
    body = {
        **draft,
        "revision": result.json()["revision"],
        "body_html": f'<p>Photo</p><img src="cid:{identity}@lumen.invalid">',
    }
    assert native.put("/api/inbox/drafts/" + draft["id"], headers=auth(owner), json=body).status_code == 200


def test_bad_or_unapproved_uploads_never_publish(inbox_target, request, monkeypatch, tmp_path):
    owner, user, draft, attach, path, value, native = prepared(request, monkeypatch, tmp_path)
    identity = str(uuid4())
    path = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + identity
    query = {"revision": value["revision"], "name": "file.bin", "size": 4}
    assert (
        native.post(
            path, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, params=query, content=b"data"
        ).status_code
        == 403
    )
    assert native.post(path, headers=auth(owner), params=query, content=b"dat").status_code == 400
    assert native.post(path, headers=auth(owner), params=query, content=b"extra").status_code == 413
    assert (
        native.post(path, headers=auth(owner), params={**query, "size": 2**63 - 1}, content=b"").status_code
        == 507
    )
    assert (
        native.post(path, headers=auth(owner), params={**query, "inline": True}, content=b"data").status_code
        == 422
    )
    foreign, _ = account()
    assert native.post(path, headers=auth(foreign), params=query, content=b"data").status_code == 404
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM inbox_draft_attachments WHERE id=%s", (identity,)).fetchone()
