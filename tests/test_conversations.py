from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from test_auth import account
from server.db import connection


def test_conversations_pagination_context_and_continuation_races():
    a, user = account()
    b, foreign = account()
    workspace = str(user["workspace_id"])

    def create(**extra):
        return a.post(
            "/api/tasks",
            json=dict(workspace_id=workspace, prompt="Hello 世界", idempotency_key=str(uuid4()), **extra),
        )

    roots = [create().json() for _ in range(7)]
    first = a.get("/api/conversations", params={"workspace": workspace}).json()
    assert len(first["items"]) == 5 and first["next"]
    second = a.get("/api/conversations", params={"workspace": workspace, "before": first["next"]}).json()
    assert len(second["items"]) == 2 and second["next"] is None
    assert b.get("/api/conversations", params={"workspace": workspace}).status_code == 403
    parent = roots[0]["id"]
    assert create(parent_id=parent).status_code == 409
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Bonjour 日本語' WHERE id=%s", (parent,))
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: create(parent_id=parent), range(2)))
    assert sorted(r.status_code for r in replies) == [200, 409]
    child = next(r.json() for r in replies if r.status_code == 200)
    assert child["conversation_id"] == parent
    history = a.get("/api/tasks/" + child["id"] + "/history").json()
    assert [r["id"] for r in history] == [parent, child["id"]]
    assert history[0]["result"] == "Bonjour 日本語"
    assert b.get("/api/tasks/" + child["id"] + "/history").status_code == 404
    assert (
        b.post(
            "/api/tasks",
            json=dict(
                workspace_id=str(foreign["workspace_id"]),
                prompt="foreign",
                parent_id=parent,
                idempotency_key=str(uuid4()),
            ),
        ).status_code
        == 404
    )
    replay = a.post(
        "/api/tasks",
        json=dict(
            workspace_id=workspace,
            prompt=child["prompt"],
            parent_id=parent,
            idempotency_key=child["idempotency_key"],
        ),
    )
    assert replay.status_code == 200 and replay.json()["id"] == child["id"]
