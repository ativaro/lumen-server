"""Bounded local dispatch; no HTTP endpoint, model-selected executable or identity."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

from fastapi import HTTPException

from .db import connection

NAMES = frozenset(
    (
        "lumen_files_search",
        "lumen_drive_search",
        "lumen_drive_folders",
        "lumen_storage_usage",
        "lumen_drive_create_folder",
    )
)


def configured(name):
    return name in NAMES and bool(os.environ.get("LUMEN_RUST_TOOL_BINARY"))


def execute(task, name, arguments, call_id):
    from .desktop_app_tasks import lock
    from .service_tasks import guard

    binary = Path(os.environ["LUMEN_RUST_TOOL_BINARY"])
    if not binary.is_absolute():
        raise RuntimeError("The native tool executable must be an absolute operator path")
    with connection(task["actor_id"]) as db:
        lock(db, task["id"])
        guard(db, task["id"], {"id": task["actor_id"]}, task["generation"], ("running",))
        receipt = db.execute(
            "SELECT name,arguments FROM assistant_tool_calls WHERE id=%s AND task_id=%s "
            "AND actor_id=%s AND state='started' AND data_owner=%s FOR SHARE",
            (call_id, task["id"], task["actor_id"], task["data_owner"]),
        ).fetchone()
        if not receipt or receipt["name"] != name or receipt["arguments"] != arguments:
            raise HTTPException(409, "Die Werkzeugquittung passt nicht zum aktiven Auftrag.")
        env = {key: os.environ[key] for key in ("LUMEN_DATABASE_URL", "LUMEN_ORIGIN")}
        invocation = json.dumps(
            dict(task=str(task["id"]), call=str(call_id), generation=task["generation"])
        ).encode()
        with tempfile.TemporaryFile() as output:
            subprocess.run(
                [str(binary), "tool"],
                input=invocation,
                stdout=output,
                stderr=subprocess.DEVNULL,
                env=env,
                check=True,
                timeout=20,
            )
            output.seek(0)
            raw = output.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise RuntimeError("Native tool response exceeds its bound")
        reply = json.loads(raw)
        if set(reply) == {"result"}:
            return reply["result"]
        if (
            set(reply) == {"status", "detail"}
            and isinstance(reply["status"], int)
            and 400 <= reply["status"] <= 599
            and isinstance(reply["detail"], str)
        ):
            raise HTTPException(reply["status"], reply["detail"])
        raise RuntimeError("Invalid native tool response")
