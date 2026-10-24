from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server.jobs import check_limits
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


@pytest.mark.parametrize("counts,user_limit,scope_limit,blocked", [
    ((19, 99), None, None, False),
    ((20, 0), None, None, True),
    ((0, 100), None, None, True),
    ((1, 0), "1", "3", True),
    ((0, 2), "1", "3", False),
    ((2, 0), "3", "1", False),
    ((0, 1), "3", "1", True),
])
def test_actor_and_scope_limits_keep_defaults_and_independent_settings(monkeypatch, counts, user_limit, scope_limit, blocked):
    for name, value in (("LUMEN_USER_PENDING_TASKS", user_limit),
                        ("LUMEN_TASK_SCOPE_PENDING_TASKS", scope_limit)):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
    db = Mock()
    db.execute.return_value.fetchone.side_effect = [{"n": count} for count in (*counts, 0)]
    if blocked:
        with pytest.raises(HTTPException) as error:
            check_limits(db, "actor", "scope")
        assert error.value.status_code == 429
    else:
        check_limits(db, "actor", "scope")
