"""The worker's sign of life does not stand behind its work: a clock whose step hangs, or waits for a place of the
worker's pool, still says that it lives, so no health check restarts the worker and every run with it."""
import subprocess
import time

from database import connection
import native_worker
from test_worker_native import stop


def age():
    with connection() as db:
        row = db.execute("SELECT extract(epoch FROM clock_timestamp()-seen) AS age FROM service_health"
                         " WHERE name='worker'").fetchone()
    return float(row["age"]) if row else None


def test_the_clock_says_it_lives_while_its_work_is_stuck(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    # The smallest pool a worker takes: one run and eight for everything else.
    monkeypatch.setenv("LUMEN_JOB_CONCURRENCY", "1")
    worker = native_worker.spawn({}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 20
        while age() is None:
            assert time.monotonic() < until and worker.poll() is None, "the worker did not start"
            time.sleep(0.2)
        with connection() as db, db.transaction():
            db.execute("LOCK TABLE tasks IN ACCESS EXCLUSIVE MODE")
            time.sleep(8)
            stale = age()
        assert stale < 5, f"the last sign of life was {stale:.0f} s ago"
    finally:
        assert stop(worker) == 0
