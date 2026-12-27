"""The native tool dispatcher of a running task, as its engine reaches it during a run.

`lumen-backend tool-dispatch` (debug builds only) builds the same dispatcher the worker gives a run:
permits, schema checks, receipts, sources and replay rules. Tests use it where a scripted model per
call would only add noise; whole runs are covered by test_taskexec_tools.
"""
import json
import os
from pathlib import Path
import subprocess
from uuid import uuid4

from fastapi import HTTPException

from database import database_url, origin

CONTRACT = json.loads((Path(__file__).resolve().parents[1] / "server/tool_contract.json").read_text())
TOOLS = {name: spec for name, spec in CONTRACT["tools"].items() if not spec.get("device_only")}


def _dispatch(task, operation, *, whole=False, **fields):
    from native_worker import binary

    env = {**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])}
    if whole:
        env["LUMEN_TEST_WHOLE_RESULTS"] = "1"
    env.setdefault("LUMEN_ORIGIN", origin())
    request = dict(task=str(task["id"]), operation=operation, **fields)
    if task.get("generation") is not None:
        request["generation"] = task["generation"]
    done = subprocess.run([str(binary()), "tool-dispatch"], input=json.dumps(request, default=str).encode(),
                          capture_output=True, env=env, check=True, timeout=600)
    reply = json.loads(done.stdout)
    if set(reply) == {"result"}:
        return reply["result"]
    if reply["status"] >= 500:
        print(done.stderr.decode(errors="replace")[:1500])
    raise HTTPException(reply["status"], reply["detail"])


def catalogue(task, **fields):
    """Every tool this run may use, listed or loaded on demand: name, description and input schema."""
    return _dispatch(task, "reachable", **fields)["tools"]


def listed(task, **fields):
    """What this run's engine is listed: the direct tools with their definitions, and the two tools that load the
    others (`rust/src/tool_lazy.rs`)."""
    return _dispatch(task, "catalogue", **fields)["tools"]


def history(task):
    """The prior calls as the next engine step reads them, after the run's own source check."""
    catalogue(task)
    return _dispatch(task, "history")


def execute(task, name, arguments, call_id=None, *_, whole=False):
    """One new call with its own receipt (`call_id`), exactly as the dispatcher records it.

    Older tests reserve `call_id` with an empty receipt first; the dispatcher records its own, so the
    unanswered reservation goes before the call.
    """
    if call_id:
        from database import connection

        with connection() as db:
            db.execute("DELETE FROM assistant_tool_calls WHERE id=%s AND task_id=%s AND state='started'",
                       (call_id, task["id"]))
            done = db.execute("SELECT result FROM assistant_tool_calls WHERE id=%s AND task_id=%s",
                              (call_id, task["id"])).fetchone()
        if done:
            # A finished receipt is the answer the run already gave; repeating it reads it back.
            return done["result"]
    reply = _dispatch(task, "execute", whole=whole, name=name, arguments=arguments, call=str(call_id or uuid4()))
    # The model reads a refused call as its result; tests get it as the refusal it is.
    if isinstance(reply, dict) and set(reply) == {"refused", "result"}:
        code = reply["result"].get("error_code")
        raise HTTPException(reply["refused"], reply["result"]["error"],
                            headers={"X-Lumen-Document-Error": code} if code else None)
    return reply


def invoke(task, name, arguments, call_id=None):
    """The tool body's whole answer, as the former direct call returned it; `execute` is what the model reads."""
    return execute(task, name, arguments, call_id, whole=True)


def calls(task, requests, **fields):
    """Several of the engine's calls in one process, one after the other: `requests` are `(request_id, name, arguments)`."""
    data = [{"id": request_id, "name": name, "arguments": arguments} for request_id, name, arguments in requests]
    return _dispatch(task, "calls", data=data, **fields)


def call(task, name, arguments, request_id, **fields):
    """The engine's `tools/call` with its replay rules; `request_id` is the JSON-RPC id."""
    return _dispatch(task, "call", data={"id": request_id, "name": name, "arguments": arguments}, **fields)


def recorded(task, name):
    """The source revisions the dispatcher stored with the task's last `name` call."""
    from database import connection

    with connection() as db:
        return db.execute("SELECT source_revisions FROM assistant_tool_calls WHERE task_id=%s AND name=%s "
                          "ORDER BY created DESC,id DESC LIMIT 1", (task["id"], name)).fetchone()["source_revisions"]


def recheck(task, name, sources=(), revisions=None):
    """A completed receipt of `name` for the running task, rechecked as the run's next engine step does."""
    from database import connection
    from psycopg.types.json import Jsonb

    with connection(task["actor_id"]) as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,sources,"
                   "source_revisions,state,finished) VALUES(%s,%s,%s,%s,%s,'{}','{}',%s,%s,'completed',now())",
                   (uuid4(), task["id"], task["data_owner"], task["actor_id"], name,
                    Jsonb([str(s) for s in sources]), Jsonb(revisions or {})))
    return history(task)
