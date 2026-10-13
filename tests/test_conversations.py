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


def test_conversations_keep_identity_title_and_separate_histories(monkeypatch, tmp_path):
    import json
    from server.worker import execute

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    contexts = {}

    def respond(task, context, check, progress):
        contexts[task["prompt"]] = context
        return json.dumps({"action": "answer", "text": "Answer to " + task["prompt"]})

    monkeypatch.setattr("server.worker.respond", respond)
    client, user = account()
    outsider, _ = account()
    workspace = str(user["workspace_id"])

    def send(prompt, parent=None):
        response = client.post("/api/tasks", json={
            "workspace_id": workspace, "prompt": prompt,
            "idempotency_key": str(uuid4()), **({"parent_id": parent} if parent else {}),
        })
        assert response.status_code == 200
        task = response.json()
        execute(task["id"])
        assert client.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
        return task

    a = send("Topic A")
    b = send("Topic B")
    reply_a = send("Continue A", a["id"])
    reply_b = send("Continue B", b["id"])
    for root, reply in [(a, reply_a), (b, reply_b)]:
        response = client.get("/api/conversations/" + root["conversation_id"])
        assert response.status_code == 200
        latest = response.json()
        assert latest["id"] == reply["id"]
        assert latest["conversation_id"] == root["conversation_id"]
        assert latest["conversation_title"] == root["title"]
        history = client.get("/api/tasks/" + latest["id"] + "/history").json()
        assert [turn["prompt"] for turn in history] == [root["prompt"], reply["prompt"]]
        assert outsider.get("/api/conversations/" + root["conversation_id"]).status_code == 404
    listed = client.get("/api/conversations", params={"workspace": workspace}).json()["items"]
    assert {row["conversation_id"]: row["title"] for row in listed} == {a["id"]: "Topic A", b["id"]: "Topic B"}
    assert len(listed) == 2
    assert "Topic A" in contexts["Continue A"] and "Topic B" not in contexts["Continue A"]
    assert "Topic B" in contexts["Continue B"] and "Topic A" not in contexts["Continue B"]
    assert "Topic A" not in contexts["Topic B"]
