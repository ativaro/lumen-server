"""A task that cannot start ends, after a few tries, with a sentence its person reads and „Erneut versuchen“; an engine
that was too slow to start gets such a second try. One count for both (`worker::clock::recover`)."""
from uuid import uuid4

from database import connection
import native_worker
from test_auth import account
from test_rust_api import rust_server as rust_server

NEVER = "Der Auftrag ließ sich auch nach mehreren Versuchen nicht starten. Bitte erneut versuchen."
SLOW = "Die Modell-Engine ist nicht rechtzeitig gestartet. Bitte erneut versuchen."


def task():
    client, _ = account()
    response = client.post("/api/tasks", json=dict(prompt="Synthetic start", idempotency_key=str(uuid4())))
    assert response.status_code == 200, response.text
    return client, response.json()["id"]


def row(identity):
    with connection() as db:
        return db.execute("""SELECT t.state,t.error,t.generation,o.queued,(SELECT count(*) FROM procrastinate_jobs j
            WHERE j.args->>'task_id'=t.id::text) AS jobs FROM tasks t JOIN outbox o ON o.task_id=t.id
            WHERE t.id=%s""", (identity,)).fetchone()


def a_minute_later(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET updated=now()-interval '2 minutes' WHERE id=%s", (identity,))
    native_worker.step("recover")
    native_worker.step("outbox")


def test_a_task_that_is_not_the_servers_to_start_stays_as_it_is(isolated_database, rust_server):
    _, identity = task()
    native_worker.step("outbox")
    with connection() as db:
        db.execute("UPDATE procrastinate_jobs SET status='failed' WHERE args->>'task_id'=%s", (identity,))
        db.execute("UPDATE tasks SET target='desktop' WHERE id=%s", (identity,))
    for _ in range(3):
        a_minute_later(identity)
    assert (row(identity)["state"], row(identity)["jobs"]) == ("queued", 1)


def test_a_task_that_never_starts_ends_with_a_reason_and_can_be_tried_again(isolated_database, rust_server):
    client, identity = task()
    native_worker.step("outbox")
    for attempt in (1, 2, 3):
        assert row(identity) == dict(state="queued", error="", generation=1, queued=True, jobs=attempt)
        with connection() as db:
            # The job is over without having begun the run, as without a database at that moment.
            db.execute("UPDATE procrastinate_jobs SET status='failed' WHERE args->>'task_id'=%s", (identity,))
        a_minute_later(identity)
    over = row(identity)
    assert (over["state"], over["error"], over["jobs"]) == ("failed", NEVER, 3), over
    a_minute_later(identity)
    assert row(identity)["jobs"] == 3
    shown = client.get("/api/tasks/" + identity).json()
    assert shown["state"] == "failed" and shown["error"] == NEVER
    with connection() as db:
        notice = db.execute("SELECT body FROM notifications WHERE origin->>'id'=%s", (identity,)).fetchone()
    assert notice and notice["body"] == NEVER
    again = client.post(f"/api/tasks/{identity}/rerun", json=dict(revision=shown["revision"], request_id=str(uuid4())))
    assert again.status_code == 200, again.text


def slow(times):
    """A model engine that is not up in time for the first `times` starts."""
    starts = []

    def respond(*_):
        starts.append(1)
        if len(starts) <= times:
            raise RuntimeError(SLOW)
        return "Synthetic answer"

    return starts, respond


def test_a_slow_engine_start_gets_a_second_try(isolated_database, rust_server, monkeypatch):
    client, identity = task()
    starts, respond = slow(1)
    monkeypatch.setattr(native_worker, "respond", respond)
    native_worker.step("outbox")
    native_worker.step("drain:default")
    assert (row(identity)["state"], row(identity)["error"]) == ("queued", "")
    a_minute_later(identity)
    native_worker.step("drain:default")
    assert (row(identity)["state"], len(starts)) == ("completed", 2)


def test_an_engine_that_stays_slow_is_counted_like_any_other_failed_start(isolated_database, rust_server, monkeypatch):
    client, identity = task()
    starts, respond = slow(99)
    monkeypatch.setattr(native_worker, "respond", respond)
    native_worker.step("outbox")
    for _ in range(3):
        native_worker.step("drain:default")
        a_minute_later(identity)
    over = row(identity)
    assert (over["state"], over["error"], over["jobs"], len(starts)) == ("failed", NEVER, 3, 3), over
