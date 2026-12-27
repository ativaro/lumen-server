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
from test_chat import group, ok, send
from test_chat_lumen import people as people  # noqa: F401
from test_held_changes import decide, steps
from test_inbox_tasks import inbox_target as inbox_target
from test_tool_rights import autonomous, levels, routine_task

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


@pytest.mark.parametrize("name", ["lumen_inbox_tasks", "lumen_inbox_contacts"])
def test_native_task_reader_cannot_escape_limited_conversation(task_tools, name):
    owner, user = account()
    task = running(owner, user)
    with connection(user["id"]) as db:
        project = db.execute("INSERT INTO project_collections(id,owner_id,title,notes) VALUES(%s,%s,'Limited conversation','') RETURNING id,revision", (uuid4(), user["id"])).fetchone()
        db.execute("INSERT INTO project_chat_contexts(task_id,project_id,project_revision,metadata,sources) VALUES(%s,%s,%s,'{}','[]')", (task["id"], project["id"], project["revision"]))
    call = receipt(task, name, {})
    with pytest.raises(HTTPException) as denied:
        _run(name, dict(task=str(task["id"]), call=str(call), generation=task["generation"]))
    assert denied.value.status_code == 403


# The same tool changes a task it is given by `id` and `revision`: what a call does not name stays, null or empty takes away.

def tool(task, arguments):
    return invoke(task, "lumen_inbox_task_create", arguments)


def read(owner, row):
    return ok(owner.get("/api/inbox/tasks/" + row["id"]))


def change(row, **fields):
    return dict(id=row["id"], revision=row["revision"], **fields)


def test_a_change_moves_ticks_and_renames_and_leaves_what_it_does_not_name(task_tools):
    owner, user = account()
    task = running(owner, user)
    row = tool(task, dict(title="Rechnung zahlen", body="Betrag 40", due="2026-12-30"))
    moved = tool(task, change(row, due="2027-01-04"))
    assert (moved["title"], moved["due"], moved["done"], moved["revision"]) == ("Rechnung zahlen", "2027-01-04", False, row["revision"] + 1)
    ticked = tool(task, change(moved, done=True))
    assert (ticked["title"], ticked["due"], ticked["done"]) == ("Rechnung zahlen", "2027-01-04", True)
    renamed = tool(task, change(ticked, title="  Miete zahlen ", due=None))
    assert (renamed["title"], renamed["due"], renamed["done"]) == ("Miete zahlen", None, True)
    dated = tool(task, change(renamed, due="2027-02-01", done=False))
    emptied = tool(task, change(dated, due=""))
    assert (emptied["due"], emptied["done"], emptied["url"]) == (None, False, "/?app=inbox&area=tasks")
    assert read(owner, row) == {key: value for key, value in emptied.items() if key != "url"}
    assert owner.get(f"/api/inbox/tasks/{row['id']}/content").json()["body"] == "Betrag 40"
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_tasks").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM inbox_task_edits").fetchone()["n"] == 0


def test_a_change_that_cannot_be_read_changes_nothing(task_tools):
    owner, user = account()
    task = running(owner, user)
    row = tool(task, dict(title="Bleibt so", body="x", due="2026-12-30"))
    for arguments in (
        dict(revision=row["revision"], done=True),
        dict(title="Neu", done=True),
        dict(id=row["id"], done=True),
        dict(id=row["id"], revision=row["revision"]),
        change(row, title=""),
        change(row, title="   "),
        change(row, due="morgen"),
        change(row, done=None),
        change(row, trashed=True),
        dict(id=str(uuid4()), revision=1, done=True),
        dict(id=row["id"], revision=row["revision"] + 1, done=True),
        {},
    ):
        with pytest.raises(HTTPException):
            tool(task, arguments)
    with connection(user["id"]) as db:
        now = db.execute("SELECT title,done,revision,due::text due,trashed FROM inbox_tasks").fetchall()
    assert [tuple(value.values()) for value in now] == [("Bleibt so", False, row["revision"], "2026-12-30", False)]


def test_an_unwatched_run_that_read_others_ticks_only_with_her_yes_and_takes_it_back(task_tools, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Haken alles ab."))
    made = ok(anna.client.post("/api/inbox/tasks", json=dict(operation_id=str(uuid4()), title="Angebot teilen", body="bis Freitag")))
    levels(anna.client, tasks="unasked")
    autonomous(anna.client, True)
    task = routine_task(anna.client, anna.account)
    tool_dispatch = assistant_tools
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    held = tool_dispatch.invoke(task, "lumen_inbox_task_create", change(made, done=True))
    assert held["done"] is False and held["act"] and not read(anna.client, made)["done"]
    [step] = steps(anna, task)
    assert (step["label"], step["area"], step["names"][made["id"]]) == ("Aufgabe speichern", "tasks", "Angebot teilen")
    assert "Fremdes" in step["why"][0], step["why"]
    assert decide(anna, step)["state"] == "done"
    now = read(anna.client, made)
    assert now["done"] and now["title"] == "Angebot teilen"
    assert ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    back = read(anna.client, made)
    assert (back["done"], back["trashed"], back["title"]) == (False, False, "Angebot teilen")


def test_two_held_changes_of_one_task_are_both_taken_and_both_taken_back(task_tools):
    owner, user = account()
    made = ok(owner.post("/api/inbox/tasks", json=dict(operation_id=str(uuid4()), title="Alt", body="", due="2026-12-30")))
    task = routine_task(owner, user)
    for fields in (dict(title="Neu"), dict(done=True, due=None)):
        assert assistant_tools.invoke(task, "lumen_inbox_task_create", change(made, **fields))["act"]
    who = type("Who", (), dict(client=owner))
    waiting = steps(who, task)
    assert [decide(who, step)["state"] for step in waiting] == ["done", "done"]
    now = read(owner, made)
    assert (now["title"], now["done"], now["due"]) == ("Neu", True, None)
    for step in reversed(waiting):
        assert ok(owner.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    back = read(owner, made)
    assert (back["title"], back["done"], back["due"], back["trashed"]) == ("Alt", False, "2026-12-30", False)


def test_a_task_made_and_changed_without_asking_is_taken_back_step_by_step(task_tools):
    owner, user = account()
    levels(owner, tasks="unasked")
    autonomous(owner, True)
    task = routine_task(owner, user)
    made = tool(task, dict(title="Neu", due="2026-12-30"))["result"]
    ticked = tool(task, change(made, done=True, title="Erledigt"))["result"]
    who = type("Who", (), dict(client=owner))
    taken = steps(who, task)
    assert [(step["state"], step["can_undo"]) for step in taken] == [("done", True), ("done", True)]
    assert read(owner, ticked)["done"]
    assert ok(owner.post(f"/api/acts/{taken[1]['id']}/undo", json={}))["state"] == "undone"
    back = read(owner, ticked)
    assert (back["title"], back["done"], back["trashed"]) == ("Neu", False, False)
    assert ok(owner.post(f"/api/acts/{taken[0]['id']}/undo", json={}))["state"] == "undone"
    assert read(owner, ticked)["trashed"]


def test_take_back_leaves_what_somebody_changed_since(task_tools):
    owner, user = account()
    made = ok(owner.post("/api/inbox/tasks", json=dict(operation_id=str(uuid4()), title="Alt", body="")))
    levels(owner, tasks="unasked")
    autonomous(owner, True)
    task = routine_task(owner, user)
    ticked = tool(task, change(made, done=True))["result"]
    ok(owner.patch("/api/inbox/tasks/" + made["id"], json=dict(revision=ticked["revision"], done=False, trashed=False)))
    [step] = steps(type("Who", (), dict(client=owner)), task)
    assert owner.post(f"/api/acts/{step['id']}/undo", json={}).status_code == 409
    assert not read(owner, made)["done"]


def test_a_program_on_a_paired_computer_has_no_tool_that_changes_a_task(task_tools):
    import paired_mcp
    owner, _ = account()
    made = ok(owner.post("/api/inbox/tasks", json=dict(operation_id=str(uuid4()), title="Bleibt offen", body="")))
    device = owner.post("/api/devices", json={"name": "Programm", "capabilities": ["inbox", "tasks"]}).json()
    with pytest.raises(HTTPException):
        paired_mcp.call("lumen_inbox_task_create", change(made, done=True), bearer=device["token"])
    assert not read(owner, made)["done"]


def stored(row):
    with connection() as db:
        return db.execute("SELECT body_key FROM inbox_tasks WHERE id=%s", (row["id"],)).fetchone()["body_key"]


def collected(key):
    """Whether the object is handed to the collector, which takes it at once."""
    with connection() as db:
        return db.execute("SELECT count(*) n FROM storage_gc WHERE key=%s", (key,)).fetchone()["n"] == 1


def text(owner, row):
    return ok(owner.get(f"/api/inbox/tasks/{row['id']}/content"))["body"]


def test_a_new_text_replaces_the_old_one(task_tools):
    owner, user = account()
    task = running(owner, user)
    row = tool(task, dict(title="Umzug", body="alt", due="2026-12-30"))
    old = stored(row)
    changed = tool(task, change(row, body="neu", done=True))
    assert (changed["title"], changed["due"], changed["done"], changed["revision"]) == ("Umzug", "2026-12-30", True, row["revision"] + 1)
    assert text(owner, row) == "neu" and collected(old) and not collected(stored(row))
    emptied = tool(task, change(changed, body=""))
    assert text(owner, row) == "" and emptied["done"]
    same = tool(task, change(emptied, body="", title="Umzug 2"))
    assert same["title"] == "Umzug 2" and text(owner, row) == ""
    with pytest.raises(HTTPException) as stale:
        tool(task, change(row, body="zu spät"))
    assert stale.value.status_code == 409 and text(owner, row) == ""
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_task_edits").fetchone()["n"] == 2


def test_take_back_brings_the_old_text_back(task_tools):
    owner, user = account()
    made = ok(owner.post("/api/inbox/tasks", json=dict(operation_id=str(uuid4()), title="Brief", body="alt")))
    old = stored(made)
    task = routine_task(owner, user)
    assert assistant_tools.invoke(task, "lumen_inbox_task_create", change(made, body="neu", title="Brief 2"))["act"]
    who = type("Who", (), dict(client=owner))
    [step] = steps(who, task)
    assert text(owner, made) == "alt"
    assert decide(who, step)["state"] == "done"
    new = stored(made)
    assert text(owner, made) == "neu" and not collected(old)
    assert ok(owner.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert (text(owner, made), read(owner, made)["title"]) == ("alt", "Brief")
    assert collected(new) and not collected(old)


# The steps of one card, or of one run, follow each other: also into the bin and out of it again.

def made_in_the_app(owner, **fields):
    return ok(owner.post("/api/inbox/tasks", json=dict(dict(operation_id=str(uuid4()), title="Brief", body="alt"), **fields)))


def binned(task, row, revision=None):
    return invoke(task, "lumen_trash", dict(action="trash", items=[dict(kind="inbox_task", id=row["id"], revision=revision or row["revision"])]))


def taken_back(owner, rows):
    for step in reversed(rows):
        answer = owner.post(f"/api/acts/{step['id']}/undo", json={})
        assert answer.status_code == 200 and answer.json()["state"] == "undone", answer.text


@pytest.mark.parametrize("fields", [dict(body="neu"), dict(done=True), None], ids=["text", "tick", "made here"])
def test_what_was_changed_and_then_put_away_is_taken_back_step_by_step(task_tools, fields):
    owner, user = account()
    who = type("Who", (), dict(client=owner))
    levels(owner, tasks="unasked")
    autonomous(owner, True)
    task = routine_task(owner, user)
    if fields is None:
        row = tool(task, dict(title="Brief", body="alt"))["result"]
        last = row
    else:
        row = made_in_the_app(owner)
        last = tool(task, change(row, **fields))["result"]
    assert binned(task, row, last["revision"])["done"] is True
    taken_back(owner, steps(who, task))
    back = read(owner, row)
    assert (back["done"], back["trashed"], text(owner, row)) == (False, fields is None, "alt")


def test_a_tick_and_the_bin_on_one_card_are_both_allowed_and_taken_back(task_tools):
    owner, user = account()
    who = type("Who", (), dict(client=owner))
    row = made_in_the_app(owner)
    task = routine_task(owner, user)
    assert tool(task, change(row, done=True))["act"] and binned(task, row)["act"]
    waiting = steps(who, task)
    assert [decide(who, step)["state"] for step in waiting] == ["done", "done"]
    now = read(owner, row)
    assert (now["done"], now["trashed"]) == (True, True)
    taken_back(owner, waiting)
    now = read(owner, row)
    assert (now["done"], now["trashed"]) == (False, False)


def test_a_new_text_she_allowed_stays_when_a_later_step_repeats_the_old_one(task_tools):
    owner, user = account()
    who = type("Who", (), dict(client=owner))

    def card(row, *changes):
        task = routine_task(owner, user)
        for fields in changes:
            assert tool(task, change(row, **fields))["act"]
        waiting = steps(who, task)
        assert [decide(who, step)["state"] for step in waiting] == ["done"] * len(changes)
        return waiting

    one, two = made_in_the_app(owner), made_in_the_app(owner)
    first = card(one, dict(body="neu"), dict(done=True, body="alt"))
    assert (text(owner, one), read(owner, one)["done"]) == ("neu", True)
    # Also where the first step of the card did not touch the text.
    second = card(two, dict(done=True), dict(body="neu"), dict(title="Brief 2", body="alt"))
    assert (text(owner, two), read(owner, two)["title"], read(owner, two)["done"]) == ("neu", "Brief 2", True)
    for row, rows in ((one, first), (two, second)):
        taken_back(owner, rows)
        assert (text(owner, row), read(owner, row)["title"], read(owner, row)["done"]) == ("alt", "Brief", False)


def test_a_later_step_of_the_card_that_takes_the_change_back_is_made(task_tools):
    owner, user = account()
    who = type("Who", (), dict(client=owner))
    made = made_in_the_app(owner, due="2026-12-30")
    task = routine_task(owner, user)
    for fields in (dict(done=True, title="Anders", due=None, body="neu"), dict(done=False, title="Brief", due="2026-12-30", body="alt")):
        assert tool(task, change(made, **fields))["act"]
    waiting = steps(who, task)
    assert [decide(who, step)["state"] for step in waiting] == ["done", "done"]
    now = read(owner, made)
    assert (now["title"], now["done"], now["due"], text(owner, made)) == ("Brief", False, "2026-12-30", "alt")
    taken_back(owner, waiting)
    now = read(owner, made)
    assert (now["title"], now["done"], now["due"], text(owner, made)) == ("Brief", False, "2026-12-30", "alt")


def test_a_model_that_fills_every_field_makes_a_new_task(task_tools):
    owner, user = account()
    who = type("Who", (), dict(client=owner))
    task = running(owner, user)
    row = tool(task, dict(id=None, revision=None, title="Neu", body="", due=None, done=False, source_id=None))
    assert (row["title"], row["done"], row["revision"]) == ("Neu", False, 1)
    # Also as a step that waits for her.
    unwatched = routine_task(owner, user)
    assert tool(unwatched, dict(title="Später", done=False))["act"]
    [step] = steps(who, unwatched)
    assert decide(who, step)["state"] == "done"
    # A change that forgot its id makes nothing, and no task is born ticked.
    for arguments in (dict(title="x", revision=1), dict(title="x", done=True), dict(id=None, done=True)):
        with pytest.raises(HTTPException):
            tool(task, arguments)
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_tasks").fetchone()["n"] == 2
