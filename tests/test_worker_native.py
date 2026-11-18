"""The native worker end to end: one clock, abort during a body and two replicas.

A killed worker and its restart are covered by `test_queue_process.py`.
"""
import subprocess
import threading
import time
from uuid import uuid4

from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from test_auth import account
from database import connection
import native_worker

def wait_for(check, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("Native worker did not reach its checkpoint")


def task(client):
    response = client.post("/api/tasks", json={"prompt": "Synthetic native worker task", "idempotency_key": str(uuid4())})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def job(identity):
    with connection() as db:
        return db.execute("SELECT id,status,attempts FROM procrastinate_jobs WHERE task_name='lumen.execute' AND args->>'task_id'=%s",
                          (identity,)).fetchone()


def state(identity):
    with connection() as db:
        row = db.execute("SELECT state,error FROM tasks WHERE id=%s", (identity,)).fetchone()
    assert row["state"] != "failed", row["error"]
    return row["state"]


def stop(process):
    process.terminate()
    try:
        return process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=5)


class Model:
    """A scripted model that records each run and blocks until released."""
    def __init__(self):
        self.calls, self.release = [], threading.Event()

    def __call__(self, task, context, check, progress):
        self.calls.append(str(task["id"]))
        assert self.release.wait(60), "The scripted model was never released"
        return "Synthetic answer"


def test_abort_request_during_body_is_acknowledged_as_aborted(isolated_database, tmp_path, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    model = Model()
    monkeypatch.setattr(native_worker, "respond", model)
    client, _ = account()
    identity = task(client)
    with native_worker.scripted() as engine:
        process = native_worker.spawn(engine, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            wait_for(lambda: model.calls)
            with connection() as db:
                assert db.execute("SELECT procrastinate_cancel_job_v1(%s,true,false) AS id", (job(identity)["id"],)).fetchone()["id"]
            model.release.set()
            wait_for(lambda: job(identity)["status"] == "aborted")
            # Abort is a queue decision; the body's own task fence decided the visible result.
            assert state(identity) == "completed"
        finally:
            model.release.set()
            assert stop(process) == 0


def test_two_workers_share_one_clock_and_never_run_a_task_twice(isolated_database, tmp_path, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "4")
    model = Model()
    model.release.set()
    monkeypatch.setattr(native_worker, "respond", model)
    with native_worker.scripted() as engine:
        processes = [native_worker.spawn(engine, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(2)]
        try:
            identities = [task(account()[0]) for _ in range(6)]
            wait_for(lambda: all(state(identity) == "completed" for identity in identities), 40)
            assert sorted(model.calls) == sorted(identities)
            with connection() as db:
                # pg_locks spans the server; workers of other test databases hold their own clock.
                holders = db.execute("""SELECT count(*) AS n FROM pg_locks WHERE locktype='advisory' AND granted
                    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                    AND objid=(hashtextextended('lumen-worker-clock',0) & 4294967295)::bigint::oid""").fetchone()["n"]
            assert holders == 1
        finally:
            for process in processes:
                assert stop(process) == 0


def test_housekeeping_queues_are_drained_natively_including_calendar(isolated_database, drive_tools):
    # The retired Python worker started no consumer for `calendar-sync`; its jobs stayed `todo`.
    with connection() as db:
        native_worker.apply_schema(db)
        native_worker.defer(db, "lumen.calendar.sync", {}, queue="calendar-sync", queueing_lock="lumen-calendar-sync")
        native_worker.defer(db, "lumen.inbox.sync", {}, queue="inbox-sync", queueing_lock="lumen-inbox-sync")
        native_worker.defer(db, "lumen.document.prepare", {"file_id": str(uuid4()), "offset": 0},
                            queue="document-previews")
    for queue in ("calendar-sync", "inbox-sync", "document-previews"):
        assert native_worker.drain(queue) == 1
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM procrastinate_jobs").fetchone()["n"] == 0
