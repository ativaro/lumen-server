"""Real PostgreSQL/Procrastinate transaction boundaries; only in an isolated test database."""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import procrastinate
import pytest
from test_auth import account
from server import worker
from server.db import connection


@pytest.fixture
def queued_task(isolated_database):
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') AS found").fetchone()["found"]:
            db.execute(worker.queue.schema_manager.get_schema())
    client, _ = account()
    response = client.post(
        "/api/tasks",
        json={
            "kind": "summary",
            "prompt": "Synthetic queue contract",
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 200, response.text
    return {"task_id": response.json()["id"], "generation": 1}


def snapshot(task):
    with connection() as db:
        queued = db.execute("SELECT queued FROM outbox WHERE task_id=%s", (task["task_id"],)).fetchone()[
            "queued"
        ]
        jobs = db.execute("SELECT queueing_lock,args FROM procrastinate_jobs ORDER BY id").fetchall()
    return queued, jobs


def dispatch_once(monkeypatch):
    from server import routines, device_schedules

    class Stopped(Exception):
        pass

    async def stop(*args):
        raise Stopped()

    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(sleep=stop, to_thread=asyncio.to_thread))
    monkeypatch.setattr(worker, "recover_expired", lambda db: None)
    monkeypatch.setattr(routines, "tick", lambda: None)
    monkeypatch.setattr(device_schedules, "tick", lambda: None)

    async def run():
        # Exercise the runtime condition that changes PsycopgConnector's sync bridge.
        app = procrastinate.App(
            connector=procrastinate.PsycopgConnector(conninfo=os.environ["LUMEN_DATABASE_URL"])
        )
        async with app.open_async():
            monkeypatch.setattr(worker, "queue", app)
            with pytest.raises(Stopped):
                await worker.dispatch()

    asyncio.run(run())


def test_enqueue_and_ack_share_real_transaction_and_retry_once(queued_task):
    with pytest.raises(RuntimeError, match="before commit"):
        with connection() as db:
            worker._enqueue(db, queued_task)
            assert db.execute("SELECT count(*) AS n FROM procrastinate_jobs").fetchone()["n"] == 1
            raise RuntimeError("before commit")
    assert snapshot(queued_task) == (False, [])
    for _ in range(2):
        with connection() as db:
            worker._enqueue(db, queued_task)
    queued, jobs = snapshot(queued_task)
    assert queued and jobs == [{"queueing_lock": queued_task["task_id"] + ":1", "args": queued_task}]


def test_dispatch_adopts_legacy_todo_without_replay_with_async_pool_open(queued_task, monkeypatch):
    with connection() as db:
        worker._dispatch_queue.configure_task(
            "lumen.execute", connection=db, queueing_lock=queued_task["task_id"]
        ).defer(task_id=queued_task["task_id"])
    dispatch_once(monkeypatch)
    queued, jobs = snapshot(queued_task)
    assert queued and jobs == [
        {"queueing_lock": queued_task["task_id"], "args": {"task_id": queued_task["task_id"]}}
    ]


def test_old_generation_does_not_block_or_execute_new_generation(queued_task, monkeypatch):
    from server import files, memory_learner, proposals

    with connection() as db:
        worker._dispatch_queue.configure_task(
            "lumen.execute", connection=db, queueing_lock=queued_task["task_id"]
        ).defer(**queued_task)
        db.execute("UPDATE tasks SET generation=2 WHERE id=%s", (queued_task["task_id"],))
    dispatch_once(monkeypatch)
    queued, jobs = snapshot(queued_task)
    assert queued and [j["queueing_lock"] for j in jobs] == [
        queued_task["task_id"],
        queued_task["task_id"] + ":2",
    ]
    published = []

    def artifact(db, task, result, **kwargs):
        published.append(task["generation"])

    monkeypatch.setattr(files, "result_artifact", artifact)
    monkeypatch.setattr(memory_learner, "learn", lambda task: None)
    monkeypatch.setattr(proposals, "finish", lambda task: None)
    for args in (jobs[0]["args"], jobs[1]["args"], jobs[1]["args"]):
        worker.execute(**args)
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (queued_task["task_id"],)).fetchone()["state"]
            == "completed"
        )
    assert published == [2]


@pytest.mark.parametrize("changed", [False, True])
def test_unique_violation_rolls_back_savepoint_and_reconciles_exact_receipt(
    queued_task, monkeypatch, changed
):
    with connection() as db:
        args = {**queued_task, **({"unknown": "keep untouched"} if changed else {})}
        worker._dispatch_queue.configure_task(
            "lumen.execute", connection=db, queueing_lock=queued_task["task_id"] + ":1"
        ).defer(**args)
    original = worker._queue_receipt
    reads = 0

    def raced(db, *args):
        nonlocal reads
        reads += 1
        return None if reads == 1 else original(db, *args)

    monkeypatch.setattr(worker, "_queue_receipt", raced)
    with connection() as db:
        worker._enqueue(db, queued_task)
        assert db.execute("SELECT 1 AS usable").fetchone()["usable"] == 1
    queued, jobs = snapshot(queued_task)
    assert queued is not changed
    assert len(jobs) == 1 and jobs[0]["args"] == args
