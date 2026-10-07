from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from test_auth import account


def test_pending_quota_is_atomic_replay_does_not_cost_and_users_are_independent(monkeypatch):
    monkeypatch.setenv("LUMEN_USER_PENDING_TASKS", "2")
    a, user = account()
    b, other = account()

    def submit(i):
        return a.post(
            "/api/tasks",
            json=dict(workspace_id=str(user["workspace_id"]), prompt="Quota test", idempotency_key=str(i)),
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
                workspace_id=str(other["workspace_id"]), prompt="Other user", idempotency_key=str(uuid4())
            ),
        ).status_code
        == 200
    )
    assert a.post("/api/tasks/" + saved["id"] + "/cancel", json={}).status_code == 200
    assert submit(5).status_code == 200
