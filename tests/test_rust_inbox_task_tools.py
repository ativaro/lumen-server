"""Personal to-dos use real persisted tool calls and the ordinary object store."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools, running, receipt
import tool_dispatch as assistant_tools
from database import connection
from native_tool import _run
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def task_tools(inbox_target, drive_tools):
    return drive_tools


def invoke(task, name, arguments, call=None):
    return assistant_tools.invoke(task, name, arguments, call or receipt(task, name, arguments))


def test_native_task_tools_share_http_records_and_operation_identity(task_tools):
    assert all(assistant_tools.TOOLS[name]["native"] for name in ("lumen_inbox_tasks", "lumen_inbox_task_create"))
    owner, user = account()
    task = running(owner, user)
    arguments = dict(title="  Reise planen  ", body="🌿" * 12000, due="2026-11-08")
    call = receipt(task, "lumen_inbox_task_create", arguments)
    row = invoke(task, "lumen_inbox_task_create", arguments, call)
    assert row["url"] == "/?app=inbox&area=tasks" and row["title"] == "Reise planen"
    assert row["state"] == "ready" and not row["done"]
    assert invoke(task, "lumen_inbox_task_create", arguments, call) == row
    assert owner.get("/api/inbox/tasks/" + row["id"] + "/content").json()["body"] == arguments["body"]
    assert invoke(task, "lumen_inbox_tasks", {"status": "due", "on": "2026-11-08"})["items"][0]["id"] == row["id"]
    other, stranger = account()
    assert invoke(running(other, stranger), "lumen_inbox_tasks", {})["items"] == []
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_tasks").fetchone()["n"] == 1
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM storage_objects").fetchone()["n"] == 1


def test_native_task_tools_enforce_private_audience_and_saved_receipt(task_tools):
    from test_project_collections import shared_project
    owner, user = account()
    _, stranger = account()
    shared = shared_project(user, stranger)
    task = running(owner, user, destination=shared["data_owner"])
    call = receipt(task, "lumen_inbox_tasks", {})
    with pytest.raises(HTTPException) as denied:
        _run("lumen_inbox_tasks", dict(task=str(task["id"]), call=str(call), generation=task["generation"]))
    assert denied.value.status_code == 403
    task = running(owner, user)
    args = dict(title="No cancelled write")
    call = receipt(task, "lumen_inbox_task_create", args)
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
    with pytest.raises(HTTPException) as denied:
        _run("lumen_inbox_task_create", dict(task=str(task["id"]), call=str(call), generation=task["generation"]))
    assert denied.value.status_code == 409
    assert owner.get("/api/inbox/tasks").json()["items"] == []


def test_task_source_reads_native_objects_and_preserves_text_pages(task_tools, monkeypatch):
    import object_store as storage
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner, user = account()
    body = "\x01" * 12000
    row = owner.post("/api/inbox/tasks", json={"operation_id": "252c6872-bc05-433b-a1c4-60bd7cb20143", "title": "Complete source", "body": body}).json()
    def forbidden(*args, **kwargs):
        raise AssertionError("Task reader still opened storage through Python")
    monkeypatch.setattr(storage.Objects, "open", forbidden)
    task = running(owner, user)
    offset, parts = 0, []
    while True:
        result = invoke(task, "lumen_inbox_read", {"area": "tasks", "resource": row["id"], "offset": offset})
        assert result["title"] == "Complete source" and len(result["text"]) <= 24000
        parts.append(result["text"])
        if result["next_offset"] is None:
            break
        assert result["next_offset"] > offset
        offset = result["next_offset"]
    assert json.loads("".join(parts))["body"] == body
    device = owner.post("/api/devices", json={"name": "Task reader", "capabilities": ["inbox"]}).json()
    token = mcp.caller.set(token_user(device["token"]))
    try:
        assert json.loads(mcp.lumen_inbox_read("tasks")["text"])["items"][0]["id"] == row["id"]
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []}).raise_for_status()
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_inbox_read("tasks", row["id"])
        assert denied.value.status_code == 403
    finally:
        mcp.caller.reset(token)


def test_native_cancellation_during_task_body_write_never_publishes(task_tools):
    owner, user = account()
    task = running(owner, user)
    call = receipt(task, "lumen_inbox_task_create", {"title": "Interrupted task", "body": "Must remain pending"})
    proof = dict(task=str(task["id"]), call=str(call), generation=task["generation"])
    key = uuid4().int & 0x7FFFFFFF
    with connection() as db:
        db.execute(f"CREATE FUNCTION task_tool_write_barrier() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_advisory_lock({key}); RETURN NEW; END $$")
        db.execute("CREATE TRIGGER task_tool_write_barrier BEFORE INSERT ON storage_objects FOR EACH ROW EXECUTE FUNCTION task_tool_write_barrier()")
    try:
        with connection() as held, ThreadPoolExecutor(max_workers=1) as pool:
            held.execute("SELECT pg_advisory_lock(%s)", (key,))
            future = pool.submit(_run, "lumen_inbox_task_create", proof)
            try:
                deadline = time.monotonic() + 2
                while True:
                    with connection() as db:
                        waiting = db.execute("SELECT 1 FROM pg_locks WHERE locktype='advisory' AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) AND NOT granted AND objid=%s", (key,)).fetchone()
                    if waiting:
                        break
                    assert time.monotonic() < deadline, "Writer did not reach isolated barrier"
                    time.sleep(.01)
                with connection() as db:
                    db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
            finally:
                held.execute("SELECT pg_advisory_unlock(%s)", (key,))
            with pytest.raises(HTTPException) as cancelled:
                future.result()
            assert cancelled.value.status_code == 409
        with connection() as db:
            assert db.execute("SELECT state FROM inbox_tasks").fetchone()["state"] == "pending"
            assert db.execute("SELECT count(*) n FROM storage_objects").fetchone()["n"] == 1
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER task_tool_write_barrier ON storage_objects")
            db.execute("DROP FUNCTION task_tool_write_barrier()")


@pytest.mark.parametrize("scope", ["project", "watch"])
@pytest.mark.parametrize("name", ["lumen_inbox_tasks", "lumen_inbox_contacts"])
def test_native_task_reader_cannot_escape_limited_conversation(task_tools, scope, name):
    owner, user = account()
    task = running(owner, user)
    with connection(user["id"]) as db:
        if scope == "project":
            project = db.execute("INSERT INTO project_collections(id,owner_id,title,notes) VALUES(%s,%s,'Limited conversation','') RETURNING id,revision", (uuid4(), user["id"])).fetchone()
            db.execute("INSERT INTO project_chat_contexts(task_id,project_id,project_revision,metadata,sources) VALUES(%s,%s,%s,'{}','[]')", (task["id"], project["id"], project["revision"]))
        else:
            from psycopg.types.json import Jsonb
            db.execute("UPDATE tasks SET watch_snapshot=%s WHERE id=%s", (Jsonb({"sources":[]}),task["id"]))
    call = receipt(task, name, {})
    with pytest.raises(HTTPException) as denied:
        _run(name, dict(task=str(task["id"]), call=str(call), generation=task["generation"]))
    assert denied.value.status_code == 403
