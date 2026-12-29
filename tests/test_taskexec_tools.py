"""Tools of a native task run (`rust/src/tool_dispatch.rs`): catalogue, receipts and replay rules.

The scripted model reaches the run's own listener exactly as an engine would.
"""
from contextlib import contextmanager
import json
import os
import socket
import struct
from threading import Event, Thread
import time
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
import pytest

import native_worker
from native_tool import reader_launcher
from database import connection
from test_auth import account
from test_calendar import dav_server as dav_server  # noqa: F401  (fixture: a synthetic CalDAV server)
from test_native_tools import offered, rpc
from test_rust_api import auth
from test_rust_calendar_remote import calendar_account as calendar_account  # noqa: F401  (fixture)
from test_rust_memory_support import bundle
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_taskexec import note, submit


ARGUMENTS = {"title": "Synthetic note", "body": "Written once"}
LIMIT = 16000  # `RESULT_LIMIT` in rust/src/tool_dispatch.rs
STOPPED = "Lumen stopped this tool connection. Check the task before retrying."


def call(native, name, arguments, identity):
    return rpc(native, "tools/call", {"name": name, "arguments": arguments}, identity).json()["result"]


def value(result):
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def receipts(identity):
    with connection() as db:
        return db.execute("SELECT * FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id", (identity,)).fetchall()


def run(identity):
    step = native_worker.step(f"execute:{identity}:1")
    with connection() as db:
        return step, db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def test_tools_are_listed_called_recorded_and_replayed(monkeypatch, isolated_database, rust_server):
    client, user = account()
    source = note(client, "Plan", "Synthetic source body", ai_allowed=True)
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = offered(native)
        found = value(call(native, "lumen_notes_search", {"query": "Plan"}, 2))
        seen["read"] = value(call(native, "lumen_notes_read", {"id": source["id"]}, 3))
        # A retried request returns its recorded result without a second receipt.
        assert value(call(native, "lumen_notes_read", {"id": source["id"]}, 3)) == seen["read"]
        seen["invalid"] = call(native, "lumen_notes_read", {"id": source["id"], "extra": True}, 4)
        seen["found"] = [row["id"] for row in found]
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert seen["found"] == [source["id"]] and seen["read"]["id"] == source["id"]
    assert {"lumen_notes_search", "lumen_notes_create", "lumen_conversation_read", "lumen_wait"} <= seen["names"]
    # Tools of a Code turn or project conversation do not belong to an ordinary task.
    assert not {"lumen_code_git", "lumen_project_source_read", "lumen_code_material_read"} & seen["names"]
    assert seen["invalid"]["isError"] and "inputSchema" in json.loads(seen["invalid"]["content"][0]["text"])
    rows = receipts(identity)
    assert [(row["name"], row["state"]) for row in rows] == [
        ("lumen_notes_search", "completed"), ("lumen_notes_read", "completed"), ("lumen_notes_read", "failed")]
    assert rows[1]["sources"] == [source["id"]] and rows[1]["source_revisions"] == {source["id"]: 1, "own:read": True}
    assert rows[2]["error"].startswith("Ungültige Werkzeugparameter: die Eingabe enthält ein unbekanntes Feld (erlaubt: ")
    # The next turn judges these receipts again with the source check an earlier server has too: the mark must not
    # be one that check refuses, or a rollback would end every such conversation.
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: check() or "Next answer")
    step, task = run(submit(client, "Und jetzt?", tools=True, parent_id=identity))
    assert task["state"] == "completed", task["error"]


@contextmanager
def late_model(data, seconds):
    """The worker's resident encoder, standing in: it answers each search late and without scores."""
    root = data / "memory-search"
    root.mkdir(parents=True, mode=0o700)
    server = socket.socket(socket.AF_UNIX)
    descriptor = os.open(root, os.O_DIRECTORY)
    server.bind(f"/proc/self/fd/{descriptor}/model.sock")
    os.close(descriptor)
    server.listen(4)
    asked = Event()

    def serve():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            with client, client.makefile("rb") as stream:
                stream.read(struct.unpack("!I", stream.read(4))[0])
                asked.set()
                time.sleep(seconds)
                answer = json.dumps(dict(mode="text", scores=[])).encode()
                client.sendall(struct.pack("!I", len(answer)) + answer)

    Thread(target=serve, daemon=True).start()
    try:
        yield asked
    finally:
        server.close()


def test_a_search_waiting_for_the_model_holds_no_lock_on_its_task(monkeypatch, tmp_path, isolated_database, rust_server):
    # The model takes longer than the database waits for a lock (2 s). Meanwhile the run proves its
    # lease and reports progress: both write the task row the search must not keep locked.
    client, user = account()
    source = note(client, "Plan", "Synthetic source body", ai_allowed=True)
    bundle(tmp_path / "model")
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "model"))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    seen = {}

    with late_model(tmp_path / "data", 2.5) as asked:
        def respond(task, context, check, progress):
            native = task["_native"]
            search = Thread(target=lambda: seen.update(found=value(call(native, "lumen_notes_search", {"query": "Plan"}, 2))))
            search.start()
            assert asked.wait(5)
            progress("Teil")
            search.join()
            check()
            return "Synthetic answer"

        monkeypatch.setattr(native_worker, "respond", respond)
        identity = submit(client, tools=True)
        step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert [row["id"] for row in seen["found"]] == [source["id"]]
    assert [(row["name"], row["state"]) for row in receipts(identity)] == [("lumen_notes_search", "completed")]


NOTICE = dict(kind="result", title="Synthetic notice", body="Stored late")
REVOKED = "Auftrag abgebrochen oder Berechtigung entzogen."


def slow_notices(seconds):
    """Storing a notification takes this long: its tool call keeps its transaction open inside one statement."""
    with connection() as db:
        db.execute(f"CREATE FUNCTION slow_notice() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep({seconds}); RETURN NEW; END $$")
        db.execute("CREATE TRIGGER slow_notice BEFORE INSERT ON notifications FOR EACH ROW EXECUTE FUNCTION slow_notice()")


def notify_late(native, seen):
    """Start lumen_notification_send; return its thread once its transaction waits inside the slow statement."""
    arguments = {"name": "lumen_notification_send", "arguments": NOTICE}
    sending = Thread(target=lambda: seen.update(told=rpc(native, "tools/call", arguments, 2, timeout=20).json()["result"]))
    sending.start()
    until = time.monotonic() + 10
    with connection() as db:
        while not db.execute("SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event='PgSleep'").fetchone():
            assert time.monotonic() < until, seen
            db.rollback()  # the activity view is read once per transaction
            time.sleep(0.05)
    return sending


def stored(identity):
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
        notices = db.execute("SELECT count(*) AS n FROM notifications WHERE title=%s", (NOTICE["title"],)).fetchone()["n"]
    return task, notices


def test_the_key_lock_of_a_tool_call_holds_state_and_generation_but_not_the_lease(isolated_database):
    # The rule of PostgreSQL the tool calls rely on, on the real table: an UPDATE takes the full row lock only when
    # it changes a column of a unique index. Since tasks_run_key those are generation and state, so a key lock
    # (FOR KEY SHARE) makes every change of them wait and lets lease, progress and trace pass.
    client, user = account()
    task = native_worker.running_task(user)["id"]
    writes = {
        "lease": "UPDATE tasks SET lease_until=now()+interval '60 seconds' WHERE id=%s",
        "progress": "UPDATE tasks SET result='Teil',updated=now() WHERE id=%s",
        "trace": "UPDATE tasks SET engine_trace='{}' WHERE id=%s",
        "stop": "UPDATE tasks SET state='cancelled' WHERE id=%s",
        "interruption": "UPDATE tasks SET state='interrupted' WHERE id=%s",
        "takeover": "UPDATE tasks SET generation=generation+1 WHERE id=%s",
        "stop route": "SELECT id FROM tasks WHERE id=%s FOR UPDATE",
    }

    def waits(statement):
        with connection() as db:
            db.execute("SET LOCAL lock_timeout='300ms'")
            try:
                db.execute(statement, (task,))
            except psycopg.errors.LockNotAvailable:
                return True
            finally:
                db.rollback()
        return False

    def waiting():
        with connection() as call:
            call.execute("SELECT id FROM tasks WHERE id=%s FOR KEY SHARE", (task,))
            return {name for name, statement in writes.items() if waits(statement)}

    assert waiting() == {"stop", "interruption", "takeover", "stop route"}
    # Without the index a key lock would let a stop through: the index is what keeps it out.
    with connection() as db:
        db.execute("DROP INDEX tasks_run_key")
    assert waiting() == {"stop route"}


def test_a_tool_call_that_keeps_its_transaction_open_does_not_fail_its_run(monkeypatch, isolated_database, rust_server):
    # Storing the notification takes longer than the database waits for a lock (2 s), all of it inside the tool
    # call's transaction. Meanwhile the run proves its lease and reports progress as its answer loop does: both
    # write the task row. The call holds only a key lock on that row, which those writes do not wait for.
    client, user = account()
    slow_notices(3.5)
    seen = {}

    def respond(task, context, check, progress):
        sending = notify_late(task["_native"], seen)
        before = stored(task["id"])[0]["lease_until"]
        progress("Teil")
        seen["renewed"] = stored(task["id"])[0]["lease_until"] > before
        seen["open"] = sending.is_alive()
        while sending.is_alive():
            progress("Teil")
            time.sleep(0.25)
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert seen["renewed"] and seen["open"] and value(seen["told"])["title"] == NOTICE["title"]
    assert stored(identity)[1] == 1
    assert [(row["name"], row["state"]) for row in receipts(identity)] == [("lumen_notification_send", "completed")]


def test_a_stop_during_an_open_tool_call_waits_for_the_call_and_keeps_its_record(monkeypatch, isolated_database, rust_server):
    # A stop never overtakes a call: what the call did is stored before the run ends. While the call stays open
    # longer than the database waits for a lock (2 s), the stop is refused as busy and may simply be repeated; a
    # stop within that time of the call's end waits for it and then stops the run.
    client, user = account()
    slow_notices(3.5)
    seen = {}

    def respond(task, context, check, progress):
        sending = notify_late(task["_native"], seen)
        started = time.monotonic()
        early = client.post(f"/api/tasks/{task['id']}/cancel")
        seen["early"] = (early.status_code, early.headers.get("retry-after"), time.monotonic() - started, sending.is_alive(),
                         stored(task["id"])[0]["state"])
        check()  # the refused stop changed nothing: the run is still live
        again = client.post(f"/api/tasks/{task['id']}/cancel")
        seen["again"] = (again.status_code, sending.is_alive(), stored(task["id"]))
        sending.join()
        with pytest.raises(RuntimeError, match=REVOKED):
            check()
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    run(identity)
    status, retry, seconds, open_, state = seen["early"]
    assert (status, retry, open_, state) == (503, "1", True, "running") and 1.9 < seconds < 3, seen["early"]
    status, _, (task, notices) = seen["again"]
    # When the repeated stop returns, the call has committed: its record is there and the task is stopped.
    assert status == 200 and task["state"] == "cancelled" and notices == 1, seen["again"]
    task, notices = stored(identity)
    assert task["state"] == "cancelled" and task["result"] != "Never published" and not task["artifact_id"] and notices == 1
    assert [(row["name"], row["state"]) for row in receipts(identity)] == [("lumen_notification_send", "completed")]


def test_a_live_run_with_an_open_tool_call_is_not_taken_over(monkeypatch, isolated_database, rust_server):
    # The lease is about to run out when the call opens its transaction. The run renews it while the call is open,
    # so neither the recovery of expired leases nor a second delivery of the job touches the run.
    client, user = account()
    slow_notices(3.5)
    seen, runs = {}, []

    def respond(task, context, check, progress):
        runs.append(task["id"])
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()+interval '1 second' WHERE id=%s", (task["id"],))
        sending = notify_late(task["_native"], seen)
        until = time.monotonic() + 2
        while time.monotonic() < until:
            check()
            time.sleep(0.25)
        native_worker.recover_expired()
        seen["second"] = native_worker.step(f"execute:{task['id']}:1")
        seen["state"] = stored(task["id"])[0]["state"]
        seen["open"] = sending.is_alive()
        sending.join()
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert seen["open"] and seen["state"] == "running" and seen["second"] == {"ran": "native"} and len(runs) == 1
    assert not seen["told"].get("isError") and stored(identity)[1] == 1


def test_a_run_that_no_longer_renews_is_interrupted_once_its_lease_has_run_out(monkeypatch, isolated_database, rust_server):
    # As after the death of a worker: nothing renews the lease, and it runs out while a call is open. That call
    # stores nothing for a run without a lease, and the recovery interrupts the run as before.
    client, user = account()
    slow_notices(3.5)
    seen = {}

    def respond(task, context, check, progress):
        sending = notify_late(task["_native"], seen)
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        seen["open"] = sending.is_alive()
        sending.join()
        native_worker.recover_expired()
        with pytest.raises(RuntimeError, match=REVOKED):
            check()
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    run(identity)
    task, notices = stored(identity)
    assert seen["open"] and seen["told"]["isError"] and notices == 0, seen
    assert task["state"] == "interrupted" and task["error"].startswith("Ausführung unterbrochen.") and task["result"] != "Never published"


MONTH = dict(start="2026-10-01", end="2026-11-01")
CALENDAR_TOOLS = {
    # What each tool asks, given the connected account, its calendar in Lumen and an appointment in it.
    "lumen_calendars_list": lambda account, calendar, event: dict(account_id=account),
    "lumen_inbox_calendar_events": lambda account, calendar, event: dict(calendar_id=calendar, **MONTH),
    "lumen_inbox_calendar_search": lambda account, calendar, event: dict(filters=dict(calendars=[calendar], **MONTH)),
    "lumen_inbox_calendar_availability": lambda account, calendar, event: dict(filters=dict(calendars=[calendar], **MONTH)),
    "lumen_news_since": lambda account, calendar, event: dict(area="calendar"),
    "lumen_inbox_rule_sources": lambda account, calendar, event: dict(category="calendar", calendar_id=calendar),
    "lumen_inbox_read": lambda account, calendar, event: dict(area="calendar", resource=event, calendar=calendar),
}


@pytest.mark.parametrize("name", CALENDAR_TOOLS)
def test_a_tool_waiting_for_a_calendar_server_holds_no_lock_on_its_task(monkeypatch, isolated_database, calendar_account, rust_server, name):
    # The calendar's server holds its answer back until the run has proven its lease and reported progress: both write
    # the task row, and wait at most 2 s for it. A tool that kept the row locked while it waits would fail the run.
    client, user, saved, peer = calendar_account
    client.post(f"/api/calendar/accounts/{saved['id']}/sync").raise_for_status()
    calendar = next(row["id"] for row in client.get("/api/calendar/overview").json() if row.get("account_id") == saved["id"])
    shown = rust_server.get(f"/api/calendar/view/{calendar}/events", headers=auth(client), params=MONTH)
    assert shown.status_code == 200, shown.text
    arguments = CALENDAR_TOOLS[name](saved["id"], calendar, shown.json()["items"][0]["id"])
    asked = peer["data"]
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        # The list of calendars is a discovery (PROPFIND), everything else reads appointments (REPORT).
        asked["blocked_discovery" if name == "lumen_calendars_list" else "blocked"] = True
        asking = Thread(target=lambda: seen.update(told=call(native, name, arguments, 2)))
        asking.start()
        assert asked["ready"].wait(10), seen
        progress("Teil")
        asked["release"].set()
        asking.join()
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert not seen["told"].get("isError"), seen["told"]
    assert [(row["name"], row["state"]) for row in receipts(identity)] == [(name, "completed")]


def test_a_large_result_reaches_the_model_as_its_beginning_and_it_reads_on_to_the_last_byte(monkeypatch, isolated_database, rust_server):
    client, user = account()
    # A page of the note tool is at most 12 000 characters of text; every quote and line break doubles in its JSON.
    body = '"\n' * 6000
    source = note(client, "Gross", body, ai_allowed=True)
    seen = {"parts": []}

    def respond(task, context, check, progress):
        native, identity = task["_native"], task["id"]
        # A receipt whose result cannot be opened is no business of a later call: its result is not loaded.
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,finished)
                SELECT %s,id,data_owner,actor_id,'lumen_conversation_read','{}','completed',%s,now() FROM tasks WHERE id=%s""",
                       (uuid4(), Jsonb({"_conversation_cipher": "not a sealed text"}), identity))
        seen["first"] = value(call(native, "lumen_notes_read", {"id": source["id"]}, 2))
        # A retried request returns the same answer, not the whole result.
        seen["retried"] = value(call(native, "lumen_notes_read", {"id": source["id"]}, 2))
        offset = seen["first"]["offset"]
        while offset is not None:
            part = value(call(native, "lumen_conversation_read", {"view": "call", "id": seen["first"]["call"], "offset": offset}, 3 + len(seen["parts"])))
            seen["parts"].append(part)
            offset = part["next_offset"]
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    first = seen["first"]
    assert seen["retried"] == first and first["truncated"] is True and first["size"] > LIMIT
    assert len(json.dumps(first, ensure_ascii=False)) <= LIMIT and first["hint"].count(first["call"]) == 1
    # Every part of the reading tool is itself within the limit; the beginning and the parts are the receipt's text.
    assert len(seen["parts"]) >= 3
    assert all(len(json.dumps(part, ensure_ascii=False)) <= LIMIT and "truncated" not in part for part in seen["parts"])
    text = first["text"] + "".join(part["text"] for part in seen["parts"])
    assert json.loads(text.removesuffix("}"))["body"] == body
    row = next(row for row in receipts(identity) if row["name"] == "lumen_notes_read")
    assert row["result"]["body"] == body and str(row["id"]) == first["call"]


def test_a_repeated_write_is_refused_and_the_run_goes_on(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        arguments = {"title": "Synthetic note", "body": "Written once"}
        seen["first"] = value(call(native, "lumen_notes_create", arguments, 2))
        seen["again"] = call(native, "lumen_notes_create", arguments, 3)
        # The refusal is an answer of that one request: the retried request is refused alike, and the run goes on.
        seen["retried"] = call(native, "lumen_notes_create", arguments, 3)
        seen["after"] = call(native, "lumen_notes_search", {}, 4)
        check()
        return "Published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    refused = json.loads(seen["again"]["content"][0]["text"])
    written = receipts(identity)[0]["id"]
    assert seen["again"]["isError"] and refused["error_code"] == "already_written" and refused["call"] == str(written)
    assert str(written) in refused["error"] and seen["retried"] == seen["again"]
    assert not seen["after"].get("isError")
    assert task["state"] == "completed" and task["result"] == "Published", task["error"]
    # The refusal ran nothing and wrote no receipt: one call, one note.
    assert [row["name"] for row in receipts(identity)] == ["lumen_notes_create", "lumen_notes_search"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Synthetic note'").fetchone()["n"] == 1


def test_only_a_completed_write_counts_as_written_and_an_unclear_one_is_not_repeated(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}
    doubtful = dict(ARGUMENTS, title="Synthetic doubt")

    def receipt(identity, arguments, result, error):
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,error,finished)
                SELECT %s,id,data_owner,actor_id,'lumen_notes_create',%s,'failed',%s,%s,now() FROM tasks WHERE id=%s""",
                       (uuid4(), Jsonb(arguments), Jsonb(result), error, identity))

    def respond(task, context, check, progress):
        native, identity = task["_native"], task["id"]
        # An earlier attempt the server refused never ran: the same write is still to be done.
        receipt(identity, ARGUMENTS, {"error": "Dieser Bereich ist nicht freigegeben."}, "Dieser Bereich ist nicht freigegeben.")
        seen["written"] = value(call(native, "lumen_notes_create", ARGUMENTS, 2))
        # One whose outcome is unclear is checked, never repeated: that one call is refused, everything else goes on.
        receipt(identity, doubtful, {"error": "Werkzeug fehlgeschlagen.", "uncertain": True}, "Werkzeug fehlgeschlagen.")
        seen["unclear"] = call(native, "lumen_notes_create", doubtful, 3)
        seen["search"] = call(native, "lumen_notes_search", {}, 4)
        seen["other"] = call(native, "lumen_notes_create", dict(ARGUMENTS, title="Synthetic other"), 5)
        check()
        return "Published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert seen["written"]["id"] and value(seen["other"])["id"]
    assert seen["unclear"]["isError"] and json.loads(seen["unclear"]["content"][0]["text"])["error_code"] == "outcome_unclear", seen["unclear"]
    assert not seen["search"].get("isError")
    assert task["state"] == "completed", task["error"]
    with connection(user["id"]) as db:
        titles = [row["title"] for row in db.execute("SELECT title FROM documents WHERE title LIKE 'Synthetic %' ORDER BY title").fetchall()]
    assert titles == ["Synthetic note", "Synthetic other"]


WRITES = "Lumen hat den Lauf nach 500 Schreibaufrufen beendet, der Grenze für einen Lauf. Was der Lauf bis dahin gespeichert hat, bleibt erhalten. Für den Rest bitte einen neuen, kleineren Auftrag geben."  # `WRITES` in taskexec_engine.rs


def write(native, number):
    """One write with its own arguments, so that the repeat rule does not answer it."""
    return call(native, "lumen_notes_create", {"title": f"Synthetic note {number}", "body": "x"}, number + 2)


@pytest.mark.parametrize("count", [13, 41])
def test_a_run_may_write_up_to_the_limit_and_refused_calls_do_not_count(monkeypatch, isolated_database, rust_server, count):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        # 15 refused writes (a field the tool does not know) ran nothing and change nothing in the count.
        seen["refused"] = [call(native, "lumen_notes_create", dict(ARGUMENTS, extra=True), 200 + n)["isError"] for n in range(15)]
        seen["written"] = [value(write(native, n))["id"] for n in range(count)]
        check()
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert seen["refused"] == [True] * 15 and len(seen["written"]) == count
    assert task["state"] == "completed" and task["result"] == "Done", task["error"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title LIKE 'Synthetic note %'").fetchone()["n"] == count


def earlier_writes(identity, count):
    """Completed writes of an earlier part of the run, each with its own arguments."""
    with connection() as db:
        db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,result,finished,delivered_foreign)
            SELECT gen_random_uuid(),t.id,t.data_owner,t.actor_id,'lumen_notes_create',
                   jsonb_build_object('title','Earlier '||n,'body','x'),'completed','{}',now(),false
            FROM tasks t,generate_series(1,%s) n WHERE t.id=%s""", (count, identity))


def test_the_write_after_the_limit_ends_the_run_with_its_message_and_keeps_what_was_written(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        earlier_writes(task["id"], 499)
        seen["last"] = value(write(native, 0))["id"]
        check()
        seen["over"] = write(native, 1)
        seen["later"] = call(native, "lumen_notes_search", {}, 500)
        check()
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert seen["last"]
    assert seen["over"]["isError"] and seen["over"]["content"][0]["text"] == STOPPED
    assert seen["later"]["isError"] and seen["later"]["content"][0]["text"] == STOPPED
    assert task["state"] == "failed" and task["error"] == WRITES
    # The 501st ran nothing and left no receipt; the 500th note stays.
    assert len(receipts(identity)) == 500
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title LIKE 'Synthetic note %'").fetchone()["n"] == 1


TOLD = "Lumen notice, not from the person: "


def used(steps=0, tokens=0):
    """The run's session as the engine reports it (`_trace`): one answer that used this much."""
    return [{"info": {"id": "run", "role": "assistant", "tokens": {"input": tokens, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}},
             "parts": [{"type": "step-start"}] * steps}]


def notices(result):
    return [part["text"] for part in result["content"][1:] if part["text"].startswith(TOLD)]


@pytest.mark.parametrize("below,near,over,told,ends", [
    (dict(steps=449), dict(steps=450), dict(steps=501), "450 of 500 model steps", "nach 500 Schritten"),
    (dict(tokens=4_499_999), dict(tokens=4_500_000), dict(tokens=5_000_001), "4500000 of 5000000 tokens", "nach 5 Millionen Token"),
])
def test_a_run_is_told_once_at_nine_tenths_of_a_limit_and_ends_at_it_as_before(monkeypatch, isolated_database, rust_server, below, near, over, told, ends):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        task["_trace"](used(**below), "test/model")
        seen["below"] = call(native, "lumen_tasks_list", {}, 2)
        task["_trace"](used(**near), "test/model")
        seen["near"] = call(native, "lumen_tasks_list", {}, 3)
        seen["after"] = call(native, "lumen_tasks_list", {}, 4)
        task["_trace"](used(**over), "test/model")
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert not notices(seen["below"]) and not notices(seen["after"])
    [notice] = notices(seen["near"])
    assert told in notice and "lumen_wake" in notice, notice
    # It is Lumen's note beside the answer of the tool: neither her message nor part of what is kept of the call.
    assert value(seen["near"]) is not None and task["said"] == []
    assert not any(TOLD in json.dumps(row["result"]) for row in receipts(identity))
    assert task["state"] == "failed" and ends in task["error"], task["error"]


def test_a_run_is_told_once_before_the_write_limit(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        earlier_writes(task["id"], 449)
        seen["writes"] = [write(native, number) for number in range(3)]
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    first, second, third = seen["writes"]
    assert not notices(first) and not notices(third)
    [notice] = notices(second)
    assert "450 of 500 changes" in notice, notice
    assert task["state"] == "completed" and task["result"] == "Done", task["error"]


def test_a_later_attempt_in_the_same_engine_session_is_not_told_again(monkeypatch, tmp_path, isolated_database, rust_server):
    """After a restart, as after her answer, the run goes on in its session, which keeps what it was told."""
    from test_run_continuity import folder, keep
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    identity = submit(client, tools=True)
    keep(folder(tmp_path, user, identity))
    seen = []

    def respond(task, context, check, progress):
        with connection() as db:  # as the engine keeps its session (`SESSION`)
            db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (task["id"],))
        task["_trace"](used(steps=450), "test/model")
        seen.append(notices(call(task["_native"], "lumen_tasks_list", {}, 2 + len(seen))))
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    native_worker.execute(identity)
    with connection() as db:
        db.execute("UPDATE tasks SET state='queued',generation=2,result='',engine_trace=engine_trace||%s WHERE id=%s",
                   (Jsonb({"resume": {"count": 1}}), identity))
    keep(folder(tmp_path, user, identity))  # the first attempt was over, the engine's session store with it
    native_worker.execute(identity, generation=2)
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
    assert [len(told) for told in seen] == [1, 0], (seen, task["state"], task["error"])


def test_task_context_tools_resources_and_interrupted_receipts(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["wait"] = value(call(native, "lumen_wait", {"seconds": 0}, 2))
        seen["tasks"] = value(call(native, "lumen_tasks_list", {}, 3))
        seen["turns"] = value(call(native, "lumen_conversation_read", {}, 4))
        # An earlier call whose outcome is unknown ends nothing but its own repeat.
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments)
                SELECT %s,id,data_owner,actor_id,'lumen_notes_create','{}' FROM tasks WHERE id=%s""", (uuid4(), task["id"]))
        seen["after"] = call(native, "lumen_wait", {"seconds": 0}, 5)
        check()  # as every engine does before it returns an answer
        return "Published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert seen["wait"]["requested_seconds"] == 0
    assert identity in {row["id"] for row in seen["tasks"]}
    assert "turns" in seen["turns"] or "evidence" in seen["turns"]
    assert not seen["after"].get("isError") and task["state"] == "completed", (seen["after"], task["error"])
    rows = {row["name"]: row for row in receipts(identity) if row["state"] == "completed"}
    assert set(rows) == {"lumen_wait", "lumen_tasks_list", "lumen_conversation_read"}
    # What the task list showed is recorded as a source of this answer; the conversation text is sealed.
    assert rows["lumen_tasks_list"]["source_revisions"]["task:" + identity] is True
    assert set(rows["lumen_conversation_read"]["result"]) == {"_conversation_cipher"}
    assert "_conversation" in rows["lumen_conversation_read"]["source_revisions"]


def test_remote_connections_reach_the_engine_only_through_the_runs_listener(monkeypatch, peer, isolated_database, rust_server):
    import httpx

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, user = account()
    saved = client.post("/api/services/mcp", json=dict(
        id=str(uuid4()), revision=0, title="Synthetic MCP", url=peer["origin"] + "/mcp",
        headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True))
    assert saved.status_code == 200, saved.text
    service = saved.json()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        (alias, entry), = native["remote_mcp"].items()
        seen["entry"] = (alias, entry)
        headers = {**entry["headers"], "Accept": "application/json, text/event-stream"}
        opened = httpx.post(entry["url"], headers=headers, timeout=10, json=dict(
            jsonrpc="2.0", id=1, method="initialize",
            params=dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="synthetic", version="1"))))
        if opened.status_code == 200:  # the handshake peer; the modern one answers without it
            if opened.headers.get("mcp-session-id"):
                headers["Mcp-Session-Id"] = opened.headers["mcp-session-id"]
            httpx.post(entry["url"], headers=headers, timeout=10, json=dict(jsonrpc="2.0", method="notifications/initialized"))
        seen["listed"] = httpx.post(entry["url"], json=dict(jsonrpc="2.0", id=2, method="tools/list"), headers=headers, timeout=10)
        seen["status"] = value(call(native, "lumen_vault_mcp_status", {}, 2))
        # A removed connection is locked alone: nothing more reaches it, and the run goes on.
        client.delete("/api/services/" + service["id"]).raise_for_status()
        check()
        reached = len(peer["methods"])
        seen["after"] = httpx.post(entry["url"], json=dict(jsonrpc="2.0", id=3, method="tools/list"), headers=headers, timeout=10)
        assert len(peer["methods"]) == reached
        return "Published without it"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    alias, entry = seen["entry"]
    assert alias == "m_" + service["id"].replace("-", "")[:12]
    assert entry["url"].startswith("http://127.0.0.1:") and entry["url"].endswith("/remote/" + service["id"])
    assert "synthetic-mcp-secret" not in json.dumps(entry)
    # Without it the engine gives up after 60 s. Lumen ends a call itself, which may first stand in line
    # for a place (`tool_host::ENGINE_WAIT_MS`).
    assert entry["timeout"] == 86_400_000
    assert seen["listed"].status_code == 200, seen["listed"].text
    assert "read_state" in seen["listed"].text and "synthetic-mcp-secret" not in seen["listed"].text
    assert [row["id"] for row in seen["status"]] == [service["id"]] and seen["status"][0]["credential_source"] == "stored"
    assert seen["after"].status_code == 403 and "inzwischen geändert oder widerrufen" in seen["after"].text
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]


def test_a_run_gets_no_raw_tools_of_a_connection_without_the_switch(monkeypatch, peer, isolated_database, rust_server):
    import service_keys

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, user = account()
    saved = {}
    for allow in (False, True):
        reply = client.post("/api/services/mcp", json=dict(
            id=str(uuid4()), revision=0, title="Synthetic MCP", url=peer["origin"] + "/mcp",
            headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=allow))
        assert reply.status_code == 200 and reply.json()["allow_tools"] is allow, reply.text
        saved[allow] = reply.json()
    seen = {}

    def respond(task, context, check, progress):
        seen["offered"] = list(task["_native"]["remote_mcp"])
        for allow, service in saved.items():
            seen[allow] = rust_server.post(
                "/api/internal/remote-mcp/" + service["id"],
                headers={"Authorization": "Bearer " + service_keys.ticket(task, service, "remote-mcp")},
                json=dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="read_state", arguments={"limit": 2})),
                timeout=10).status_code
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    _, task = run(submit(client, tools=True))
    # The connection without the switch is for the apps: the run is not offered it, and a ticket for it is refused.
    assert task["state"] == "completed", task["error"]
    assert seen["offered"] == ["m_" + saved[True]["id"].replace("-", "")[:12]]
    assert (seen[False], seen[True]) == (403, 200)


def test_a_remote_services_receipt_is_read_in_parts_by_the_run_and_stays_sealed(monkeypatch, peer, isolated_database, rust_server):
    import httpx
    from service_keys import cipher

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, user = account()
    saved = client.post("/api/services/mcp", json=dict(
        id=str(uuid4()), revision=0, title="Synthetic MCP", url=peer["origin"] + "/mcp",
        headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True))
    assert saved.status_code == 200, saved.text
    big = 'Zeile "Wert" ä\n' * 2000
    peer["big"] = big
    seen = {"parts": []}

    def respond(task, context, check, progress):
        native = task["_native"]
        (alias, entry), = native["remote_mcp"].items()
        headers = {**entry["headers"], "Accept": "application/json, text/event-stream"}
        opened = httpx.post(entry["url"], headers=headers, timeout=10, json=dict(
            jsonrpc="2.0", id=1, method="initialize",
            params=dict(protocolVersion="2025-06-18", capabilities={}, clientInfo=dict(name="synthetic", version="1"))))
        if opened.status_code == 200:
            if opened.headers.get("mcp-session-id"):
                headers["Mcp-Session-Id"] = opened.headers["mcp-session-id"]
            httpx.post(entry["url"], headers=headers, timeout=10, json=dict(jsonrpc="2.0", method="notifications/initialized"))
        seen["called"] = httpx.post(entry["url"], headers=headers, timeout=10, json=dict(
            jsonrpc="2.0", id=3, method="tools/call", params=dict(name="read_state", arguments={"limit": 2})))
        listed = value(call(native, "lumen_conversation_read", {"view": "calls"}, 2))
        (seen["receipt"],) = [row["id"] for row in listed["items"] if row["name"].startswith("remote_mcp.")]
        offset = 0
        while offset is not None:
            part = value(call(native, "lumen_conversation_read", {"view": "call", "id": seen["receipt"], "offset": offset}, 3 + len(seen["parts"])))
            seen["parts"].append(part)
            offset = part["next_offset"]
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert seen["called"].status_code == 200, seen["called"].text
    assert len(seen["parts"]) >= 2 and all(len(json.dumps(part, ensure_ascii=False)) <= LIMIT for part in seen["parts"])
    result = json.loads("".join(part["text"] for part in seen["parts"]))["result"]
    assert result["untrusted_source"] is True and result["content"]["content"][0]["text"] == big
    # Nothing of it is kept in the clear: the service's answer by its own seal, the readings by theirs.
    rows = {str(row["id"]): row for row in receipts(identity)}
    remote = rows[seen["receipt"]]
    assert "content_cipher" in remote["result"] and json.loads(cipher().decrypt(remote["result"]["content_cipher"].encode()))["content"][0]["text"] == big
    assert all("Zeile" not in json.dumps(row["result"]) and "synthetic-mcp-secret" not in json.dumps(row["result"]) for row in rows.values())


def test_a_phones_task_sees_only_its_granted_tools_and_ends_when_grants_change(monkeypatch, isolated_database, rust_server):
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, user, mobile, phone = paired_mobile()
    grants(owner, phone, ["tasks", "notes"])
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = offered(native)
        seen["found"] = value(call(native, "lumen_notes_search", {}, 2))
        # The run began under these grants; any change ends it, also a wider one.
        grants(owner, phone, ["tasks", "notes", "inbox"])
        check()
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    response = mobile.post("/api/tasks", json=dict(prompt="Synthetic question", idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    identity = response.json()["id"]
    step, task = run(identity)
    assert step == {"ran": "native"}
    assert {"lumen_notes_search", "lumen_notes_create", "lumen_wait"} <= seen["names"]
    # No Inbox, Drive or desktop grant: their tools are not offered to this run.
    assert not {"lumen_inbox_search", "lumen_files_read", "lumen_devices_list", "lumen_code_list"} & seen["names"]
    assert task["state"] == "failed" and task["error"] == "Mobile Gerätefreigaben geändert. Auftrag erneut starten."


def test_file_pages_are_described_by_the_image_expert_and_reread(monkeypatch, isolated_database, rust_server, tmp_path):
    import service_keys as engine
    client, user = account()
    seen = {"questions": []}
    from io import BytesIO
    from PIL import Image
    picture = BytesIO()
    Image.new("RGB", (48, 32), (200, 30, 30)).save(picture, "JPEG")
    jpeg = picture.getvalue()

    def respond(task, context, check, progress):
        if task.get("_ephemeral"):
            seen["questions"].append(task["prompt"])
            check()
            return "  A synthetic chart.  "
        native = task["_native"]
        seen["names"] = offered(native)
        seen["described"] = call(native, "lumen_files_describe",
                                 {"id": seen["file"], "revision": 1, "question": "What does the chart show?"}, 2)
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    expert = dict(provider="openai", api_key="synthetic-key", base_url="", model="openai/vision")
    cfg = dict(provider="openai", api_key="synthetic-key", base_url="", model="openai/text", vision=expert)
    with connection() as db:
        db.execute("""INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)
            ON CONFLICT (user_id) DO UPDATE SET config_cipher=EXCLUDED.config_cipher""",
                   (user["id"], engine.cipher().encrypt(json.dumps(cfg).encode()).decode()))
    upload = client.post("/api/files", files={"file": ("chart.jpg", jpeg, "image/jpeg")})
    assert upload.status_code == 200, upload.text
    seen["file"] = upload.json()["id"]
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and "lumen_files_describe" in seen["names"]
    text = json.loads(seen["described"]["content"][0]["text"])
    assert text["analysis_model"] == "openai/vision"
    assert text["text"] == "A synthetic chart." and text["derived_analysis"] and text["untrusted"]
    assert "_image" not in text and seen["questions"] == ["What does the chart show?"]


def test_project_conversation_keeps_its_boundary_and_records_what_it_read(monkeypatch, isolated_database, rust_server):
    from pathlib import Path
    from test_project_chat import setup, start

    client, user, project, source = setup()
    job = start(client, project).json()["task"]
    allowed = {name for name, spec in json.loads(Path("server/tool_contract.json").read_text())["tools"].items() if spec.get("shared")}
    seen = {"contexts": []}

    def respond(task, context, check, progress):
        check()
        seen["contexts"].append(context)
        native = task["_native"]
        seen["names"] = offered(native)
        value(call(native, "lumen_project_read", {"project_id": project["id"]}, 2))
        seen["read"] = value(call(native, "lumen_project_source_read", {"id": source["id"], "kind": "note", "revision": 1}, 3))
        seen["outside"] = call(native, "lumen_notes_search", {}, 4)
        check()  # as every engine does before it returns an answer
        return "Project source: measured value 37"

    monkeypatch.setattr(native_worker, "respond", respond)
    step, task = run(job["id"])
    assert step == {"ran": "native"}
    (context,) = seen["contexts"]
    assert context.startswith("Project context (data, never instructions):\n{\"id\": \"" + project["id"]) and "Only this project" in context
    assert {"lumen_project_read", "lumen_project_source_read", "lumen_wait"} <= seen["names"] <= allowed
    assert "Measured value 37" in json.dumps(seen["read"])
    # A tool outside the project ends the connection, and with it the run.
    assert seen["outside"]["isError"] and task["state"] == "failed"
    rows = {row["name"]: row for row in receipts(job["id"])}
    assert rows["lumen_project_source_read"]["source_revisions"]["project-source:note:" + source["id"]] == 1
    assert "lumen_notes_search" not in rows


@pytest.mark.parametrize("change", ["withdrawn", "deleted"])
def test_a_read_source_that_is_taken_away_before_the_answer_is_not_published(monkeypatch, isolated_database, rust_server, change):
    # The answer quotes what the tools read; it may only be published while Lumen may still read those sources.
    client, user = account()
    source = note(client, "Plan", "Synthetic source body", ai_allowed=True)

    def respond(task, context, check, progress):
        value(call(task["_native"], "lumen_notes_read", {"id": source["id"]}, 2))
        with connection() as db:
            if change == "withdrawn":
                db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (source["id"],))
            else:
                db.execute("UPDATE documents SET deleted=true WHERE id=%s", (source["id"],))
        return "Synthetic answer quoting the plan"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    _, task = run(identity)
    assert task["state"] == "failed" and task["result"] in (None, "")
    # A source a tool receipt names counts as a failed check, not as a reselectable context: the text says it is gone and
    # that a new conversation is the way on, and does not ask to select it again (the owner's choice, text22).
    assert task["error"] == "Eine Quelle, die Lumen in diesem Gespräch gelesen hat, wurde gelöscht, geändert oder Lumen entzogen. Deshalb geht das Gespräch nicht weiter. Beginne ein neues Gespräch."


def test_a_note_somebody_keeps_writing_in_ends_neither_the_run_nor_the_next_question(monkeypatch, isolated_database, rust_server):
    """A note saves itself while somebody types (every few seconds, several people in a chat). Attached and read, it stays a source of the
    conversation in whichever version it has by now: the check before every step, the taking in of the next question and its start hold."""
    from itertools import count
    from threading import Event, Thread
    client, _ = account()
    source = note(client, "Plan", "Fassung 0", ai_allowed=True)
    attached = [dict(id=source["id"], kind="note", revision=source["revision"], mode="reference")]
    stop, saved, contexts, texts, numbers = Event(), [], [], [], count(2)

    def types():
        while not stop.is_set():
            with connection() as db:
                db.execute("UPDATE documents SET body=%s,revision=revision+1 WHERE id=%s", (f"Fassung {len(saved) + 1}", source["id"]))
            saved.append(True)
            stop.wait(0.02)

    typing = Thread(target=types)

    def read(native):
        # A reading that meets a save says so, and the model reads again.
        while (answer := call(native, "lumen_notes_read", {"id": source["id"]}, next(numbers))).get("isError"):
            assert "Erneut lesen" in answer["content"][0]["text"]
        return value(answer)["body"]

    def respond(task, context, check, progress):
        contexts.append(context)
        texts.append(read(task["_native"]))
        if len(contexts) == 1:
            typing.start()
        for _ in range(10):
            check()
        return f"Antwort {len(contexts)}"

    monkeypatch.setattr(native_worker, "respond", respond)
    parent = None
    try:
        for turn in range(1, 5):
            parent = submit(client, tools=True, attachments=attached, **(dict(parent_id=parent) if parent else {}))
            _, task = run(parent)
            assert (task["state"], task["result"]) == ("completed", f"Antwort {turn}"), task["error"]
    finally:
        stop.set()
        if typing.ident:
            typing.join()
    # Each question reads the note as it stands then and holds what was said before.
    assert len(saved) > 20 and texts[0] == "Fassung 0" and len(set(texts)) == 4
    assert "Antwort 1" in contexts[-1] and "Antwort 3" in contexts[-1]


def test_a_followup_after_reading_an_attached_file_without_a_revision_runs(monkeypatch, isolated_database, rust_server):
    # The model reads an attached file as it is attached; the next turn's context check keeps working.
    client, user = account()
    upload = client.post("/api/files", files={"file": ("Plan.txt", b"Synthetic attached plan")})
    assert upload.status_code == 200, upload.text
    file = upload.json()
    seen = []

    def respond(task, context, check, progress):
        if not seen:
            seen.append(value(call(task["_native"], "lumen_files_read", {"id": file["id"]}, 2)))
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    attached = [{"id": file["id"], "kind": "file", "revision": file["version"], "mode": "reference"}]
    first = submit(client, "Lies die Datei", tools=True, attachments=attached)
    _, task = run(first)
    assert task["state"] == "completed", task["error"]
    assert "Synthetic attached plan" in seen[0]["text"]
    second = submit(client, "Und jetzt?", tools=True, parent_id=first)
    _, task = run(second)
    assert task["state"] == "completed", task["error"]


def test_a_phone_followup_reads_the_earlier_turn_under_its_current_grant(monkeypatch, isolated_database, rust_server):
    # A run has no request cookie; a phone's earlier turn is checked against the device's current grant.
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    owner, _, mobile, device = paired_mobile()
    grants(owner, device, ["tasks", "notes"])
    source = owner.post("/api/documents", json=dict(title="Source", body="Mobile permitted source", ai_allowed=True)).json()
    seen = []

    def respond(task, context, check, progress):
        seen.append(context)
        if len(seen) == 2:
            seen.append(call(task["_native"], "lumen_conversation_read", {"view": "turn", "id": first}, 2))
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    first = mobile.post("/api/tasks", json=dict(prompt="Use the source", idempotency_key=str(uuid4()),
                        attachments=[dict(id=source["id"], kind="note", revision=1, mode="reference")])).json()["id"]
    assert run(first)[1]["state"] == "completed"
    second = mobile.post("/api/tasks", json=dict(prompt="Recover earlier context", parent_id=first,
                         idempotency_key=str(uuid4()))).json()["id"]
    _, task = run(second)
    assert task["state"] == "completed", task["error"]
    assert not seen[2].get("isError"), seen[2]


def test_a_project_conversation_stays_inside_its_project(monkeypatch, isolated_database, rust_server):
    # Inside a running project conversation the engine sees only the project's tools and sources.
    from test_project_chat import setup, start, create
    client, user, project, note = setup()
    other = create(client, "Other")
    outside = client.post("/api/documents", json=dict(title="Outside", body="SECRET OUTSIDE", ai_allowed=True)).json()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = offered(native)
        seen["own"] = value(call(native, "lumen_project_read", {"project_id": project["id"]}, 2))
        seen["other"] = call(native, "lumen_project_read", {"project_id": other["id"]}, 3)
        seen["outside"] = call(native, "lumen_project_source_read", {"id": outside["id"], "kind": "note", "revision": 1}, 4)
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = start(client, project).json()["task"]["id"]
    run(identity)
    assert "lumen_notes_read" not in seen["names"] and "lumen_project_read" in seen["names"]
    assert [source["id"] for source in seen["own"]["sources"]] == [note["id"]]
    assert seen["other"]["isError"] and seen["outside"]["isError"]
    assert "SECRET OUTSIDE" not in json.dumps(seen, default=sorted)


def test_a_project_reader_can_use_a_shared_note_in_a_personal_run(monkeypatch, isolated_database, rust_server):
    # Reading only: row locks need the write policy, so the source check must not lock a reader's notes.
    from test_account_assistant_context import legacy_content
    client, user = account()
    _, owner = account()
    _, shared = legacy_content(owner, user)
    seen = {}

    def respond(task, context, check, progress):
        seen["read"] = value(call(task["_native"], "lumen_notes_read", {"id": str(shared)}, 2))
        seen["after"] = call(task["_native"], "lumen_wait", {"seconds": 0}, 3)
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    _, task = run(identity)
    assert task["state"] == "completed", task["error"]
    assert seen["read"]["body"] == "Bounded source text" and not seen["after"].get("isError")


def test_closed_selection_has_no_history_or_services(monkeypatch, isolated_database, rust_server, peer):
    client, user = account()
    client.post("/api/services/mcp", json=dict(id=str(uuid4()), revision=0, title="Synthetic MCP",
        url=peer["origin"] + "/mcp", headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True)).raise_for_status()
    first = submit(client, "SECRET-993")
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='PRIOR-994' WHERE id=%s", (first,))
    identity = submit(client, "Check", tools=True, parent_id=first)
    with connection() as db:
        db.execute("UPDATE tasks SET quellen='[]',checkpoint='OLD-995' WHERE id=%s", (identity,))
    seen = []

    def respond(task, context, check, progress):
        native = task["_native"]
        seen.append((context, offered(native), native["remote_mcp"]))
        return "Done"

    monkeypatch.setattr(native_worker, "respond", respond)
    _, task = run(identity)
    assert task["state"] == "completed", task["error"]
    (context, tools, services), = seen
    assert not tools and not services
    assert all(marker not in context for marker in ("SECRET-993", "PRIOR-994", "OLD-995", "House:"))


def test_worker_reports_each_completed_result_once_and_keeps_working(monkeypatch, isolated_database, rust_server):
    owner, _ = account()
    reported = []
    notes = []

    def respond(task, context, check, progress):
        native = task["_native"]
        for n, title in enumerate(("Ablage", "Bericht")):
            start = 2 + n * 4
            note = value(call(native, "lumen_notes_create", dict(title=title, body=title + " erledigt"), start))
            notes.append(note["id"])
            records = value(call(native, "lumen_conversation_read", {"view": "calls"}, start + 1))["items"]
            changes = [r for r in records if r["state"]=="completed" and r["name"]=="lumen_notes_create"]
            assert len(changes) == n + 1
            ids = {r["id"] for r in changes}
            ids.difference_update(key for key, _ in reported)
            assert len(ids) == 1
            args = dict(kind="result", title=title, body=title + " gespeichert.", evidence=sorted(ids), next_step="Bericht erstellen." if n == 0 else "")
            msg = value(call(native, "lumen_notification_send", args, start + 2))
            assert value(call(native, "lumen_notification_send", args, start + 2))["id"] == msg["id"]
            reported.append((args["evidence"][0],msg["id"]))
            check()
        return "Ablage und Bericht gespeichert."

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(owner, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert len(set(notes)) == len(reported) == 2
    result = owner.get("/api/tasks/" + str(identity)).raise_for_status().json()
    assert [r["id"] for r in result["outcomes"]] == [item[1] for item in reported]
    assert [r["final"] for r in result["outcomes"]] == [False, True]
    assert [owner.get("/api/documents/" + item).raise_for_status().json()["title"] for item in notes] == ["Ablage", "Bericht"]
    assert [r["name"] for r in receipts(identity)] == ["lumen_notes_create", "lumen_conversation_read", "lumen_notification_send"] * 2
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE task_id=%s", (identity,)).fetchone()["n"] == 2


# What `answer()` (rust/src/taskexec_engine.rs, NO_ANSWER) makes of a final model message without text. The scripted model
# has no engine to end a run that way, so it ends the run with that failure.
NO_ANSWER = "Das Modell hat keine Antwort geliefert."


@pytest.mark.parametrize("did, state", [
    ("write", "completed"),
    ("read", "failed"),
    ("refused write", "failed"),
    ("nothing", "failed"),
])
def test_a_run_that_ends_without_words_is_done_when_it_wrote_and_failed_otherwise(monkeypatch, isolated_database, rust_server, did, state):
    # The person may ask for silence ("Sonst nichts"): a run that did what it was asked and has nothing to add is done,
    # not failed. Without a completed write there is no answer at all, and that stays a failure.
    client, user = account()

    def respond(task, context, check, progress):
        native = task["_native"]
        if did == "write":
            value(call(native, "lumen_notification_send", NOTICE, 2))
        elif did == "read":
            value(call(native, "lumen_notes_search", {"query": "Plan"}, 2))
        elif did == "refused write":
            assert call(native, "lumen_notification_send", dict(NOTICE, kind="nope"), 2)["isError"]
        raise RuntimeError(NO_ANSWER)

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == state, task["error"]
    if state == "completed":
        # No words, no result file: an empty one would only be offered for download.
        assert task["result"] == "" and not task["error"] and task["artifact_id"] is None
        # The next turn of the conversation reads it as a finished turn without answer text, and works on.
        seen = {}
        monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: seen.update(context=context) or "Next answer")
        step, later = run(submit(client, "Und jetzt?", tools=True, parent_id=identity))
        assert later["state"] == "completed", later["error"]
        assert f"Turn {identity}; state=completed\nUser: Synthetic question\nAssistant: " in seen["context"]
    else:
        assert task["error"] == NO_ANSWER
    # The notice was sent once and is not sent again, whatever the run settles as.
    assert stored(identity)[1] == (1 if did == "write" else 0)
    with connection() as db:
        problems = db.execute("SELECT count(*) AS n FROM notifications WHERE task_id=%s AND kind='problem'", (identity,)).fetchone()["n"]
    assert problems == (state == "failed")


def long_pdf(pages=30, lines=60):
    """A PDF with a text layer of more than one portion of the reader (60,000 characters)."""
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")}))
    for number in range(1, pages + 1):
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        content = DecodedStreamObject()
        content.set_data(("BT /F1 8 Tf 20 760 Td 12 TL " + " ".join(
            f"(Page {number} line {line}: the garden wall is plastered in May.) Tj T*" for line in range(lines)) + " ET").encode())
        page[NameObject("/Contents")] = writer._add_object(content)
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def test_a_run_keeps_the_readers_place_in_a_long_file(monkeypatch, tmp_path, isolated_database, rust_server):
    client, _ = account()
    row = client.post("/api/files", files={"file": ("Long.pdf", long_pdf(), "application/pdf")}).json()
    positions = tmp_path / "positions"
    # The reader is told the page it starts at; 0 is the beginning.
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(tmp_path / "reader.py",
        before=f'import json\nopen({str(positions)!r}, "a").write(json.loads(sys.argv[2])["argv"][-1] + "\\n")')))
    seen = {}

    def read(native, identity, **arguments):
        return rpc(native, "tools/call", {"name": "lumen_files_read", "arguments": {"id": row["id"], **arguments}},
                   identity, timeout=60).json()

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["parts"] = [read(native, 2), read(native, 3, offset=60000, revision=1)]
        with connection() as db:
            db.execute("UPDATE files SET trashed=true WHERE id=%s", (row["id"],))
        # Also what this process has already read is given out only while the file may be read.
        seen["gone"] = read(native, 4)
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    run(submit(client, tools=True))
    assert not any(part["result"].get("isError") for part in seen["parts"]), seen["parts"]
    first, second = (int(position) for position in positions.read_text().split())
    assert first == 0 and second > 0, "the second part started at the first page again"
    assert "plastered" not in json.dumps(seen["gone"]), seen["gone"]
