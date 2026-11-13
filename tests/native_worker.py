"""Test entry points of the native worker (`lumen-backend worker`).

The worker owns clock, outbox dispatch, queues and recovery; tests drive single clock steps with
`worker --once STEP` or start the whole process, which supervises `server.task_execution`.
"""
from contextlib import contextmanager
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


class StructuredResponseError(RuntimeError):
    """The scripted model returned no usable structured result."""


# Scripted model of the debug engine seam: `respond(task, context, check[, progress]) -> text`.
# A test sets it with `monkeypatch.setattr(native_worker, "respond", ...)`; without it the worker
# uses the configured engine binary.
class Denied(OSError):
    """The body's own guard ended the run; the script passes that on unchanged."""


respond = None
# The same seam for a run that reaches its tools through the tool connection (the task then carries
# `_native`): `run(task, context, check[, progress]) -> text`. Without it such runs use `respond`.
run = None


def _answer(stream, failures):
    from server.db import connection

    def ask(message):
        stream.write(json.dumps(message) + "\n")
        stream.flush()
        reply = json.loads(stream.readline())
        if not reply["ok"]:
            if reply["kind"] == "structured":
                raise StructuredResponseError(reply["text"])
            if reply["kind"] == "shown":
                raise RuntimeError(reply["text"])
            if reply["kind"] == "denied":
                raise Denied("The task guard denied this run")
            raise OSError("The task guard failed")

    try:
        asked = json.loads(stream.readline())
        with connection() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=%s", (asked["task"],)).fetchone() or {}
            project_run = bool(db.execute("SELECT 1 FROM project_runs WHERE task_id=%s", (asked["task"],)).fetchone())
        task = dict(task, prompt=asked["prompt"], title=asked["title"], project_run=project_run)
        check = lambda: ask({"op": "check"})  # noqa: E731
        if asked["native"]:
            task["_native"] = dict(asked["native"], check=check)
            task["_memory_learning"] = asked["native"]["learning"]
        for key in ("service_protocol", "service_schema", "structured_schema"):
            if asked[key] is not None:
                task["_" + key] = asked[key]
        if asked["ephemeral"]:
            task["_ephemeral"] = True
        task["_system"] = asked.get("system")
        task["_trace"] = lambda messages, model: ask({"op": "messages", "messages": messages, "model": model})
        arguments = [task, asked["context"], check, lambda text: ask({"op": "progress", "text": text})]
        script = run if asked["native"] and not asked["native"]["learning"] and run is not None else respond
        if script is None:
            raise AssertionError("This model run has no scripted answer")
        import inspect
        parameters = inspect.signature(script).parameters.values()
        if not any(p.kind == p.VAR_POSITIONAL for p in parameters):
            arguments = arguments[:sum(p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) for p in parameters)]
        try:
            text = script(*arguments)
        except StructuredResponseError as error:
            message = {"op": "raise", "kind": "structured", "text": str(error)}
        except RuntimeError as error:
            message = {"op": "raise", "kind": "shown", "text": str(error)}
        except Denied:
            message = {"op": "raise", "kind": "denied", "text": ""}
        except BaseException as error:
            if isinstance(error, AssertionError):
                failures.append(error)
            message = {"op": "raise", "kind": "other", "text": ""}
        else:
            message = {"op": "result", "text": text}
        stream.write(json.dumps(message) + "\n")
        stream.flush()
    except BaseException as error:  # A broken seam must fail the test, not hang the worker.
        failures.append(error)


@contextmanager
def scripted():
    """Answer the worker's model runs from this process while one step or worker runs."""
    if respond is None and run is None:
        yield {}
        return
    import shutil
    import socket
    import tempfile
    from threading import Thread

    directory = tempfile.mkdtemp(prefix="lumen-engine-")
    path = os.path.join(directory, "engine.sock")
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen(16)
    failures = []

    def accept():
        while True:
            try:
                connection, _ = server.accept()
            except OSError:
                return
            def serve(connection=connection):
                with connection, connection.makefile("rw") as stream:
                    _answer(stream, failures)
            Thread(target=serve, daemon=True).start()

    Thread(target=accept, daemon=True).start()
    try:
        yield {"LUMEN_TEST_ENGINE": path}
    finally:
        server.close()
        shutil.rmtree(directory, ignore_errors=True)
    if failures:
        raise failures[0]


def step(name, extra=None):
    with scripted() as engine:
        result = subprocess.run([str(binary()), "worker", "--once", name], env=environment({**(extra or {}), **engine}),
                                capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert result.returncode == 0, result.stderr
    if os.getenv("LUMEN_TEST_TRACE"):
        print("WORKERTRACE", name, result.stderr)
    return json.loads(result.stdout)


def execute(task_id, generation=1):
    """One run of the native task body for a queued task, as the worker's `lumen.execute` job runs it."""
    step(f"execute:{task_id}:{generation}")
    if os.getenv("LUMEN_TEST_TRACE"):
        # Opt-in diagnosis: how the run settled the task.
        from server.db import connection
        with connection() as db:
            row = db.execute("SELECT kind,state,error,left(result,160) AS result FROM tasks WHERE id=%s", (task_id,)).fetchone()
        print("TASKTRACE", task_id, row)


def running_task(user, device=None, **fields):
    """A stored running server task of this account, optionally bound to one of its devices."""
    from uuid import uuid4
    from server.db import connection

    identity = uuid4()
    values = dict(id=identity, actor_id=user["id"], data_owner=user["data_owner"], title="Synthetic task",
                  prompt="Synthetic task", idempotency_key=str(uuid4()), request_hash="synthetic",
                  conversation_id=identity, state="running", tool_device_id=device) | fields
    with connection() as db:
        return db.execute(
            "INSERT INTO tasks(" + ",".join(values) + ",lease_until) VALUES(" + ",".join(["%s"] * len(values))
            + ",now()+interval '10 minutes') RETURNING *", list(values.values())).fetchone()


def tool(task, name, arguments):
    """One task-bound tool call through its durable receipt. A refusal raises, as a direct call did."""
    from uuid import uuid4
    from fastapi import HTTPException
    from server import assistant_tools

    result = assistant_tools.execute(task, name, arguments, uuid4(), lambda: None)
    if isinstance(result, dict) and isinstance(result.get("error"), str) and set(result) <= {"error", "uncertain", "inputSchema", "error_code"}:
        raise HTTPException(409, result["error"])
    return result


def memory_learn(task_id, generation=1):
    """The queue body `lumen.memory.learn` for one task."""
    return step(f"learn-job:{task_id}:{generation}")


def learn(task):
    """The learning pass a completed task starts; settles its own outcome."""
    return step("learn:" + str(task["id"]))


def spawn(extra=None, **kwargs):
    """The whole worker process: clock and every queue."""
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


# Four mono 16-bit frames at 24 kHz, as the voice engine writes them.
VOICE_WAV = (r"RIFF\054\000\000\000WAVEfmt \020\000\000\000\001\000\001\000\300\135\000\000\200\273\000\000"
             r"\002\000\020\000data\010\000\000\000\001\000\002\000\003\000\004\000")


def script(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o700)
    return str(path)


def speech_engines(monkeypatch):
    """Pinned synthetic speech and voice models with stand-in engines in the current LUMEN_DATA. The
    worker reads this catalogue; no model runs."""
    import hashlib
    root = Path(os.environ["LUMEN_DATA"])
    catalogue = json.loads((ROOT / "server/media_models.json").read_text())
    catalogue["speech"].update(model_size=5, model_hash=hashlib.sha256(b"model").hexdigest())
    (root / "speech-models").mkdir(parents=True, exist_ok=True)
    (root / "speech-models" / catalogue["speech"]["filename"]).write_bytes(b"model")
    (root / "voice-models").mkdir(parents=True, exist_ok=True)
    for index, entry in enumerate(catalogue["voice"]["models"]):
        content = b"voice%d" % index
        (root / "voice-models" / entry[0]).write_bytes(content)
        entry[1:] = [len(content), hashlib.sha256(content).hexdigest()]
    (root / "models.json").write_text(json.dumps(catalogue))
    monkeypatch.setenv("LUMEN_TEST_MEDIA_MODELS", str(root / "models.json"))
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(
        root / "recognizer",
        """printf '%s' '{"transcription":[{"offsets":{"from":0,"to":900},"text":" Hallo Welt "},"""
        """{"offsets":{"from":61000,"to":62000},"text":"Zweiter Satz"}]}' > transcript.json"""))
    monkeypatch.setenv("LUMEN_TTS_BIN", script(
        root / "voice", "echo 'generated 12 frames' >&2\nprintf '" + VOICE_WAV + "' > audio.wav"))
