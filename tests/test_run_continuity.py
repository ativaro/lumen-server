"""Stage 1b of the one run path (docs/lumen-agent/zielbild.md, point 4): a run lives in a folder of its
own, waits for a Yes and continues in the same engine session.

The model is scripted through the debug engine seam, which has no engine and no session. What the seam
does not reach is covered by the Rust tests of `engine_process.rs` and `taskexec_resume.rs` and by the
probe with the real engine that `docs/agent-continuity.md` records.
"""
import json
from pathlib import Path
from uuid import uuid4

import pytest

import native_worker
from database import connection
from psycopg.types.json import Jsonb
from test_auth import account
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_rust_service_calls import service
from test_taskexec import submit
from test_taskexec_tools import call, receipts, value


def folder(data, user, task):
    """Where the worker keeps the engine profile of one task (`engine_process::run_folder`)."""
    return Path(data) / "engines" / str(user["id"]) / "account" / "runtime" / f"run-{task}"


def settle(task):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (task,)).fetchone()


def keep(path):
    """What the engine leaves in its profile: its session store."""
    (path / "data").mkdir(parents=True)
    (path / "data" / "opencode.db").write_text("sessions")


@pytest.mark.parametrize("ending", ["completed", "failed"])
def test_the_folder_of_a_run_goes_when_the_run_is_over(monkeypatch, tmp_path, isolated_database, rust_server, ending):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    identity = submit(client, tools=True)
    keep(folder(tmp_path, user, identity))

    def script(task, context, check, progress):
        assert folder(tmp_path, user, identity).is_dir()
        if ending == "failed":
            raise RuntimeError("A fixed text")
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == ending
    assert not folder(tmp_path, user, identity).exists()


def test_the_clock_removes_the_folders_of_runs_that_are_over_and_nothing_else(monkeypatch, tmp_path, isolated_database, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    states = ["queued", "running", "waiting_approval", "pause_requested",
              "completed", "failed", "cancelled", "interrupted", "paused"]
    tasks = {state: submit(client, f"Task {state}", tools=True) for state in states}
    with connection() as db:
        for state, identity in tasks.items():
            db.execute("UPDATE tasks SET state=%s WHERE id=%s", (state, identity))
    for identity in [*tasks.values(), str(uuid4())]:
        keep(folder(tmp_path, user, identity))
    other = tmp_path / "engines" / str(user["id"]) / "account" / "runtime" / "probe-live"
    other.mkdir()
    gone = {name for name in ["completed", "failed", "cancelled", "interrupted", "paused"]}
    assert native_worker.step("engines")["removed"] == len(gone) + 1  # and the folder of a task that is not stored
    for state, identity in tasks.items():
        assert folder(tmp_path, user, identity).exists() == (state not in gone), state
    assert other.exists()
    assert native_worker.step("engines")["removed"] == 0
