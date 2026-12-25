"""Native outbox dispatch (`lumen-backend worker --once outbox`) against real PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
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


def test_a_task_whose_job_ended_without_beginning_it_is_handed_over_again(queued_task):
    """A worker that gets no database at that moment ends the job as failed; the task must not wait for it for good."""
    assert native_worker.dispatch() == 1
    with connection() as db:
        db.execute("UPDATE tasks SET updated=now()-interval '2 minutes'")
        native_worker.recover_expired(db)
    assert native_worker.dispatch() == 0  # its job still waits
    with connection() as db:
        db.execute("UPDATE procrastinate_jobs SET status='failed'")
        native_worker.recover_expired(db)
    assert native_worker.dispatch() == 1
    assert [job["queueing_lock"] for job in snapshot(queued_task)[1]] == [queued_task["task_id"] + ":1"] * 2
    with connection() as db:
        db.execute("UPDATE procrastinate_jobs SET status='failed'")
        native_worker.recover_expired(db)
    assert native_worker.dispatch() == 0  # not again within the same minute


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
    monkeypatch.setattr("native_worker.respond", lambda *args: 'Antwort')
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


def test_a_second_task_for_the_speech_model_waits_under_its_lock(isolated_database, drive_tools):
    """One recognition and one synthesis at a time: with several jobs at once the next one stays queued instead of
    failing beside the first, and every other task passes it. A project output that is spoken at its end is a synthesis."""
    with connection() as db:
        native_worker.apply_schema(db)
    client, user = account()
    with connection(user["id"]) as db:
        project = db.execute("INSERT INTO project_collections(id,owner_id,title,notes) VALUES(%s,%s,'Spoken','') RETURNING id,revision",
                             (uuid4(), user["id"])).fetchone()
    tasks = []
    asked = (("transcription", None), ("transcription", None), ("assistant", "podcast"), ("speech", None), ("assistant", "audio"),
             ("assistant", "video"), ("assistant", "debate_audio"), ("assistant", "report"), ("assistant", None))
    for kind, output in asked:
        response = client.post("/api/tasks", json={"prompt": "Synthetic queue contract", "idempotency_key": str(uuid4())})
        assert response.status_code == 200, response.text
        tasks.append(response.json()["id"])
        with connection() as db:
            db.execute("UPDATE tasks SET kind=%s WHERE id=%s", (kind, tasks[-1]))
        if output:
            with connection(user["id"]) as db:
                db.execute("INSERT INTO project_chat_contexts(task_id,project_id,project_revision,metadata,sources) "
                           "VALUES(%s,%s,%s,jsonb_build_object('format',%s::text),'[]')",
                           (tasks[-1], project["id"], project["revision"], output))
    assert native_worker.dispatch() == len(asked)
    claimed = []
    with connection() as db:
        worker = db.execute("INSERT INTO procrastinate_workers DEFAULT VALUES RETURNING id").fetchone()["id"]
        while job := db.execute("SELECT args->>'task_id' AS task FROM procrastinate_fetch_job_v2(ARRAY['default']::varchar[], %s)",
                                (worker,)).fetchone():
            if not job["task"]:
                break
            claimed.append(job["task"])
    # The first recognition, the first synthesis (the podcast) and the two runs that speak nothing.
    assert claimed == [tasks[0], tasks[2], tasks[7], tasks[8]]


def test_only_an_edit_that_loads_a_model_waits_for_the_one_before_it(isolated_database, drive_tools):
    """Cutout, upscale and restore share one lock on the whole server. Turn, crop, colours and the mask brush load no
    model: they run beside a long upscale."""
    with connection() as db:
        native_worker.apply_schema(db)
    client, _ = account()
    tasks = []
    asked = ("upscale", "cutout", "mask", "restore", None)
    for operation in asked:
        response = client.post("/api/tasks", json={"prompt": "Synthetic queue contract", "idempotency_key": str(uuid4())})
        assert response.status_code == 200, response.text
        tasks.append(response.json()["id"])
        recipe = {"operation": operation} if operation else {"rotation": 1}
        with connection() as db:
            db.execute("UPDATE tasks SET kind='photo_edit', photo_recipe=%s WHERE id=%s", (Jsonb(recipe), tasks[-1]))
    assert native_worker.dispatch() == len(asked)
    claimed = []
    with connection() as db:
        worker = db.execute("INSERT INTO procrastinate_workers DEFAULT VALUES RETURNING id").fetchone()["id"]
        while job := db.execute("SELECT args->>'task_id' AS task FROM procrastinate_fetch_job_v2(ARRAY['default']::varchar[], %s)",
                                (worker,)).fetchone():
            if not job["task"]:
                break
            claimed.append(job["task"])
    # The upscale, then the mask and the turn; cutout and restore wait their turn.
    assert claimed == [tasks[0], tasks[2], tasks[4]]


def test_one_persons_backlog_does_not_stand_before_another(isolated_database, drive_tools):
    """Her second run waits behind everybody's first, although all of hers were asked first."""
    with connection() as db:
        native_worker.apply_schema(db)
    a, _ = account()
    b, _ = account()

    def ask(client):
        response = client.post("/api/tasks", json={"prompt": "Synthetic queue contract", "idempotency_key": str(uuid4())})
        assert response.status_code == 200, response.text
        return response.json()["id"]

    hers = [ask(a) for _ in range(4)]
    assert native_worker.dispatch() == 4
    theirs = [ask(b) for _ in range(2)]
    assert native_worker.dispatch() == 2
    claimed = []
    with connection() as db:
        worker = db.execute("INSERT INTO procrastinate_workers DEFAULT VALUES RETURNING id").fetchone()["id"]
        while job := db.execute("SELECT args->>'task_id' AS task FROM procrastinate_fetch_job_v2(ARRAY['default']::varchar[], %s)",
                                (worker,)).fetchone():
            if not job["task"]:
                break
            claimed.append(job["task"])
    assert claimed == [hers[0], theirs[0], hers[1], theirs[1], hers[2], hers[3]]
