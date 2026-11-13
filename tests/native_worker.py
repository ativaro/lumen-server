"""Test entry points of the native worker (`lumen-backend worker`).

The worker owns clock, outbox dispatch, queues and recovery; tests drive single clock steps with
`worker --once STEP` or start the whole process, which supervises `server.task_execution`.
"""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
QUEUE_SCHEMA = (ROOT / "rust/src/worker/procrastinate_schema.sql").read_text()


def binary():
    configured = os.environ.get("LUMEN_RUST_TOOL_BINARY")
    if configured:
        return Path(configured)
    if os.getenv("LUMEN_TEST_INSTALLED_PHOTOS") == "1":
        return Path("/usr/local/bin/lumen-backend")
    subprocess.run(["cargo", "build", "--locked", "--quiet", "--manifest-path", str(ROOT / "rust/Cargo.toml")],
                   check=True, timeout=180)
    return Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "rust/target")) / "debug/lumen-backend"


def environment(extra=None):
    from server.desktop_app_session import origin
    from server.rust_tools import database_url

    value = {**os.environ, **(extra or {})}
    value["LUMEN_DATABASE_URL"] = database_url(value["LUMEN_DATABASE_URL"])
    value.setdefault("LUMEN_ORIGIN", origin())
    value.setdefault("LUMEN_EXECUTOR_PYTHON", sys.executable)
    value.setdefault("PYTHONPATH", str(ROOT))
    # The isolated document reader child, as the retired Python dispatcher configured it.
    value.setdefault("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python"))
    value.setdefault("LUMEN_READER_WORKER", str(ROOT / "server/resource_portion_worker.py"))
    return value


def step(name, extra=None):
    result = subprocess.run([str(binary()), "worker", "--once", name], env=environment(extra),
                            capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def spawn(extra=None, **kwargs):
    """The whole worker process: clock, every queue and the supervised Python body bridge."""
    return subprocess.Popen([str(binary()), "worker"], env=environment(extra), cwd=ROOT, **kwargs)


def pending_tasks():
    """The native dispatcher's admission query, read from its source so tests fence the real statement."""
    import re
    source = (Path(__file__).resolve().parents[1] / "rust/src/worker/clock.rs").read_text()
    return re.search(r'const PENDING_TASKS: &str = "([^"]+)";', source)[1]


def apply_schema(db):
    if not db.execute("SELECT to_regclass('procrastinate_jobs') present").fetchone()["present"]:
        db.execute(QUEUE_SCHEMA)


def recover_expired(db=None):
    """Expired leases and the scratch cleanup the worker hands to its Python bridge."""
    if db is not None:
        db.commit()
    rows = step("recover")["recovered"]
    from server import task_execution
    task_execution.cleanup(rows)
    task_execution.cleanup_finished()
    return rows


def dispatch():
    return step("outbox")["dispatched"]


def collect_deleted():
    return step("storage")["collected"]


def photo_tick():
    return step("photos")["created"]


def dispatch_ready_photos():
    """The worker's photo loop: produce background attempts, then dispatch them at once."""
    if photo_tick():
        dispatch()


def device_tick():
    return step("devices")["scheduled"]


def routine_tick(now=None):
    """The routine and block-trigger clock on the native API process (signed internal call)."""
    from server.rust_tools import _run
    arguments = {"operation": "tick"}
    if now is not None:
        arguments["now"] = now.isoformat()
    return _run("routines", arguments, mode="routine-jobs")["queued"]


def capture_watch(routine_id, revision, occurrence=None):
    """Body of `lumen.watch.capture`, as the native queue owner runs it."""
    from server.rust_tools import _run
    value = dict(operation="probe", id=str(routine_id), revision=revision)
    if occurrence is not None:
        value["occurrence"] = occurrence
    return _run("routines", value, mode="routine-jobs")["task_id"]


def vault_cleanup(db=None):
    """Remote Vault unlock relay expiry; part of the clock heartbeat step."""
    if db is not None:
        db.commit()
    step("heartbeat")


def defer(db, task, args, *, queue="default", queueing_lock=None, lock=None):
    """A job row exactly as Procrastinate `defer` writes it (also for legacy receipts)."""
    from psycopg.types.json import Jsonb
    return db.execute(
        "SELECT procrastinate_defer_jobs_v1(ARRAY[ROW(%s,%s,0,%s,%s,%s,NULL)::procrastinate_job_to_defer_v1]) AS ids",
        (queue, task, lock, queueing_lock, Jsonb(args))).fetchone()["ids"][0]


def spawn_bridge(tmp_path, code, *arguments, env=None, **popen):
    """The whole worker with a scripted Python body bridge (`code` ends with `serve()`)."""
    import shlex
    from uuid import uuid4
    script = tmp_path / ("executor-" + uuid4().hex)
    script.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(str(value)) for value in
                                                   (sys.executable, "-c", code, *arguments)) + "\n")
    script.chmod(0o700)
    return spawn({**(env or {}), "LUMEN_EXECUTOR_PYTHON": str(script)}, **popen)


def document_enqueue():
    return step("documents")["enqueued"]


def document_prepare(file_id, offset=0):
    return step("document:%s:%d" % (file_id, offset))


def drain(queue):
    """Claim and finish every available job of one natively owned queue."""
    return step("drain:" + queue)["processed"]


def housekeeping():
    """Scheduled-send/notice, mail, calendar and document enqueues of one clock tick."""
    return step("housekeeping")


def mail_due():
    return step("mail-due")["result"]


def mail_sync(account=None):
    return step("mail" + (":" + str(account) if account else ""))["result"]


def calendar_due():
    return step("calendar-due")["result"]


def calendar_sync(account=None):
    return step("calendar" + (":" + str(account) if account else ""))["result"]
