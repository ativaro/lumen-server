"""Native outbox dispatch (`lumen-backend worker --once outbox`) against real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from uuid import uuid4

import psycopg
import pytest
from test_auth import account
import native_worker as task_execution
from database import connection
import native_worker
from rust_tool_fixture import drive_tools as drive_tools


@pytest.fixture
def queued_task(isolated_database, drive_tools):
    with connection() as db:
        native_worker.apply_schema(db)
    client, _ = account()
    response = client.post(
        "/api/tasks",
        json={"kind": "assistant", "prompt": "Synthetic queue contract", "idempotency_key": str(uuid4())},
    )
    assert response.status_code == 200, response.text
    return {"task_id": response.json()["id"], "generation": 1}



def snapshot(task):
    with connection() as db:
        queued = db.execute("SELECT queued FROM outbox WHERE task_id=%s", (task["task_id"],)).fetchone()["queued"]
        jobs = db.execute("SELECT queue_name,task_name,queueing_lock,args FROM procrastinate_jobs ORDER BY id").fetchall()
    return queued, jobs


def test_dispatch_enqueues_and_acknowledges_exactly_once(queued_task):
    assert native_worker.dispatch() == 1
    assert native_worker.dispatch() == 0
    queued, jobs = snapshot(queued_task)
    assert queued and jobs == [{"queue_name": "default", "task_name": "lumen.execute",
                                "queueing_lock": queued_task["task_id"] + ":1", "args": queued_task}]


def test_pending_approval_only_blocks_its_own_conversation(isolated_database, drive_tools):
    with connection() as db:
        native_worker.apply_schema(db)
    client, _ = account()

    def create():
        response = client.post('/api/tasks', json={'prompt': 'Independent conversation', 'idempotency_key': str(uuid4())})
        assert response.status_code == 200
        return response.json()['id']

    first = create()
    assert native_worker.dispatch() == 1
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval' WHERE id=%s", (first,))
    independent, same = create(), create()
    with connection() as db:
        db.execute('UPDATE tasks SET conversation_id=%s WHERE id=%s', (first, same))
    assert native_worker.dispatch() == 1
    with connection() as db:
        rows = db.execute('SELECT task_id,queued FROM outbox WHERE task_id=ANY(%s::uuid[])', ([independent, same],)).fetchall()
    assert {str(row['task_id']): row['queued'] for row in rows} == {independent: True, same: False}


def test_parallel_dispatchers_never_enqueue_twice(queued_task):
    # No clock lock in `--once`: row locks and the queueing lock alone keep this exclusive.
    with ThreadPoolExecutor(max_workers=6) as pool:
        counts = list(pool.map(lambda _: native_worker.dispatch(), range(6)))
    queued, jobs = snapshot(queued_task)
    assert queued and len(jobs) == 1 and sum(counts) >= 1


def test_dispatch_adopts_legacy_todo_without_replay(queued_task):
    with connection() as db:
        native_worker.defer(db, "lumen.execute", {"task_id": queued_task["task_id"]},
                            queueing_lock=queued_task["task_id"])
    native_worker.dispatch()
    queued, jobs = snapshot(queued_task)
    assert queued and [(j["queueing_lock"], j["args"]) for j in jobs] == [
        (queued_task["task_id"], {"task_id": queued_task["task_id"]})]


def test_old_generation_does_not_block_or_execute_new_generation(queued_task, monkeypatch):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # The structured decision route: the model is mocked.
    monkeypatch.setattr("native_worker.respond", lambda *args: '{"action":"answer","text":"Antwort"}')
    with connection() as db:
        native_worker.defer(db, "lumen.execute", queued_task, queueing_lock=queued_task["task_id"])
        db.execute("UPDATE tasks SET generation=2 WHERE id=%s", (queued_task["task_id"],))
    native_worker.dispatch()
    queued, jobs = snapshot(queued_task)
    assert queued and [j["queueing_lock"] for j in jobs] == [queued_task["task_id"], queued_task["task_id"] + ":2"]
    states = []
    for args in (jobs[0]["args"], jobs[1]["args"], jobs[1]["args"]):
        task_execution.execute(**args)
        with connection() as db:
            states.append(db.execute("SELECT state FROM tasks WHERE id=%s", (queued_task["task_id"],)).fetchone()["state"])
    # The superseded generation leaves the task alone; the current one publishes exactly once.
    assert states == ["queued", "completed", "completed"]
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='task.completed' AND payload->>'id'=%s",
                          (queued_task["task_id"],)).fetchone()["n"] == 1


@pytest.mark.parametrize("args", [{"unknown": "keep untouched"}, {"generation": True}, {"generation": 1.0}])
def test_unknown_or_ambiguous_receipt_is_not_adopted_or_overwritten(queued_task, args):
    payload = {**queued_task, **args}
    with connection() as db:
        native_worker.defer(db, "lumen.execute", payload, queueing_lock=queued_task["task_id"] + ":1")
    native_worker.dispatch()
    queued, jobs = snapshot(queued_task)
    assert queued is False and len(jobs) == 1 and jobs[0]["args"] == payload


def test_dispatch_waits_for_a_locked_queue_row_and_then_commits(queued_task):
    with connection() as db:
        native_worker.defer(db, "lumen.execute", queued_task, queueing_lock=queued_task["task_id"] + ":1")
    locked, release = threading.Event(), threading.Event()

    def hold():
        with psycopg.connect(native_worker.environment()["LUMEN_DATABASE_URL"]) as locker:
            locker.execute("SELECT id FROM procrastinate_jobs FOR UPDATE")
            locked.set()
            release.wait(5)
            time.sleep(0.3)

    holder = threading.Thread(target=hold)
    holder.start()
    assert locked.wait(5)
    release.set()
    native_worker.dispatch()
    holder.join()
    assert snapshot(queued_task)[0] is True


def test_running_observation_does_not_occupy_the_interactive_lane(isolated_database, drive_tools, monkeypatch, tmp_path):
    from test_project_watch import setup_watch, due
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    with connection() as db:
        native_worker.apply_schema(db)
    client, _, _, _, _, routine = setup_watch()
    background = due(routine)[0]
    native_worker.dispatch()
    with connection() as db:
        db.execute("UPDATE tasks SET state='running' WHERE id=%s", (background['id'],))
    chat = client.post('/api/tasks', json={'prompt': 'Interactive request', 'idempotency_key': str(uuid4())}).json()
    native_worker.dispatch()
    with connection() as db:
        jobs = db.execute("SELECT queue_name,args->>'task_id' AS task FROM procrastinate_jobs WHERE task_name='lumen.execute' ORDER BY id").fetchall()
    assert [row['queue_name'] for row in jobs] == ['observations', 'default']
    assert jobs[1]['task'] == str(chat['id'])
