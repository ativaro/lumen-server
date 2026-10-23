"""Busy project publications retry without losing events, access checks or partial locks."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from server import content
from server.auth import current_user
from server.db import connection
from server.events import stream
from server.project_collections import changed
from test_auth import account
from test_project_collections import create


def observe_reader(monkeypatch, user, on_lock=None):
    original = content.connection
    state = {"locks": []}

    @contextmanager
    def observed(user_id=None):
        with original(user_id) as db:
            if user_id != user["id"]:
                yield db
                return
            db.execute("SET LOCAL statement_timeout='8s'")
            state["pid"] = db.info.backend_pid

            def execute(query, params=None):
                result = db.execute(query, params)
                if "advisory_xact_lock_shared" in query:
                    state["locks"].append(params[0])
                    if on_lock:
                        on_lock(params[0])
                return result

            yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(content, "connection", observed)
    return state


def wait_for_lock(waiter_pid, holder_pid):
    deadline = monotonic() + 5
    with connection() as db:
        while True:
            blockers = db.execute("SELECT pg_blocking_pids(%s) AS ids", (waiter_pid,)).fetchone()["ids"]
            if holder_pid in blockers:
                return
            assert monotonic() < deadline, "Expected real PostgreSQL lock wait was not observed"
            sleep(0.01)


@pytest.mark.parametrize("private_count", [1, 205])
def test_web_cursor_preserves_project_event_committed_after_newer_private_events(
    isolated_database, monkeypatch, private_count
):
    owner, user = account()
    project = create(owner)
    with connection() as db:
        after = db.execute("SELECT coalesce(max(id),0) AS id FROM events").fetchone()["id"]
    observe_reader(monkeypatch, user)

    with connection(user["id"]) as writer:
        changed(writer, project["id"], {"id": project["id"]})
        project_event = writer.execute(
            "SELECT max(id) AS id FROM events WHERE project_id=%s", (project["id"],)
        ).fetchone()["id"]
        with connection(user["id"]) as newer:
            for number in range(private_count):
                content.event(newer, user["workspace_id"], "test.newer", {"number": number})
            private_ids = [row["id"] for row in newer.execute(
                "SELECT id FROM events WHERE id>%s ORDER BY id", (project_event,)
            ).fetchall()]
        assert len(private_ids) == private_count and project_event < private_ids[0]
        response = owner.get("/api/events", params={"after": after})
        assert response.status_code == 503, response.text
        assert response.headers["retry-after"] == "1"
        assert "id" not in response.json()
        with connection() as probe:
            assert probe.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS acquired", (str(user["workspace_id"]),)).fetchone()["acquired"], "503 retained a partial storage fence"

    response = owner.get("/api/events", params={"after": after})
    assert response.status_code == 200, response.text
    first_page = response.json()
    expected = [project_event, *private_ids]
    assert [row["id"] for row in first_page] == expected[:200]
    assert all("workspace_id" not in row for row in first_page)
    second = owner.get("/api/events", params={"after": first_page[-1]["id"]})
    assert second.status_code == 200, second.text
    assert [row["id"] for row in second.json()] == expected[200:]
    assert owner.get("/api/events", params={"after": expected[-1]}).json() == []
    assert owner.get("/api/events", params={"after": expected[-1] + 100}).json() == []
    assert owner.get("/api/events", params={"after": -1}).status_code == 422


@pytest.mark.parametrize("project_first", [False, True])
def test_busy_web_reader_releases_fences_for_either_writer_lock_order(isolated_database, monkeypatch, project_first):
    owner, user = account()
    project = create(owner)
    source_key, project_key = str(user["workspace_id"]), "project:" + project["id"]
    ready, proceed, prefix, release = Event(), Event(), Event(), Event()
    writer_state = {}

    def on_lock(key):
        if project_first and key == source_key:
            prefix.set()
            assert release.wait(5), "Reader prefix was not released"

    state = observe_reader(monkeypatch, user, on_lock)

    def write():
        with connection(user["id"]) as db:
            db.execute("SET LOCAL statement_timeout='8s'")
            writer_state["pid"] = db.info.backend_pid
            first, second = (project_key, source_key) if project_first else (source_key, project_key)
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (first,))
            ready.set()
            assert proceed.wait(5), "Writer was not resumed"
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (second,))

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(write)
        try:
            assert ready.wait(5), "Writer did not acquire its first fence"
            reader = pool.submit(owner.get, "/api/events")
            if project_first:
                assert prefix.wait(5), "Reader did not acquire the source prefix"
                proceed.set()
                wait_for_lock(writer_state["pid"], state["pid"])
                release.set()
            response = reader.result(timeout=5)
            assert response.status_code == 503, response.text
            assert response.headers["retry-after"] == "1"
            proceed.set()
            writer.result(timeout=5)
        finally:
            proceed.set()
            release.set()
    assert owner.get("/api/events").status_code == 200


def event_response(client, after, last_event=None):
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    headers = [(b"cookie", ("lumen_session=" + client.cookies["lumen_session"]).encode())]
    if last_event is not None:
        headers.append((b"last-event-id", str(last_event).encode()))
    request = Request({"type": "http", "method": "GET", "path": "/api/events/stream",
                       "query_string": b"", "headers": headers}, receive)
    return stream(request, after=after, user=current_user(request))


@pytest.mark.parametrize("revoke", [False, True])
def test_busy_sse_reconnect_preserves_last_event_id_and_project_access(isolated_database, revoke):
    owner, actor = account()
    reader, user = account()
    project = create(owner)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project["id"], user["id"]))
        after = db.execute("SELECT coalesce(max(id),0) AS id FROM events").fetchone()["id"]
    with connection(user["id"]) as db:
        content.event(db, user["workspace_id"], "test.before", {})
        previous = db.execute("SELECT max(id) AS id FROM events").fetchone()["id"]

    async def exercise():
        response = event_response(reader, after)
        try:
            assert (await anext(response.body_iterator)).startswith(f"id: {previous}\n")
            with connection(actor["id"]) as writer:
                changed(writer, project["id"], {"id": project["id"]})
                pending = writer.execute("SELECT max(id) AS id FROM events").fetchone()["id"]
                with connection(user["id"]) as db:
                    content.event(db, user["workspace_id"], "test.after", {})
                    newer = db.execute("SELECT max(id) AS id FROM events").fetchone()["id"]
                retry = await anext(response.body_iterator)
                assert retry == "retry: 1000\n\n" and "id:" not in retry and "revoked" not in retry
                with pytest.raises(StopAsyncIteration):
                    await anext(response.body_iterator)
            if revoke:
                with connection() as db:
                    db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (project["id"], user["id"]))
            resumed = event_response(reader, 0, last_event=previous)
            try:
                expected = [newer] if revoke else [pending, newer]
                for identity in expected:
                    frame = await anext(resumed.body_iterator)
                    assert frame.startswith(f"id: {identity}\n")
                assert await anext(resumed.body_iterator) == ": keepalive\n\n"
            finally:
                await resumed.body_iterator.aclose()
        finally:
            await response.body_iterator.aclose()

    asyncio.run(exercise())


def test_web_event_fences_follow_mobile_order_and_recheck_project_read_access(isolated_database, monkeypatch):
    owner, owner_user = account()
    reader, user = account()
    projects = [create(owner, "First"), create(owner, "Second")]
    hidden = create(owner, "Not shared")
    with connection() as db:
        for project in projects:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project["id"], user["id"]))
    with connection(owner_user["id"]) as db:
        for project in [*projects, hidden]:
            changed(db, project["id"], {"id": project["id"]})
    state = observe_reader(monkeypatch, user)
    response = reader.get("/api/events")
    assert response.status_code == 200, response.text
    visible = {row["project_id"] for row in response.json()}
    assert visible == {project["id"] for project in projects}
    assert state["locks"] == [str(user["workspace_id"]), *["project:" + identity for identity in sorted(visible)]]
    assert "project:" + hidden["id"] not in state["locks"]

    with connection() as db:
        db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (projects[0]["id"], user["id"]))
    state["locks"].clear()
    response = reader.get("/api/events")
    assert response.status_code == 200, response.text
    assert {row["project_id"] for row in response.json()} == {projects[1]["id"]}
    assert state["locks"] == [str(user["workspace_id"]), "project:" + projects[1]["id"]]
