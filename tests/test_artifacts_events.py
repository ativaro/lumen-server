from server.data_ownership import DataOwner
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from starlette.requests import Request
from test_auth import account
from server.auth import current_user
from server import storage
from server.content import event
from server.db import connection
from server.engine import cipher
from server.events import stream
from server.task_execution import execute
def response_for(client, *, after=0, last_event=None, tail=False):
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    token = client.cookies.get("lumen_session")
    assert token
    headers = [(b"cookie", ("lumen_session=" + token).encode())]
    if last_event is not None:
        headers.append((b"last-event-id", str(last_event).encode()))
    request = Request({"type": "http", "method": "GET", "path": "/api/events/stream",
                       "query_string": b"", "headers": headers}, receive)
    return stream(request, after=after, tail=tail, user=current_user(request))


async def first_frame(client, *, after=0, last_event=None):
    response = response_for(client, after=after, last_event=last_event)
    try:
        return await asyncio.wait_for(anext(response.body_iterator), timeout=3)
    finally:
        await response.body_iterator.aclose()


def test_result_is_real_scoped_artifact_and_symlink_cannot_escape(monkeypatch, tmp_path, isolated_database):
    local = Path("/tmp") / ("lumen-artifact-local-" + str(uuid4()))
    monkeypatch.setenv("LUMEN_DATA", str(local))
    a, user = account()
    b, _ = account()
    volume = tmp_path / "dedicated"
    volume.mkdir()
    (volume / ".lumen-storage").write_text("artifact-fixture")
    monkeypatch.setenv("LUMEN_STORAGE_ROOTS", json.dumps({"artifact-fixture": {
        "path": str(volume), "marker": "artifact-fixture"}}))
    target_id = str(uuid4())
    with connection() as db:
        db.execute("""INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent)
          VALUES(%s,'Artifact fixture','filesystem',%s,clock_timestamp(),0,0)""",
          (target_id, cipher().encrypt(json.dumps({"root": "artifact-fixture"}).encode()).decode()))
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='app_data'", (target_id,))
    target = storage.target(target_id)
    assert storage.dedicated(target) == target
    with storage.RawObjects(target).directory() as fd:
        assert os.fstat(fd).st_dev != local.stat().st_dev
    monkeypatch.setenv("LUMEN_EXTERNAL_CONTENT_ONLY", "true")
    source = a.post("/api/documents", json={"kind": "note", "title": "Artifact source",
                                           "body": "Synthetic source material", "ai_allowed": True})
    assert source.status_code == 200, source.text
    calls = []

    def model(task, context, check, progress):
        calls.append(task["id"])
        raise AssertionError("A summary must use the existing local note reader, not a model")

    monkeypatch.setattr("server.task_execution.respond", model)
    created = a.post("/api/tasks", json={"prompt": "Report", "kind": "summary",
                                        "context_ids": [source.json()["id"]], "idempotency_key": str(uuid4())})
    assert created.status_code == 200, created.text
    task = created.json()
    assert "id" in task and "workspace_id" not in task
    execute(task["id"])
    detail = a.get("/api/tasks/" + task["id"])
    assert detail.status_code == 200, detail.text
    result = detail.json()
    identity = result["artifact_id"]
    assert identity and result["state"] == "completed"
    assert "Artifact source" in result["result"] and "Synthetic source material" in result["result"]
    content = a.get("/api/files/" + identity + "/content")
    assert content.status_code == 200 and content.content == result["result"].encode()
    assert b.get("/api/tasks/" + task["id"]).status_code == 404
    assert b.get("/api/files/" + identity + "/content").status_code == 404
    execute(task["id"])
    replay = a.get("/api/tasks/" + task["id"]).json()
    assert replay["artifact_id"] == identity and replay["result"] == result["result"] and replay["revision"] == result["revision"]
    assert not calls
    assert a.get("/api/files").json() == []
    assert a.get("/api/files/" + identity).json()["purpose"] == "task_result"
    with connection() as db:
        row = db.execute("SELECT storage_target,coalesce(storage_key,id::text) AS storage_key FROM files WHERE id=%s", (identity,)).fetchone()
        assert db.execute("SELECT count(*) n FROM files WHERE purpose='task_result'").fetchone()["n"] == 1
    assert row["storage_target"] == target_id
    saved = storage.RawObjects(storage.target(row["storage_target"]))
    secret = tmp_path / "private"
    secret.write_text("NOT SHARED")
    with saved.directory() as fd:
        key = saved.key(row["storage_key"])
        os.unlink(key, dir_fd=fd)
        os.symlink(secret, key, dir_fd=fd)
        assert a.get("/api/files/" + identity + "/content").status_code == 404
        os.unlink(key, dir_fd=fd)
        os.mkfifo(key, dir_fd=fd)
        assert a.get("/api/files/" + identity + "/content").status_code == 404


def test_event_cursor_replay_access_and_concurrent_contexts(isolated_database):
    a, user = account()
    b, other = account()

    def write(_):
        with connection(user["id"]) as db:
            event(db, DataOwner(user['id']), "test.changed", {"id": str(uuid4())})

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, range(12)))
    listed = a.get("/api/events")
    assert listed.status_code == 200
    rows = listed.json()
    assert len(rows) == 12 and sorted(r["id"] for r in rows) == [r["id"] for r in rows]
    assert a.get("/api/events", params={"after": rows[-1]["id"]}).json() == []
    foreign = b.get("/api/events")
    assert foreign.status_code == 200 and foreign.json() == []
    assert asyncio.run(first_frame(b)) == ": keepalive\n\n"
    with connection(other["id"]) as db:
        event(db, DataOwner(other['id']), "test.foreign", {"id": str(uuid4())})
    other_rows = b.get("/api/events").json()
    assert len(other_rows) == 1 and other_rows[0]["kind"] == "test.foreign"
    assert not set(r["id"] for r in rows) & set(r["id"] for r in other_rows)
    assert a.get("/api/events").json() == rows
    assert a.get("/api/events", params={"after": rows[-1]["id"]}).json() == []
    frame = asyncio.run(first_frame(b))
    assert "test.foreign" in frame and "test.changed" not in frame
    assert json.loads(frame.split("data: ", 1)[1])["id"] == other_rows[0]["id"]
    frame = asyncio.run(first_frame(a, after=rows[0]["id"], last_event=rows[-2]["id"]))
    assert "test.foreign" not in frame and "test.changed" in frame
    assert json.loads(frame.split("data: ", 1)[1])["id"] == rows[-1]["id"]

    def read(person):
        with connection(person["id"]) as db:
            visible = db.execute('SELECT lumen_data_destinations() data_owner').fetchall()
            assert visible == [{'data_owner': DataOwner(person['id'])}]
            events = db.execute("SELECT id FROM events ORDER BY id").fetchall()
            expected = rows if person["id"] == user["id"] else other_rows
            assert [r["id"] for r in events] == [r["id"] for r in expected]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, [user, other] * 6))


def test_live_events_stop_when_session_is_revoked(isolated_database):
    a, user = account()
    with connection(user["id"]) as db:
        event(db, DataOwner(user['id']), "test.ready", {})

    async def check():
        response = response_for(a, after=0)
        try:
            first = await asyncio.wait_for(anext(response.body_iterator), timeout=3)
            assert "id:" in first and "test.ready" in first
            logout = a.post("/api/auth/logout")
            assert logout.status_code == 200 and a.get("/api/me").status_code == 401
            final = await asyncio.wait_for(anext(response.body_iterator), timeout=3)
            assert "event: revoked" in final
            with pytest.raises(StopAsyncIteration):
                await asyncio.wait_for(anext(response.body_iterator), timeout=3)
        finally:
            await response.body_iterator.aclose()

    asyncio.run(check())


def test_live_tail_skips_history_but_preserves_updates_resume_and_revocation(isolated_database):
    a, user = account()
    b, other = account()

    def write(person, kind):
        with connection(person['id']) as db:
            event(db, DataOwner(person['id']), kind, {})

    write(user, 'test.old')
    old_id = a.get('/api/events').json()[-1]['id']

    async def check():
        response = response_for(a, tail=True)
        try:
            assert await anext(response.body_iterator) == ': keepalive\n\n'
            write(other, 'test.foreign')
            write(user, 'test.new')
            frame = await asyncio.wait_for(anext(response.body_iterator), timeout=3)
            assert 'test.new' in frame and 'test.old' not in frame and 'test.foreign' not in frame
            # A reconnect still replays everything after the browser's cursor.
            resumed = response_for(a, tail=True, last_event=old_id)
            try:
                assert await anext(resumed.body_iterator) == frame
            finally:
                await resumed.body_iterator.aclose()
            explicit = response_for(a, tail=True, after=old_id)
            try:
                assert await anext(explicit.body_iterator) == frame
            finally:
                await explicit.body_iterator.aclose()
            assert a.post('/api/auth/logout').status_code == 200
            assert 'event: revoked' in await asyncio.wait_for(anext(response.body_iterator), timeout=3)
        finally:
            await response.body_iterator.aclose()

    asyncio.run(check())
