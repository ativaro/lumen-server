"""The native worker end to end: one clock, abort, body crash recovery and two replicas."""
import subprocess
import time
from uuid import uuid4

from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from test_auth import account
from server.db import connection
import native_worker

BLOCKING_BODY = """import json,os,sys,time
from pathlib import Path
from server import task_execution
marker,release=Path(sys.argv[1]),Path(sys.argv[2])
def respond(task,context,check,progress):
 with marker.open('a') as f: f.write(str(task['id'])+' '+str(os.getpid())+'\\n')
 if sys.argv[3]=='crash' and not Path(str(marker)+'.crashed').exists():
  Path(str(marker)+'.crashed').touch()
  os._exit(1)
 while not release.exists(): time.sleep(0.05)
 return json.dumps({'action':'answer','text':'Synthetic answer'}) if task.get('_service_protocol') else 'Synthetic answer'
task_execution.respond=respond
task_execution.serve()
"""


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


def lines(marker):
    return marker.read_text().splitlines() if marker.exists() else []


def stop(process):
    process.terminate()
    try:
        return process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait(timeout=5)


def test_abort_request_during_body_is_acknowledged_as_aborted(isolated_database, tmp_path, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    marker, release = tmp_path / "calls", tmp_path / "release"
    client, _ = account()
    identity = task(client)
    process = native_worker.spawn_bridge(tmp_path, BLOCKING_BODY, marker, release, "block",
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for(lambda: lines(marker))
        with connection() as db:
            assert db.execute("SELECT procrastinate_cancel_job_v1(%s,true,false) AS id", (job(identity)["id"],)).fetchone()["id"]
        release.touch()
        wait_for(lambda: job(identity)["status"] == "aborted")
        # Abort is a queue decision; the body's own task fence decided the visible result.
        assert state(identity) == "completed"
    finally:
        release.touch()
        assert stop(process) == 0


def test_body_crash_restarts_the_bridge_and_recovers_once(isolated_database, tmp_path, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    marker, release = tmp_path / "calls", tmp_path / "release"
    release.touch()
    client, _ = account()
    identity = task(client)
    process = native_worker.spawn_bridge(tmp_path, BLOCKING_BODY, marker, release, "crash",
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # The lost answer is retried; the repeated body sees its own running lease and stops.
        wait_for(lambda: (job(identity) or {}).get("status") == "succeeded", 30)
        assert state(identity) == "running"
        assert len(lines(marker)) == 1
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (identity,))
        wait_for(lambda: state(identity) == "interrupted")
        assert job(identity)["attempts"] == 2
        later = task(client)
        wait_for(lambda: state(later) == "completed", 30)
        pids = {line.split()[1] for line in lines(marker)}
        assert len(pids) == 2, "The bridge was not restarted after its crash"
    finally:
        assert stop(process) == 0


def test_two_workers_share_one_clock_and_never_run_a_task_twice(isolated_database, tmp_path, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "4")
    marker, release = tmp_path / "calls", tmp_path / "release"
    release.touch()
    processes = [native_worker.spawn_bridge(tmp_path, BLOCKING_BODY, marker, release, "block",
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(2)]
    try:
        identities = [task(account()[0]) for _ in range(6)]
        wait_for(lambda: all(state(identity) == "completed" for identity in identities), 40)
        calls = [line.split()[0] for line in lines(marker)]
        assert sorted(calls) == sorted(identities)
        with connection() as db:
            holders = db.execute("""SELECT count(*) AS n FROM pg_locks WHERE locktype='advisory' AND granted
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
