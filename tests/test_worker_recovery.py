"""An actual killed process leaves a durable interrupted task, never a blind replay."""

import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
from test_auth import account
from server.db import connection
from server.task_execution import execute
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
    marker = tmp_path / "entered"
    code = """import sys,time
from pathlib import Path
from server import task_execution
def pause(task,context,check,progress):
 Path(sys.argv[2]).write_text('entered')
 while True: time.sleep(1)
task_execution.respond=pause
task_execution.execute(sys.argv[1])
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", code, task["id"], str(marker)],
        env=os.environ.copy(),
        cwd=Path(__file__).parents[1],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert marker.exists()
        proc.kill()
        proc.wait(timeout=5)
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
