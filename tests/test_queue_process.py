"""Real Procrastinate process: SIGKILL, restart, duplicate delivery and periodic dispatch."""

import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4
from test_auth import account
from server.db import connection


def wait_for(check, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError("Worker did not reach its durable checkpoint")


def test_real_queue_crash_restart_periodic_and_duplicate(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # The child deliberately mocks worker.respond.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "2")  # This contract exercises concurrent users.
    a, _ = account()
    body = dict(prompt="Synthetic pause", idempotency_key=str(uuid4()))
    response = a.post("/api/tasks", json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    marker = tmp_path / "calls"
    code = """import asyncio,sys,time
from pathlib import Path
from server import worker
def respond(task,context,check,progress):
 with Path(sys.argv[1]).open('a') as f: f.write(task['id'].__str__()+'\\n')
 while True: time.sleep(1)
worker.respond=respond
asyncio.run(worker.main())
"""

    def start():
        return subprocess.Popen(
            [sys.executable, "-c", code, str(marker)],
            cwd=Path(__file__).parents[1],
            env=os.environ.copy(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    worker = start()
    try:
        wait_for(marker.exists)
        response = a.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())})
        assert response.status_code == 200, response.text
        queued = response.json()
        b, _ = account()
        response = b.post(
            "/api/tasks",
            json=dict(
                prompt="Other person's report",
                kind="summary",
                idempotency_key=str(uuid4()),
            ),
        )
        assert response.status_code == 200, response.text
        independent = response.json()
        wait_for(lambda: b.get("/api/tasks/" + independent["id"]).json()["state"] == "completed")
        assert a.get("/api/tasks/" + queued["id"]).json()["state"] == "queued"
        a.post("/api/tasks/" + queued["id"] + "/cancel", json={})
        worker.kill()
        worker.wait(timeout=5)
        with connection() as db:
            assert (
                db.execute(
                    "SELECT status FROM procrastinate_jobs WHERE args->>'task_id'=%s", (task["id"],)
                ).fetchone()["status"]
                == "doing"
            )
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
            # Redelivery via the actual dispatcher after a crash before outbox acknowledgment.
            db.execute("UPDATE outbox SET queued=false WHERE task_id=%s", (task["id"],))
        worker = start()
        wait_for(lambda: a.get("/api/tasks/" + task["id"]).json()["state"] == "interrupted")
        response = a.post(
            "/api/routines",
            json=dict(
                name="Periodic test",
                kind="summary",
                trigger="interval",
                interval_minutes=15,
                quiet_start=0,
                quiet_end=0,
            ),
        )
        assert response.status_code == 200, response.text
        routine = response.json()
        assert (
            a.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": 1}).status_code
            == 200
        )
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine["id"],))

        def finished():
            with connection() as db:
                return db.execute(
                    "SELECT 1 FROM tasks WHERE routine_id=%s AND state='completed'", (routine["id"],)
                ).fetchone()

        wait_for(finished)
        with connection() as db:
            rows = db.execute(
                "SELECT id,artifact_id FROM tasks WHERE routine_id=%s", (routine["id"],)
            ).fetchall()
            assert len(rows) == 1 and rows[0]["artifact_id"]
            db.execute("UPDATE outbox SET queued=false WHERE task_id=%s", (rows[0]["id"],))
        redeliver = "from server.worker import queue,execute; import sys\nwith queue.open(): execute.defer(task_id=sys.argv[1])"
        for identity in (task["id"], str(rows[0]["id"])):
            subprocess.run(
                [sys.executable, "-c", redeliver, identity],
                env=os.environ.copy(),
                check=True,
                capture_output=True,
            )
        time.sleep(2.5)
        with connection() as db:
            assert db.execute("SELECT count(*) AS n FROM files").fetchone()["n"] == 2
        assert marker.read_text().splitlines() == [task["id"]]
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)
