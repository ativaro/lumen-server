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
from server.db import connection
from native_worker import execute
from native_worker import recover_expired
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server


def test_hard_worker_exit_stops_at_durable_task_boundary(isolated_database, tmp_path, monkeypatch, rust_server):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # The child deliberately mocks task_execution.respond.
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
