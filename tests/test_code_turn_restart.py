"""A Code turn and a restart of what runs it: the real worker, the real engine in the real project runtime, the
stand-in provider of tests/test_provider_wait.py. A worker or a runtime that goes away is killed for real; only the
clock is moved (lease and heartbeat in the database)."""
import json
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

import native_worker
import service_keys
from database import connection
from test_provider_wait import (ASKED, ENGINE, FILE, ROOT, TEXT, WRITTEN, anthropic_command,  # noqa: F401
                                anthropic_results, calls, chat, coding, lumen_call, project_runtime, row,
                                server_words, stand_in, work)
from test_rust_api import rust_server as rust_server  # noqa: F401

pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")
RESTARTED = "the server restarted while this run was working"


@contextmanager
def worker(whole=False):
    """One worker process that takes the handed-out job, as the test can kill it; `whole`, the server's worker with
    its clock, which answers a stop by itself."""
    native_worker.step("outbox")
    with native_worker.scripted() as engine:
        process = subprocess.Popen([str(native_worker.binary()), "worker", *([] if whole else ["--once", "drain:default"])],
                                   cwd=ROOT, env=native_worker.environment(engine), stdout=subprocess.DEVNULL)
        try:
            yield process
        finally:
            process.kill()
            process.wait(timeout=60)


def engines(runtime):
    """The engine processes of the project runtime."""
    children = [int(pid) for task in Path(f"/proc/{runtime.pid}/task").iterdir()
                for pid in (task / "children").read_text().split()]
    return [pid for pid in children if b"serve" in Path(f"/proc/{pid}/cmdline").read_bytes()]


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1][0] != "Z"
    except FileNotFoundError:
        return False


def clock_passes(identity):
    """The lease of a turn nobody renews runs out, the heartbeat of a dead worker stops, and the clock looks."""
    with connection() as db:
        db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (identity,))
        db.execute("UPDATE procrastinate_workers SET last_heartbeat=now()-interval '1 minute'")
    native_worker.step("recover")


def taken_back(identity):
    """The clock finds the turn of a worker or runtime that is gone, takes a dead worker's job away and queues it."""
    clock_passes(identity)
    native_worker.step("stalled")
    native_worker.drain("default")
    native_worker.step("recover")


def reaches_the_model(stand_in, when=lambda value: True):
    """The first request of the model that fits `when` waits until it is let go."""
    reached, release = threading.Event(), threading.Event()

    def hold(value):
        if not reached.is_set() and when(value):
            reached.set()
            release.wait(90)

    stand_in.on_request = hold
    return reached, release


def has_result(value):
    return any(message["role"] == "tool" for message in value["messages"])


def test_a_code_turn_goes_on_when_its_worker_dies_and_the_old_engine_ends_first(coding, project_runtime):
    stand_in = coding.stand_in
    reached, release = reaches_the_model(stand_in, has_result)
    identity, after = coding.turn(), coding.turn("Und du?")
    with worker() as old:
        assert reached.wait(60), row(identity)["error"]
        old.kill()
    orphans = engines(project_runtime.process)
    assert len(orphans) == 1 and alive(orphans[0]), orphans
    clock_passes(identity)
    # Its job still stands under the dead worker: the clock takes that away first, and the job handed out again does
    # nothing to a turn that still runs.
    assert row(identity)["state"] == "running", row(identity)["error"]
    native_worker.step("stalled")
    native_worker.drain("default")
    native_worker.step("recover")
    task = row(identity)
    assert (task["state"], task["generation"], task["engine_trace"]["resume"]["count"]) == ("queued", 1, 1), task["error"]
    assert row(after)["state"] == "queued"
    seen = []
    stand_in.on_request = lambda value: seen.append((server_words(value), alive(orphans[0])))
    release.set()
    work()
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], stand_in.seen, task["engine_trace"])
    note, old_alive = seen[0]
    # Never two engines in one working copy, and the step is named from what the old engine still held.
    assert not old_alive and RESTARTED in note and "- write {" in note, (old_alive, note)
    assert coding.file() == WRITTEN
    work()
    assert row(after)["state"] == "completed", row(after)["error"]
    assert coding.said() == [("user", ASKED), ("assistant", TEXT), ("user", "Und du?"), ("assistant", TEXT)]


def test_a_command_that_ran_when_the_worker_died_is_not_started_again(coding, project_runtime):
    stand_in = coding.stand_in
    command = {"command": "echo eins >> zaehler.txt && sleep 40"}
    stand_in.script = lambda value: (None if has_result(value) or RESTARTED in server_words(value)
                                     else lumen_call(value, "lumen_computer_run", command))
    identity = coding.turn()
    counter = coding.folder / "zaehler.txt"
    with worker() as old:
        until = time.monotonic() + 60
        while not counter.exists():
            assert time.monotonic() < until, (row(identity)["error"], stand_in.seen)
            time.sleep(0.05)
        old.kill()
    with connection() as db:
        states = db.execute("SELECT state FROM assistant_tool_calls WHERE task_id=%s", (identity,)).fetchall()
    assert [r["state"] for r in states] == ["started"], states
    taken_back(identity)
    work()
    task = row(identity)
    assert task["state"] == "completed", (task["error"], stand_in.seen, task["engine_trace"])
    note = server_words(stand_in.runs()[-1])
    with connection() as db:
        (command_,) = db.execute("SELECT id,state,result FROM assistant_tool_calls WHERE task_id=%s", (identity,)).fetchall()
    # The computer was asked: the command of the lost worker still runs, under the name of its call.
    assert (command_["state"], command_["result"]["running"], command_["result"]["id"]) == ("completed", True, command_["id"].hex), command_
    assert RESTARTED in note and "- lumen_computer_run, receipt " in note and "was still running when Lumen looked" in note and command_["id"].hex in note, note
    assert "lumen_computer_status shows" in note and "call no tool" not in note and counter.read_text() == "eins\n"


@pytest.mark.parametrize("both", [False, True], ids=["runtime", "with-the-worker"])
@pytest.mark.parametrize("ends", [signal.SIGTERM, signal.SIGKILL], ids=["stopped", "killed"])
def test_a_code_turn_goes_on_when_the_runtime_ends_under_it(coding, project_runtime, ends, both):
    # An update stops both at once; a runtime may also end alone, under a worker that lives on.
    stand_in = coding.stand_in
    reached, release = reaches_the_model(stand_in, has_result)
    identity = coding.turn()
    with worker(whole=both) as running:
        assert reached.wait(60), row(identity)["error"]
        time.sleep(7)  # the worker reads what the engine did every five seconds
        orphans = engines(project_runtime.process)
        if both:
            running.send_signal(ends)
        project_runtime.process.send_signal(ends)
        if ends == signal.SIGKILL:  # its container is gone: what ran in it too
            for pid in orphans:
                os.kill(pid, signal.SIGKILL)
        project_runtime.process.wait(timeout=30)
        release.set()
        # A worker that is still there, its turn's answer broken off, writes nothing and ends in order.
        assert running.wait(timeout=90) == (-signal.SIGKILL if both and ends == signal.SIGKILL else 0)
    task = row(identity)
    assert task["state"] == "running" and task["lease_until"] and not task["error"], (task["state"], task["error"])
    taken_back(identity)
    assert row(identity)["engine_trace"]["resume"]["count"] == 1, row(identity)["error"]
    stand_in.on_request = None
    # The runtime is not back yet: the next attempt ends nothing either.
    work()
    task = row(identity)
    assert task["state"] == "running" and not task["error"], (task["state"], task["error"])
    with project_runtime.again():
        clock_passes(identity)
        assert row(identity)["engine_trace"]["resume"]["count"] == 2, row(identity)["error"]
        work()
        task = row(identity)
        assert task["state"] == "completed", (task["error"], stand_in.seen, task["engine_trace"])
        note = server_words(stand_in.runs()[-1])
        assert RESTARTED in note and coding.file() == WRITTEN
        # The steps of a lost engine are known where its worker lived long enough to say them.
        assert ("- write {" in note) is not (both and ends == signal.SIGKILL), note
        fresh = coding.turn("Und du?")
    # A turn that never reached a runtime fails at once, as before.
    work()
    assert row(fresh)["state"] == "failed", (row(fresh)["state"], row(fresh)["error"])


def test_after_an_update_a_command_already_run_is_answered_once_and_then_made_again(coding, project_runtime):
    # An update stops worker and runtime: no engine is left that showed the result, so the command counts as unseen.
    stand_in = coding.stand_in
    command = {"command": "echo eins >> zaehler.txt"}
    stand_in.script = lambda value: (None if sum(m["role"] == "tool" for m in value["messages"]) >= 2
                                     else lumen_call(value, "lumen_computer_run", command))
    reached, release = reaches_the_model(stand_in, has_result)
    identity = coding.turn()
    with worker(whole=True) as running:
        assert reached.wait(60), row(identity)["error"]
        running.send_signal(signal.SIGTERM)
        project_runtime.process.send_signal(signal.SIGTERM)
        project_runtime.process.wait(timeout=30)
        release.set()
        running.wait(timeout=90)
    taken_back(identity)
    stand_in.on_request = None
    with project_runtime.again():
        work()
        task = row(identity)
        assert task["state"] == "completed", (task["error"], stand_in.seen, task["engine_trace"])
        told = [str(m["content"]) for m in stand_in.runs()[-1]["messages"] if m["role"] == "tool"]
        # First the short answer, then the same call really runs.
        assert len(told) == 2 and "already_carried_out" in told[0] and "already_carried_out" not in told[1], told
        assert (coding.folder / "zaehler.txt").read_text() == "eins\neins\n"


def test_a_command_of_an_answer_that_broke_off_is_not_made_again_after_the_worker_died(coding):
    # The answer is still arriving when the worker dies with its model relay: the engine, which lives on, holds a broken
    # answer and the command it ran, and no model saw what that brought.
    stand_in = coding.stand_in
    service_keys.store_provider(coding.user["id"], dict(provider="anthropic", api_key="synthetic-only-key",
                                                        base_url="", model="anthropic/claude-sonnet-5"))
    stand_in.script = lambda value: None if anthropic_results(value) else anthropic_command(value)
    stand_in.cut, stand_in.linger = [4], 30
    identity = coding.turn()
    with worker() as old:
        until = time.monotonic() + 60
        while calls(identity) != [("lumen_computer_run", "completed")]:
            assert time.monotonic() < until, (row(identity)["error"], calls(identity))
            time.sleep(0.05)
        time.sleep(2)  # the result reaches the engine
        old.kill()
    taken_back(identity)
    work()
    task = row(identity)
    assert task["state"] == "completed", (task["error"], stand_in.seen, task["engine_trace"])
    last = [value for _, value in stand_in.typed if value.get("tools")][-1]
    ran, answered = (coding.folder / "zaehler.txt").read_text(), json.dumps(anthropic_results(last))
    assert "zaehler.txt" in json.dumps(last["system"]), last["system"]
    assert ran == "eins\n" and "already_carried_out" in answered, (ran, answered)


def test_a_worker_that_wakes_again_leaves_the_attempt_that_took_its_turn_alone(coding, project_runtime):
    # The same turn in the same generation on two workers: the one that stood still while the clock took the turn back
    # writes nothing and ends no engine of the other's.
    stand_in = coding.stand_in
    reached, release = [threading.Event(), threading.Event()], [threading.Event(), threading.Event()]

    def hold(value):
        at = 1 if RESTARTED in server_words(value) else 0 if has_result(value) else None
        if at is not None and not reached[at].is_set():
            reached[at].set()
            release[at].wait(90)

    stand_in.on_request = hold
    identity = coding.turn()
    with worker() as old:
        assert reached[0].wait(60), row(identity)["error"]
        old.send_signal(signal.SIGSTOP)
        taken_back(identity)
        assert row(identity)["state"] == "queued", row(identity)["error"]
        with worker() as new:
            assert reached[1].wait(60), row(identity)["error"]
            old.send_signal(signal.SIGCONT)
            release[0].set()
            old.wait(timeout=60)
            task = row(identity)
            assert task["state"] == "running" and not task["error"], (task["state"], task["error"])
            release[1].set()
            new.wait(timeout=90)
    task = row(identity)
    assert task["state"] == "completed" and task["result"] == TEXT, (task["error"], stand_in.seen, task["engine_trace"])
