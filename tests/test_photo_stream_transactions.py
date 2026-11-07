from photo_fixtures import seed_previews
"""Photo reads share a check transaction, then reauthorize each streamed chunk."""
from photo_fixtures import private_owner
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request

from server import files, photos
from server.db import connection
from test_auth import account
from test_photo_cache import JPEG
from test_photos import upload
from photo_fixtures import shared_library

pytestmark = pytest.mark.usefixtures("isolated_database")


def prepared(owner,user,target=None):
    target=target or private_owner(user)
    source = upload(owner,target)
    # Real encrypted storage and multiple chunks; codec behavior is tested separately.
    payload = JPEG + bytes(3 * 128 * 1024)
    task = dict(id=uuid4(), generation=1, media_file=source["id"],
                data_owner=target,actor_id=user["id"])
    with connection() as db:
        seed_previews(db, task, {"metadata": {"width": 16, "height": 12},
                                     "images": dict(thumbnail=JPEG, preview=payload)})
        variant = db.execute("SELECT preview_id FROM photos WHERE file_id=%s", (source["id"],)).fetchone()["preview_id"]
    return source, variant, payload


def test_photo_checks_reuse_the_current_transaction_and_each_chunk_gets_a_fresh_one(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source, _, payload = prepared(owner, user)
    seen, transactions = [], []
    read = files._read_file

    def record(db, *args, **kwargs):
        seen.append(db)
        transactions.append(db.execute('SELECT txid_current() AS id').fetchone()['id'])
        return read(db, *args, **kwargs)

    monkeypatch.setattr(files, "_read_file", record)
    monkeypatch.setattr(photos, "_read_file", record, raising=False)
    response = owner.get(f"/api/photos/{source['id']}/preview")
    assert response.status_code == 200 and response.content == payload
    assert len(seen) >= 12 and len(seen) % 2 == 0
    assert all(seen[index] is seen[index + 1] for index in range(0, len(seen), 2))
    assert all(transactions[index] == transactions[index + 1] for index in range(0, len(transactions), 2))
    assert len(set(transactions[::2])) == len(seen) // 2


@pytest.mark.parametrize("change", ["library", "original", "variant_link", "variant_purpose"])
def test_next_chunk_and_304_recheck_original_variant_and_library(monkeypatch, tmp_path, change):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    source, variant, payload = prepared(owner, user)

    async def stream():
        response = photos.preview(UUID(source["id"]), "preview", Request({"type": "http", "headers": []}), user)
        first = await anext(response.body_iterator)
        assert first == payload[:128 * 1024]
        with connection() as db:
            if change == "library":
                db.execute("UPDATE photo_libraries SET enabled=false WHERE data_owner=%s", (private_owner(user),))
            elif change == "original":
                db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))
            elif change == "variant_link":
                db.execute("UPDATE files SET saved_from=NULL WHERE id=%s", (variant,))
            else:
                db.execute("UPDATE files SET purpose='user' WHERE id=%s", (variant,))
        with pytest.raises(HTTPException) as error:
            await anext(response.body_iterator)
        assert error.value.status_code == 404
        assert response.source.closed
        return response.headers["etag"]

    etag = asyncio.run(stream())
    assert owner.get(f"/api/photos/{source['id']}/preview", headers={"If-None-Match": etag}).status_code == 404


@pytest.mark.parametrize("change", ["library", "original", "variant_link", "membership"])
def test_independent_writer_commits_while_the_next_chunk_transaction_is_open(monkeypatch, tmp_path, change):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    reader = user
    target=private_owner(user)
    if change == "membership":
        _, reader = account()
        target=shared_library(owner,reader)
    source,variant,payload=prepared(owner,user,target)
    paused, done = Event(), Event()
    original = photos._original
    checks = 0

    def slow_check(db, *args, **kwargs):
        nonlocal checks
        checks += 1
        if checks == 5:
            assert db.info.transaction_status.name == "INTRANS"
            paused.set()
            assert done.wait(2), "Revocation writer was blocked by the read transaction"
        return original(db, *args, **kwargs)

    monkeypatch.setattr(photos, "_original", slow_check)

    def revoke():
        assert paused.wait(2)
        started = monotonic()
        try:
            with connection() as db:
                db.execute("SET LOCAL statement_timeout='1500ms'")
                if change == "library":
                    db.execute("UPDATE photo_libraries SET enabled=false WHERE data_owner=%s",(target,))
                elif change == "original":
                    db.execute("UPDATE files SET trashed=true WHERE id=%s", (source["id"],))
                elif change == "variant_link":
                    db.execute("UPDATE files SET saved_from=NULL WHERE id=%s", (variant,))
                else:
                    db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",(target.project_id,reader['id']))
            assert monotonic() - started < 1.5
        finally:
            done.set()

    async def stream():
        response = photos.preview(UUID(source["id"]), "preview", Request({"type": "http", "headers": []}), reader)
        assert await anext(response.body_iterator) == payload[:128 * 1024]
        with pytest.raises(HTTPException) as error:
            await anext(response.body_iterator)
        assert error.value.status_code == 404
        assert response.source.closed

    with ThreadPoolExecutor(max_workers=1) as pool:
        writer = pool.submit(revoke)
        asyncio.run(stream())
        writer.result(timeout=2)
