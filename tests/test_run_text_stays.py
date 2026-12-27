"""Nothing Lumen writes disappears: the result of a run is everything the model wrote to the person in it, in order.
With the real engine (`LUMEN_OPENCODE_BIN`, or the image's `/usr/local/bin/opencode`) against
tests/provider_wait_stand_in.py, which lets the model write before its tool calls."""
import json
import subprocess
import time
from pathlib import Path

import pytest

import native_worker
from database import connection
from provider_wait_stand_in import NOTES, PART, TEXT, _results
from test_auth import account
from accounts import no_quiet
from test_provider_wait import (DOWN, EMPTY, ENGINE, QUOTA, UNNAMED, chat as chat, due, notes, row,  # noqa: F401
                                stand_in as stand_in, waiting, work)
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import submit

pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")

ORDER = "Lege die zwei Notizen an"
FIRST = "Zuerst lege ich die erste Notiz an."
STORY = "Es war einmal ein Leuchtturm.\n\nEr stand weit draußen, und jede Nacht zählte er die Schiffe."


def said(*texts):
    return "\n\n".join(texts)


def writes(stand_in):
    stand_in.lead = {0: FIRST, 1: STORY}
    stand_in.thinking = "Geheimer Gedankengang"


def look_at(stand_in, identity, at, then=None):
    """When the request with `at` tool results arrives: what the person reads by then. `then` acts after that."""
    seen = []

    def look(value):
        if len(_results(value)) != at or seen:
            return
        time.sleep(1.5)  # the worker reads the session's messages several times a second
        seen.append(row(identity["id"])["result"])
        if then:
            then()
            time.sleep(2)

    stand_in.on_request = look
    return seen


def begin(client, stand_in, identity=None):
    identity = identity if identity is not None else {}
    identity["id"] = submit(client, ORDER, tools=True)
    return identity["id"]


def test_the_story_between_two_tool_calls_stays(chat):
    client, _, stand_in = chat
    writes(stand_in)
    identity, seen = {}, {}

    def look(value):
        at = len(_results(value))
        if at and at not in seen:
            time.sleep(1.5)  # the worker reads the session's messages several times a second
            seen[at] = row(identity["id"])["result"]

    stand_in.on_request = look
    begin(client, stand_in, identity)
    work()
    task = row(identity["id"])
    assert task["state"] == "completed", (task["state"], task["error"], stand_in.seen)
    assert notes() == sorted(NOTES)
    assert seen == {1: FIRST, 2: said(FIRST, STORY)}, seen
    assert task["result"] == said(FIRST, STORY, TEXT), task["result"]
    # A flow hands on the last message alone; nobody else gets the copy.
    assert task["engine_trace"]["answer"] == TEXT, task["engine_trace"]
    assert "answer" not in client.get(f"/api/tasks/{identity['id']}").json()["engine_trace"]


def test_no_last_words_after_earlier_text_is_an_answer(chat):
    client, _, stand_in = chat
    writes(stand_in)
    stand_in.final = ""
    identity = begin(client, stand_in)
    work()
    task = row(identity)
    assert (task["state"], task["result"]) == ("completed", said(FIRST, STORY)), (task["error"], stand_in.seen)


def test_no_words_at_all_after_writing_is_done(chat):
    # "Sonst nichts": OpenCode 2.6 asks twice more for words; a model that still says none has done its work.
    client, _, stand_in = chat
    stand_in.final = ""
    identity = begin(client, stand_in)
    work()
    task = row(identity)
    assert (task["state"], task["result"]) == ("completed", ""), (task["error"], stand_in.seen)
    assert notes() == sorted(NOTES)


def test_after_a_wait_for_the_provider_each_text_stands_once(chat):
    client, _, stand_in = chat
    writes(stand_in)
    stand_in.refuse = UNNAMED
    identity = begin(client, stand_in)
    work()
    waiting(identity, stand_in)
    assert row(identity)["result"] == said(FIRST, STORY)
    stand_in.refuse = None
    due(identity)
    work()
    task = row(identity)
    assert (task["state"], task["result"]) == ("completed", said(FIRST, STORY, TEXT)), (task["error"], stand_in.seen)


def asks_her(client, stand_in):
    """A run that writes, proposes a chat message and waits for her permission: the run, and what she reads then."""
    stand_in.lead = {0: FIRST}
    other = account()[1]
    room = client.post("/api/chats", json=dict(name="Gartenhaus", icon="house", people=[str(other["id"])]))
    assert room.status_code == 200, room.text
    stand_in.chat = room.json()["id"]
    identity = submit(client, "Schreib in den Chat: Hallo zusammen", tools=True)
    work()
    task = row(identity)
    # The run stops after the proposal's step; an answer that was already there by then is part of what she read.
    assert task["state"] == "waiting_approval" and task["result"] in (FIRST, said(FIRST, TEXT)), (task, stand_in.seen)
    return identity, task["result"]


def test_stopping_a_run_that_waits_for_her_keeps_what_was_written(chat):
    client, _, stand_in = chat
    identity, read = asks_her(client, stand_in)
    assert client.post(f"/api/tasks/{identity}/cancel", json={}).status_code == 200
    task = row(identity)
    assert (task["state"], task["result"]) == ("cancelled", read), (task["error"], stand_in.seen)


def test_while_and_after_a_wait_for_permission_the_text_stays(chat):
    client, _, stand_in = chat
    identity, read = asks_her(client, stand_in)
    shown = client.get(f"/api/tasks/{identity}").json()
    assert shown["result"] == read and "shown_at_wait" not in shown["engine_trace"], shown["engine_trace"]
    step, = client.get(f"/api/tasks/{identity}/tool-approvals").json()
    reply = client.post(f"/api/tasks/{identity}/approvals/tool/{step['id']}", json=dict(allow=True))
    assert reply.status_code == 200, reply.text
    stand_in.final = "Gesendet."
    work()
    task = row(identity)
    assert (task["state"], task["result"]) == ("completed", said(read, "Gesendet.")), (task["error"], stand_in.seen)


def test_after_a_restart_of_the_worker_each_text_stands_once(chat):
    client, _, stand_in = chat
    writes(stand_in)
    identity, stuck = {}, []

    def hang(value):
        if len(_results(value)) == 2 and not stuck:
            stuck.append(row(identity["id"])["result"])
            time.sleep(8)  # the worker is killed meanwhile

    stand_in.on_request = hang
    begin(client, stand_in, identity)
    assert native_worker.step("outbox")["dispatched"] == 1
    worker = native_worker.spawn(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 40
        while not stuck and time.monotonic() < until:
            time.sleep(0.1)
        assert stuck, "The run did not reach its second note"
        time.sleep(1.5)
        worker.kill()
        worker.wait(timeout=5)
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (identity["id"],))
        worker = native_worker.spawn(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        until = time.monotonic() + 60
        while row(identity["id"])["state"] in ("queued", "running") and time.monotonic() < until:
            time.sleep(0.2)
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)
    task = row(identity["id"])
    assert task["engine_trace"]["resume"]["count"] == 1
    assert (task["state"], task["result"]) == ("completed", said(FIRST, STORY, TEXT)), (task["error"], stand_in.seen)


def test_what_she_writes_meanwhile_keeps_the_order(chat):
    client, _, stand_in = chat
    writes(stand_in)
    identity = {}

    def interject():
        reply = client.post(f"/api/tasks/{identity['id']}/say", json=dict(text="Nimm noch den Hafen dazu", key="hafen"))
        assert reply.status_code == 200, reply.text

    seen = look_at(stand_in, identity, 1, interject)
    begin(client, stand_in, identity)
    work()
    task = row(identity["id"])
    assert seen and task["said"][0]["read"], task["said"]
    assert (task["state"], task["result"]) == ("completed", said(FIRST, STORY, TEXT)), (task["error"], stand_in.seen)


def test_stopping_the_answer_keeps_what_was_written(chat):
    client, _, stand_in = chat
    writes(stand_in)
    identity = {}

    def stop():
        assert client.post(f"/api/tasks/{identity['id']}/cancel", json={}).status_code == 200

    seen = look_at(stand_in, identity, 2, stop)
    begin(client, stand_in, identity)
    work()
    task = row(identity["id"])
    assert seen and task["state"] == "cancelled", (task["state"], task["error"])
    assert task["result"] == said(FIRST, STORY), task["result"]
    shown = client.get(f"/api/tasks/{identity['id']}").json()
    assert shown["result"] == said(FIRST, STORY), shown


def test_a_failure_keeps_what_was_written(chat):
    client, _, stand_in = chat
    writes(stand_in)
    stand_in.refuse = EMPTY
    identity = begin(client, stand_in)
    work()
    task = row(identity)
    assert (task["state"], task["error"]) == ("failed", QUOTA), (task["error"], stand_in.seen)
    assert task["result"] == said(FIRST, STORY), task["result"]


def test_a_last_answer_that_broke_off_is_given_once(chat):
    client, _, stand_in = chat
    writes(stand_in)
    stand_in.cut_answer = [1]
    identity = begin(client, stand_in)
    work()
    task = row(identity)
    assert (task["state"], task["result"]) == ("completed", said(FIRST, STORY, TEXT)), (task["error"], stand_in.seen)


def test_a_routine_run_keeps_its_text_like_any_run(chat):
    client, _, stand_in = chat
    no_quiet(client)
    submit(client, "Melde dich stündlich", tools=True)
    work()
    stand_in.lead, stand_in.refuse, stand_in.after = {0: FIRST}, DOWN, 1
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE prompt LIKE %s", ("%Pakete%",))
    assert native_worker.routine_tick() == 1
    work()
    with connection() as db:
        woken = str(db.execute("SELECT id FROM tasks WHERE routine_id IS NOT NULL").fetchone()["id"])
    waiting(woken, stand_in)
    assert row(woken)["result"] == FIRST, stand_in.seen


def test_a_subtask_reports_all_it_wrote_and_its_words_stay_out_of_the_result(chat):
    client, _, stand_in = chat
    stand_in.lead = {0: FIRST}
    parent = submit(client, "Gib das weiter", tools=True)
    work()
    work()
    with connection() as db:
        part = str(db.execute("SELECT id FROM tasks WHERE delegated_by=%s", (parent,)).fetchone()["id"])
    assert (row(part)["state"], row(part)["result"]) == ("completed", said(FIRST, PART)), row(part)["error"]
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 1}
    work()
    task = row(parent)
    assert task["state"] == "completed", (task["error"], stand_in.seen)
    assert task["result"].startswith(FIRST) and PART not in task["result"], task["result"]
    # The report quotes the answer as a JSON string.
    report = json.dumps(said(FIRST, PART), ensure_ascii=False)
    assert any(report in str(m["content"]) for m in stand_in.runs()[-1]["messages"])


def test_a_run_without_tools_writes_one_message_so_data_stays_data(chat):
    client, _, stand_in = chat
    identity = submit(client, "Fasse zusammen", tools=False)
    work()
    task = row(identity)
    # The stand-in answers a request that offers no tool with this word alone.
    assert (task["state"], task["result"]) == ("completed", "Titel"), task["error"]
    assert stand_in.requests and not any(value.get("tools") for value in stand_in.requests)
