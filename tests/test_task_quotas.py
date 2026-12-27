from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from uuid import uuid4
import pytest
from fastapi import HTTPException
from database import connection
from test_auth import account


def test_pending_quota_is_atomic_replay_does_not_cost_and_users_are_independent(monkeypatch):
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "2")
    a, user = account()
    b, other = account()

    def submit(i):
        return a.post(
            "/api/tasks",
            json=dict(prompt="Quota test", idempotency_key=str(i)),
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(submit, range(4)))
    assert sorted(r.status_code for r in results) == [200, 200, 429, 429]
    saved = next(r.json() for r in results if r.status_code == 200)
    assert submit(saved["idempotency_key"]).status_code == 200
    assert (
        b.post(
            "/api/tasks",
            json=dict(
                prompt="Other user", idempotency_key=str(uuid4())
            ),
        ).status_code
        == 200
    )
    assert a.post("/api/tasks/" + saved["id"] + "/cancel", json={}).status_code == 200
    assert submit(5).status_code == 200




def test_what_waits_for_the_person_takes_no_place(monkeypatch):
    """A card she has not answered and a task that waits for her computer block nothing; what runs or is queued does."""
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "2")
    monkeypatch.setenv("LUMEN_TASK_SCOPE_PENDING_TASKS", "2")
    client, _ = account()
    submit = lambda: client.post("/api/tasks", json=dict(prompt="Quota test", idempotency_key=str(uuid4())))

    def stand(state, task):
        with connection() as db:
            db.execute("UPDATE tasks SET state=%s WHERE id=%s", (state, task["id"]))

    first, second = submit().json(), submit().json()
    assert submit().status_code == 429
    stand("waiting_approval", first)
    stand("waiting_device", second)
    third, fourth = submit(), submit()
    assert (third.status_code, fourth.status_code) == (200, 200), (third.text, fourth.text)
    assert submit().status_code == 429


def test_the_hourly_limit_still_ends_a_loop_of_waiting_tasks(monkeypatch):
    monkeypatch.setenv("LUMEN_USER_TASKS_PER_HOUR", "3")
    client, _ = account()
    answers = []
    for number in range(4):
        answers.append(client.post("/api/tasks", json=dict(prompt="Loop", idempotency_key=str(number))))
        if answers[-1].status_code == 200:
            with connection() as db:
                db.execute("UPDATE tasks SET state='waiting_approval' WHERE id=%s", (answers[-1].json()["id"],))
    assert [a.status_code for a in answers] == [200, 200, 200, 429]
