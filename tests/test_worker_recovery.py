import native_worker
import pytest
from threading import Event
"""An actual killed process leaves a durable interrupted task, never a blind replay."""

import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
from test_auth import account
from database import connection
from native_worker import execute
from native_worker import recover_expired
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server


def test_hard_worker_exit_stops_at_durable_task_boundary(isolated_database, tmp_path, monkeypatch, rust_server):
    a, _ = account()
    response = a.post(
        "/api/tasks",
        json=dict(prompt="Synthetic crash", idempotency_key=str(uuid4())),
    )
    assert response.status_code == 200, response.text
    task = response.json()
    entered = Event()

    def pause(task, context, check, progress):
        entered.set()
        Event().wait()  # This model never answers; the worker is killed during the run.

    monkeypatch.setattr(native_worker, "respond", pause)
    scripted = native_worker.scripted()
    engine = scripted.__enter__()
    proc = subprocess.Popen(
        [str(native_worker.binary()), "worker", "--once", f"execute:{task['id']}:1"],
        env=native_worker.environment(engine),
        cwd=Path(__file__).parents[1],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert entered.wait(20)
        proc.kill()
        proc.wait(timeout=5)
        monkeypatch.setattr(native_worker, "respond", lambda *args: pytest.fail("An interrupted task ran again"))
        with connection() as db:
            row = db.execute("SELECT state,lease_until FROM tasks WHERE id=%s", (task["id"],)).fetchone()
            assert row["state"] == "running" and row["lease_until"]
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
            recover_expired(db)
        execute(task["id"])
        row = a.get("/api/tasks/" + task["id"]).json()
        assert row["state"] == "interrupted" and not row["artifact_id"] and not row["result"]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_recovery_requires_the_current_checkpoint_and_a_released_folder(isolated_database, rust_server):
    """A live but quiet owner keeps the full lease. Only a confirmed exit advances now."""
    import fcntl
    from psycopg.types.json import Jsonb

    client, user = account()
    task = client.post("/api/tasks", json=dict(prompt="Synthetic owner", idempotency_key=str(uuid4()))).json()
    identity = task["id"]
    folder = Path(os.environ["LUMEN_DATA"]) / "engines" / str(user["id"]) / "account/runtime" / f"run-{identity}"
    folder.mkdir(parents=True)
    info = folder.stat()
    checkpoint = dict(generation=1, write=str(uuid4()), folder=f"{info.st_dev}:{info.st_ino}")

    def pin(**values):
        trace = dict(checkpoint=values, resume=dict(count=0))
        with connection() as db:
            db.execute("""UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds',
                          engine_session='test',engine_trace=%s WHERE id=%s""", (Jsonb(trace), identity))
            db.execute("UPDATE outbox SET queued=true WHERE task_id=%s", (identity,))

    def state():
        native_worker.recover_expired()
        with connection() as db:
            row = db.execute("""SELECT state,generation,engine_trace->'resume'->'count' AS restarts,queued
                FROM tasks JOIN outbox ON task_id=tasks.id WHERE tasks.id=%s""", (identity,)).fetchone()
        return row["state"],row["generation"],row["restarts"],row["queued"]

    alive = ("running", 1, 0, True)
    pin(generation=1, write=checkpoint["write"])
    assert state() == alive  # unmarked owner
    pin(**dict(checkpoint, generation=0))
    assert state() == alive  # another generation
    pin(**dict(checkpoint, folder="0:0"))
    assert state() == alive  # missing / replaced directory
    pin(**checkpoint)
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert state() == alive
    finally:
        os.close(fd)
    assert state() == ("queued", 2, 1, False)
    assert state() == ("queued", 2, 1, False)
