import os
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from test_auth import account
from server.db import connection
from server.content import event
from server.worker import execute
from server.files import storage


def test_result_is_real_scoped_artifact_and_symlink_cannot_escape(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, user = account()
    b, _ = account()
    task = a.post(
        "/api/tasks",
        json=dict(
            workspace_id=str(user["workspace_id"]),
            prompt="Report",
            kind="summary",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    execute(task["id"])
    result = a.get("/api/tasks/" + task["id"]).json()
    identity = result["artifact_id"]
    assert identity and result["state"] == "completed"
    assert a.get("/api/files/" + identity + "/content").content.decode() == result["result"]
    assert b.get("/api/files/" + identity + "/content").status_code == 404
    execute(task["id"])
    assert a.get("/api/files", params={"workspace": str(user["workspace_id"])}).json() == []
    assert a.get("/api/files/" + identity).json()["purpose"] == "task_result"
    secret = tmp_path / "private"
    secret.write_text("NOT SHARED")
    (storage() / identity).unlink()
    (storage() / identity).symlink_to(secret)
    assert a.get("/api/files/" + identity + "/content").status_code == 404
    (storage() / identity).unlink()
    os.mkfifo(storage() / identity)
    assert a.get("/api/files/" + identity + "/content").status_code == 404


def test_event_cursor_replay_access_and_concurrent_contexts():
    a, user = account()
    b, other = account()
    workspace = str(user["workspace_id"])

    def write(_):
        with connection(user["id"]) as db:
            event(db, user["workspace_id"], "test.changed", {"id": str(uuid4())})

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, range(12)))
    rows = a.get("/api/events", params={"workspace": workspace}).json()
    assert len(rows) == 12 and sorted(r["id"] for r in rows) == [r["id"] for r in rows]
    assert a.get("/api/events", params={"workspace": workspace, "after": rows[-1]["id"]}).json() == []
    assert b.get("/api/events", params={"workspace": workspace}).status_code == 403
    assert b.get("/api/events/stream", params={"workspace": workspace}).status_code == 403

    def read(person):
        with connection(person["id"]) as db:
            visible = db.execute("SELECT id FROM workspaces").fetchall()
            assert visible == [{"id": person["workspace_id"]}]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(read, [user, other] * 6))


def test_live_events_stop_when_session_is_revoked():
    import asyncio
    from starlette.requests import Request
    from server.events import stream

    a, user = account()
    with connection(user["id"]) as db:
        event(db, user["workspace_id"], "test.ready", {})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/events/stream",
            "headers": [(b"cookie", ("lumen_session=" + a.cookies.get("lumen_session")).encode())],
        },
        receive,
    )

    async def check():
        response = stream(request, user["workspace_id"], 0, user)
        first = await anext(response.body_iterator)
        assert "id:" in first and "test.ready" in first
        a.post("/api/auth/logout")
        final = await anext(response.body_iterator)
        assert "event: revoked" in final
        await response.body_iterator.aclose()

    asyncio.run(check())
