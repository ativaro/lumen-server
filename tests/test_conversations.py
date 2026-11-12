from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from test_auth import account
from server.db import connection


def test_conversations_pagination_context_and_continuation_races():
    a, user = account()
    b, foreign = account()
    def create(**extra):
        return a.post(
            "/api/tasks",
            json=dict(prompt="Hello 世界", idempotency_key=str(uuid4()), **extra),
        )

    roots = [create().json() for _ in range(7)]
    first = a.get("/api/conversations").json()
    assert len(first["items"]) == 5 and first["next"]
    second = a.get("/api/conversations", params={"before": first["next"]}).json()
    assert len(second["items"]) == 2 and second["next"] is None
    foreign_list = b.get("/api/conversations")
    assert foreign_list.status_code == 200 and foreign_list.json() == {"items": [], "next": None}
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
            prompt=child["prompt"],
            parent_id=parent,
            idempotency_key=child["idempotency_key"],
        ),
    )
    assert replay.status_code == 200 and replay.json()["id"] == child["id"]


def test_conversations_keep_identity_title_and_separate_histories(monkeypatch, tmp_path):
    import json
    from server.task_execution import execute
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    contexts = {}

    def respond(task, context, check, progress):
        contexts[task["prompt"]] = context
        return json.dumps({"action": "answer", "text": "Answer to " + task["prompt"]})

    monkeypatch.setattr("server.task_execution.respond", respond)
    monkeypatch.setattr("server.native_tools.run", lambda *args: json.loads(respond(*args))["text"])
    client, user = account()
    outsider, _ = account()
    def send(prompt, parent=None):
        response = client.post("/api/tasks", json={
            "prompt": prompt,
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
    listed = client.get("/api/conversations").json()["items"]
    assert {row["conversation_id"]: row["title"] for row in listed} == {a["id"]: "Topic A", b["id"]: "Topic B"}
    assert len(listed) == 2
    assert "Topic A" in contexts["Continue A"] and "Topic B" not in contexts["Continue A"]
    assert "Topic B" in contexts["Continue B"] and "Topic A" not in contexts["Continue B"]
    assert "Topic A" not in contexts["Topic B"]


def test_selected_note_context_identifies_kind_revision_and_reader(monkeypatch, tmp_path):
    from server.task_execution import execute
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    contexts = []
    monkeypatch.setattr('server.native_tools.run', lambda task, context, *args: contexts.append(context) or 'Source received')
    client, _ = account()
    note = client.post('/api/documents', json=dict(title='Selected source', body='Seven modules for Mara', ai_allowed=True)).json()
    job = client.post('/api/tasks', json=dict(prompt='Use the selected source', context_ids=[note['id']], idempotency_key=str(uuid4()))).json()
    execute(job['id'])
    assert client.get('/api/tasks/'+job['id']).json()['state'] == 'completed'
    assert len(contexts) == 1
    assert f"Source-ID: {note['id']}" in contexts[0]
    assert f"Source-kind: note; revision: {note['revision']}; reader: lumen_notes_read" in contexts[0]
    assert note['body'] in contexts[0]
