"""Exercise the actual native dispatcher with a persisted task and tool receipt."""
import os
from pathlib import Path
import subprocess
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from server import assistant_tools
from server.db import connection
from test_rust_access import rust_test_database_url


@pytest.fixture
def drive_tools(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["cargo", "build", "--locked", "--quiet", "--manifest-path", str(root / "rust/Cargo.toml")],
        check=True,
        timeout=180,
    )
    target = Path(os.environ.get("CARGO_TARGET_DIR", root / "rust/target")) / "debug/lumen-backend"
    monkeypatch.setenv("LUMEN_DATABASE_URL", rust_test_database_url())
    monkeypatch.setenv("LUMEN_RUST_TOOL_BINARY", str(target))
    return target


def running(client, user, device=None, destination=None):
    response = client.post(
        "/api/tasks", json=dict(prompt="Synthetic file tool contract", idempotency_key=str(uuid4()))
    )
    response.raise_for_status()
    identity = response.json()["id"]
    with connection(user["id"]) as db:
        return db.execute(
            "UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes',tool_device_id=%s,data_owner=%s WHERE id=%s RETURNING *",
            (device, destination or user["data_owner"], identity),
        ).fetchone()


def receipt(task, name, arguments):
    identity = uuid4()
    with connection(task["actor_id"]) as db:
        db.execute(
            "INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments) VALUES(%s,%s,%s,%s,%s,%s)",
            (identity, task["id"], task["data_owner"], task["actor_id"], name, Jsonb(arguments)),
        )
    return identity


def invoke(task, name, arguments):
    return assistant_tools.invoke(task, name, arguments, receipt(task, name, arguments))
