"""The shipped worker answers a conversation end to end: the whole process, the engine protocol and no debug-only step."""
import time
from uuid import uuid4

import pytest

from native_worker import spawn
from server.db import connection
from test_rust_api import auth, rust_server as rust_server
from test_rust_provider_models import configured, runtime as runtime
from test_worker_native import stop

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_worker_process_answers_a_conversation_through_the_engine(runtime):
    client, _ = runtime
    owner, user = configured("worker")
    response = client.post("/api/tasks", headers=auth(owner),
                           json={"prompt": "Native worker acceptance", "idempotency_key": str(uuid4())})
    assert response.status_code == 200, response.text
    task = response.json()["id"]
    with connection() as db:
        # The engine double answers a plain conversation; the tool connection has its own tests.
        db.execute("UPDATE tasks SET tools_enabled=false WHERE id=%s", (task,))
    process = spawn()
    try:
        deadline = time.monotonic() + 120
        while True:
            with connection() as db:
                row = db.execute("SELECT state,error FROM tasks WHERE id=%s", (task,)).fetchone()
            if row["state"] in ("completed", "failed", "cancelled", "interrupted"):
                break
            assert process.poll() is None, "The worker process ended"
            assert time.monotonic() < deadline, row
            time.sleep(0.2)
    finally:
        stop(process)
    assert row["state"] == "completed", row["error"]
    detail = client.get("/api/tasks/" + task, headers=auth(owner))
    assert detail.status_code == 200 and detail.json()["result"] == "OK", detail.text
    # The answer is published like any other: one result file of the account, and nothing waits in the queue.
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM procrastinate_jobs WHERE status IN ('todo','doing')").fetchone()["n"] == 0
        assert db.execute("SELECT artifact_id IS NOT NULL AS stored FROM tasks WHERE id=%s", (task,)).fetchone()["stored"]
