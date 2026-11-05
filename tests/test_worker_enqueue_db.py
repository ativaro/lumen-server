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


def test_dispatch_allows_async_queue_transaction_to_commit(queued_task, monkeypatch):
    from contextlib import contextmanager
    import psycopg
    from server import routines, device_schedules, document_index, code_block_triggers, photo_previews

    with connection() as db:
        worker._dispatch_queue.configure_task(
            "lumen.execute", connection=db, queueing_lock=queued_task["task_id"] + ":1"
        ).defer(task_id=queued_task["task_id"], generation=1)
    original_connection = worker.connection

    @contextmanager
    def bounded_connection():
        with original_connection() as db:
            db.execute("SET LOCAL lock_timeout='400ms'")
            yield db

    class Stopped(Exception):
        pass

    async def stop(*args):
        raise Stopped()

    monkeypatch.setattr(worker, "connection", bounded_connection)
    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(sleep=stop, to_thread=asyncio.to_thread))
    monkeypatch.setattr(worker, "recover_expired", lambda db: None)
    for module in (routines, device_schedules, code_block_triggers, photo_previews):
        monkeypatch.setattr(module, "tick", lambda: None)
    monkeypatch.setattr(document_index, "enqueue", lambda *args: None)

    async def run():
        async with await psycopg.AsyncConnection.connect(os.environ["LUMEN_DATABASE_URL"]) as locker:
            await locker.execute("SELECT id FROM procrastinate_jobs FOR UPDATE")

            async def commit():
                await asyncio.sleep(0.05)
                await locker.commit()

            release = asyncio.create_task(commit())
            try:
                with pytest.raises(Stopped):
                    await worker.dispatch()
            finally:
                await release

    asyncio.run(run())
    assert snapshot(queued_task)[0] is True


def test_running_observation_does_not_occupy_the_interactive_lane(isolated_database, monkeypatch, tmp_path):
    from test_project_watch import setup_watch, due
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    with connection() as db:
        if not db.execute("SELECT to_regclass('procrastinate_jobs') AS found").fetchone()['found']:
            db.execute(worker.queue.schema_manager.get_schema())
    client,_,_,_,_,routine=setup_watch()
    background=due(routine)[0]
    with connection() as db:
        worker._enqueue(db,{'task_id':background['id'],'generation':background['generation']})
        db.execute("UPDATE tasks SET state='running' WHERE id=%s",(background['id'],))
    chat=client.post('/api/tasks',json={'prompt':'Interactive request','idempotency_key':str(uuid4())}).json()
    with connection() as db:
        pending=db.execute(worker.PENDING_TASKS).fetchall()
        assert str(chat['id']) in {str(row['task_id']) for row in pending}
        worker._enqueue(db,{'task_id':chat['id'],'generation':1})
        jobs=db.execute("SELECT queue_name,args FROM procrastinate_jobs ORDER BY id").fetchall()
        assert [row['queue_name'] for row in jobs]==['observations','default']
