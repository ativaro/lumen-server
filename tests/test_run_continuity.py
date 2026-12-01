"""Stage 1b of the one run path (docs/lumen-agent/zielbild.md, point 4): a run lives in a folder of its
own, waits for a Yes and continues in the same engine session.

The model is scripted through the debug engine seam, which has no engine and no session. What the seam
does not reach is covered by the Rust tests of `engine_process.rs` and `taskexec_resume.rs` and by the
probe with the real engine that `docs/agent-continuity.md` records.
"""
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
from database import connection
from test_auth import account
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_rust_service_calls import service
from test_taskexec import submit
from test_taskexec_tools import call, receipts, value


# One peer and one server key: the server keeps the key it started with.
modern = pytest.mark.parametrize("peer", ["modern"], indirect=True)


def folder(data, user, task):
    """Where the worker keeps the engine profile of one task (`engine_process::run_folder`)."""
    return Path(data) / "engines" / str(user["id"]) / "account" / "runtime" / f"run-{task}"


def settle(task):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (task,)).fetchone()


def keep(path):
    """What the engine leaves in its profile: its session store."""
    (path / "data").mkdir(parents=True)
    (path / "data" / "opencode.db").write_text("sessions")


@pytest.mark.parametrize("ending", ["completed", "failed"])
def test_the_folder_of_a_run_goes_when_the_run_is_over(monkeypatch, tmp_path, isolated_database, rust_server, ending):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    identity = submit(client, tools=True)
    keep(folder(tmp_path, user, identity))

    def script(task, context, check, progress):
        assert folder(tmp_path, user, identity).is_dir()
        if ending == "failed":
            raise RuntimeError("A fixed text")
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == ending
    assert not folder(tmp_path, user, identity).exists()


def test_the_clock_removes_the_folders_of_runs_that_are_over_and_nothing_else(monkeypatch, tmp_path, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    states = ["queued", "running", "waiting_approval", "pause_requested",
              "completed", "failed", "cancelled", "interrupted", "paused"]
    tasks = {state: submit(client, f"Task {state}", tools=True) for state in states}
    with connection() as db:
        for state, identity in tasks.items():
            db.execute("UPDATE tasks SET state=%s WHERE id=%s", (state, identity))
    for identity in [*tasks.values(), str(uuid4())]:
        keep(folder(tmp_path, user, identity))
    other = tmp_path / "engines" / str(user["id"]) / "account" / "runtime" / "probe-live"
    other.mkdir()
    gone = {name for name in ["completed", "failed", "cancelled", "interrupted", "paused"]}
    assert native_worker.step("engines")["removed"] == len(gone) + 1  # and the folder of a task that is not stored
    for state, identity in tasks.items():
        assert folder(tmp_path, user, identity).exists() == (state not in gone), state
    assert other.exists()
    assert native_worker.step("engines")["removed"] == 0


def waiting_service(peer, rust_server):
    owner, user, body = service(peer, rust_server)
    return owner, user, body


def ask(user, task, service_id, generation):
    """A request of the run waits for the person: what a tool that proposes a service operation leaves."""
    identity = uuid4()
    with connection(user["id"]) as db:
        db.execute("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,state,task_id,task_generation) "
                   "VALUES(%s,%s,%s,%s,1,'change',%s,'pending',%s,%s)",
                   (identity, service_id, user["id"], user["data_owner"], Jsonb({"value": 7}), task, generation))
    return identity


def answer(user, task, call_id, state, result):
    """The person's answer as `service_decision::resume` and `settle_service_call` store it."""
    with connection(user["id"]) as db:
        db.execute("UPDATE service_calls SET state=%s,status_code=%s,result=%s WHERE id=%s",
                   (state, 200 if state == "completed" else None, Jsonb(result), call_id))
        db.execute("UPDATE tasks SET state='queued',generation=generation+1,lease_until=NULL WHERE id=%s", (task,))
        db.execute("UPDATE outbox SET queued=false WHERE task_id=%s", (task,))


@modern
def test_a_run_that_needs_a_yes_waits_and_continues_in_its_session(monkeypatch, tmp_path, peer, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, body = waiting_service(peer, rust_server)
    identity = submit(owner, tools=True)
    keep(folder(tmp_path, user, identity))
    seen = {"asked": []}

    def script(task, context, check, progress):
        native = task["_native"]
        if task["generation"] == 1:
            seen["before"] = value(call(native, "lumen_notes_search", {"query": "a"}, 2))
            seen["asked"].append(ask(user, task["id"], body["id"], task["generation"]))
            # The call that finds the request open is answered as usual; then the run waits.
            seen["during"] = value(call(native, "lumen_notes_search", {"query": "b"}, 3))
            seen["refused"] = call(native, "lumen_notes_search", {"query": "c"}, 4)
            return "Never published"
        seen["resumed"] = (task["generation"], task["prompt"], context)
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    waiting = settle(identity)
    assert waiting["state"] == "waiting_approval", waiting["error"]
    assert waiting["lease_until"] is None and waiting["result"] == "" and waiting["generation"] == 1
    # The call before the request and the one that found it open ran; the next one was not executed.
    assert [(row["name"], row["arguments"]["query"], row["state"]) for row in receipts(identity)] == [
        ("lumen_notes_search", "a", "completed"), ("lumen_notes_search", "b", "completed")]
    assert seen["refused"]["isError"] and "waits for the person" in seen["refused"]["content"][0]["text"]
    with connection() as db:
        told = db.execute("SELECT title,kind FROM notifications WHERE task_id=%s", (identity,)).fetchall()
    assert [(row["title"], row["kind"]) for row in told] == [("Eine Dienstanfrage wartet auf deine Freigabe", "decision")]
    # The run keeps its folder while it waits: no engine seat, no lease.
    assert folder(tmp_path, user, identity).is_dir()
    assert native_worker.step("engines")["removed"] == 0

    # The person says Yes. The run continues where it was: its session and folder are still there.
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    answer(user, identity, seen["asked"][0], "completed", {"value": "Synthetic result"})
    native_worker.execute(identity, generation=2)
    task = settle(identity)
    assert task["state"] == "completed" and task["result"] == "Synthetic answer", task["error"]
    generation, prompt, context = seen["resumed"]
    assert generation == 2 and context == ""
    # No new task text: what was decided, with its state and result as data.
    assert "Synthetic question" not in prompt and "Synthetic result" in prompt
    assert str(seen["asked"][0]) in prompt and "completed" in prompt
    assert not folder(tmp_path, user, identity).exists()


@modern
def test_a_declined_request_is_told_as_not_carried_out(monkeypatch, tmp_path, peer, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, body = waiting_service(peer, rust_server)
    identity = submit(owner, tools=True)
    keep(folder(tmp_path, user, identity))
    seen = {}

    def script(task, context, check, progress):
        if task["generation"] == 1:
            seen["id"] = ask(user, task["id"], body["id"], task["generation"])
            value(call(task["_native"], "lumen_notes_search", {"query": "a"}, 2))
            return "Never published"
        seen["prompt"] = task["prompt"]
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval"
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    answer(user, identity, seen["id"], "declined", None)
    native_worker.execute(identity, generation=2)
    assert settle(identity)["state"] == "completed"
    assert "declined" in seen["prompt"] and "nothing was sent" in seen["prompt"]


def test_a_continuation_without_its_folder_is_not_a_new_start(monkeypatch, tmp_path, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    identity = submit(client, tools=True)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic',generation=2,state='queued' WHERE id=%s", (identity,))
    ran = []
    monkeypatch.setattr(native_worker, "run", lambda *args: ran.append(args) or "Never")
    native_worker.execute(identity, generation=2)
    task = settle(identity)
    # No second session that could repeat what the first one did: the run ends and says why.
    assert not ran and task["state"] == "failed"
    assert task["error"].startswith("Der Lauf konnte nicht fortgesetzt werden")
