"""Procrastinate 3.10 wire format -> Rust transport, actual SIGKILL and native recovery.

The synthetic Rust handler is test-only: it touches no providers, sources or files.
"""
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_rust_access import rust_test_database_url

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def queue_binary():
    result = subprocess.run(
        ["cargo", "test", "--locked", "--manifest-path", str(ROOT / "rust/Cargo.toml"),
         "--lib", "--no-run", "--message-format=json"],
        capture_output=True, text=True, check=True, timeout=240,
    )
    return next(row["executable"] for line in result.stdout.splitlines()
                if (row := json.loads(line)).get("reason") == "compiler-artifact"
                and row.get("executable") and row["target"]["name"] == "lumen_backend")


@pytest.fixture
def queue_fixture(isolated_database, tmp_path):
    url = rust_test_database_url()
    with connection() as db:
        native_worker.apply_schema(db)
    browser, _ = account()
    response = browser.post("/api/tasks", json={"kind": "assistant", "prompt": "Rust queue contract",
                                               "idempotency_key": str(uuid4())})
    assert response.status_code == 200, response.text
    task = response.json()
    with connection() as db:
        job = native_worker.defer(db, "lumen.rust.contract", {"task_id": task["id"], "generation": 1},
                                  queue="rust-contract", lock=task["id"], queueing_lock=task["id"] + ":1")
        unknown = native_worker.defer(db, "foreign.only", {}, queue="default")
    fixture = {"url": url, "task_id": task["id"], "job_id": job, "unknown_job": unknown,
               "marker": str(tmp_path / "checkpoint"), "pause": ""}
    path = tmp_path / "fixture.json"
    path.touch(mode=0o600)
    try:
        yield browser, fixture, path
    finally:
        path.unlink(missing_ok=True)


def command(binary, name):
    return [binary, "--ignored", "--exact", "queue::tests::" + name, "--test-threads=1"]


def run_probe(binary, fixture, path, test="process_probe"):
    path.write_text(json.dumps(fixture))
    result = subprocess.run(command(binary, test), env={**os.environ, "LUMEN_RUST_TEST_FIXTURE": str(path)},
                            capture_output=True, text=True, timeout=20)
    assert fixture["url"] not in result.stdout + result.stderr, "Credential exposed"
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_rust_procrastinate_claim_attempt_abort_and_foreign_queue(queue_binary, queue_fixture):
    _, fixture, path = queue_fixture
    run_probe(queue_binary, fixture, path, "postgres_queue_contract")
    with connection() as db:
        job = db.execute("SELECT status,attempts FROM procrastinate_jobs WHERE id=%s", (fixture["job_id"],)).fetchone()
        assert job == {"status": "aborted", "attempts": 2}
        assert db.execute("SELECT result FROM tasks WHERE id=%s", (fixture["task_id"],)).fetchone()["result"] == ""
        assert db.execute("SELECT count(*) AS n FROM procrastinate_workers").fetchone()["n"] == 0


@pytest.mark.parametrize("phase", ["before_claim", "claimed", "started", "progress", "before_commit", "committed"])
def test_rust_process_crash_publication_recovery(queue_binary, queue_fixture, phase):
    _, fixture, path = queue_fixture
    fixture["pause"] = phase
    path.write_text(json.dumps(fixture))
    with (path.parent / "rust.log").open("w+") as log:
        process = subprocess.Popen(command(queue_binary, "process_probe"),
            env={**os.environ, "LUMEN_RUST_TEST_FIXTURE": str(path)}, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 10
            while not Path(fixture["marker"]).exists():
                assert process.poll() is None, "Rust process exited before checkpoint"
                assert time.monotonic() < deadline, "Rust checkpoint timeout"
                time.sleep(.01)
            process.kill()
            assert process.wait(timeout=5) < 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            log.seek(0)
            assert fixture["url"] not in log.read(), "Credential exposed"
    with connection() as db:
        task = db.execute("SELECT state,result FROM tasks WHERE id=%s", (fixture["task_id"],)).fetchone()
        expected = {"before_claim": "queued", "claimed": "queued", "started": "running",
                    "progress": "running", "before_commit": "running", "committed": "completed"}[phase]
        assert task["state"] == expected
        if phase == "before_commit":
            assert task["result"] == "Synthetic progress", "Uncommitted publication escaped"
        db.execute("UPDATE procrastinate_workers SET last_heartbeat=now()-interval '31 seconds'")
        db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (fixture["task_id"],))
        native_worker.recover_expired(db)

    # The native worker prunes the dead owner and returns its cut-off delivery to the queue.
    assert native_worker.step("stalled")["recovered"] == int(phase not in ("before_claim", "committed"))
    fixture["pause"] = ""
    run_probe(queue_binary, fixture, path)
    with connection() as db:
        task = db.execute("SELECT state,result FROM tasks WHERE id=%s", (fixture["task_id"],)).fetchone()
        assert task["state"] == ("completed" if phase in ("before_claim", "claimed", "committed") else "interrupted")
        publications = db.execute("SELECT count(*) AS n FROM events WHERE kind='task.changed' AND payload->>'id'=%s AND payload->>'state'='completed'", (fixture["task_id"],)).fetchone()["n"]
        assert publications == int(task["state"] == "completed")
        assert db.execute("SELECT status FROM procrastinate_jobs WHERE id=%s", (fixture["unknown_job"],)).fetchone()["status"] == "todo"
        assert db.execute("SELECT status FROM procrastinate_jobs WHERE id=%s", (fixture["job_id"],)).fetchone()["status"] == "succeeded"
    with connection() as db:
        duplicate = native_worker.defer(db, "lumen.rust.contract", {"task_id": fixture["task_id"], "generation": 1},
                                        queue="rust-contract", lock=fixture["task_id"])
    run_probe(queue_binary, fixture, path)
    with connection() as db:
        assert db.execute("SELECT status FROM procrastinate_jobs WHERE id=%s", (duplicate,)).fetchone()["status"] == "succeeded"
        assert db.execute("SELECT count(*) AS n FROM events WHERE kind='task.changed' AND payload->>'id'=%s AND payload->>'state'='completed'", (fixture["task_id"],)).fetchone()["n"] == publications


@pytest.mark.parametrize("change", ["generation", "cancel"])
def test_rust_delivery_cannot_overwrite_new_generation_or_cancel(queue_binary, queue_fixture, change):
    browser, fixture, path = queue_fixture
    if change == "generation":
        with connection() as db:
            db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (fixture["task_id"],))
    else:
        assert browser.post("/api/tasks/" + fixture["task_id"] + "/cancel", json={}).status_code == 200
    run_probe(queue_binary, fixture, path)
    with connection() as db:
        row = db.execute("SELECT state,result FROM tasks WHERE id=%s", (fixture["task_id"],)).fetchone()
        assert row == {"state": "queued" if change == "generation" else "cancelled", "result": ""}


def test_two_queue_owners_cannot_own_same_delivery(queue_binary, queue_fixture):
    _, fixture, path = queue_fixture
    fixture["pause"] = "claimed"
    path.write_text(json.dumps(fixture))
    with (path.parent / "mixed.log").open("w+") as log:
        process = subprocess.Popen(command(queue_binary, "process_probe"),
            env={**os.environ, "LUMEN_RUST_TEST_FIXTURE": str(path)}, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 10
            while not Path(fixture["marker"]).exists():
                assert process.poll() is None
                assert time.monotonic() < deadline
                time.sleep(.01)

            # A second queue owner sees neither the claimed delivery nor anything but its own job.
            with connection() as db:
                identity = db.execute("SELECT worker_id FROM procrastinate_register_worker_v1()").fetchone()["worker_id"]
                assert db.execute("SELECT id FROM procrastinate_fetch_job_v2(ARRAY['rust-contract'],%s)",
                                  (identity,)).fetchone()["id"] is None
                own = db.execute("SELECT id FROM procrastinate_fetch_job_v2(ARRAY['default'],%s)",
                                 (identity,)).fetchone()["id"]
                assert own == fixture["unknown_job"]
                db.execute("SELECT procrastinate_finish_job_v1(%s,'succeeded',false)", (own,))
                db.execute("SELECT procrastinate_unregister_worker_v1(%s)", (identity,))
            Path(fixture["marker"]).with_suffix(".resume").touch()
            assert process.wait(timeout=10) == 0
            log.seek(0)
            assert fixture["url"] not in log.read()
            with connection() as db:
                assert db.execute("SELECT state FROM tasks WHERE id=%s", (fixture["task_id"],)).fetchone()["state"] == "completed"
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
