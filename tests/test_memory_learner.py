from concurrent.futures import ThreadPoolExecutor
import json
import time
from uuid import uuid4
from test_auth import account
from database import connection
import native_worker
from native_worker import learn
from test_native_tools import rpc


def submit(task, items):
    native=task['_native']
    listing=rpc(native,'tools/list').json()['result']['tools']
    assert {t['name'] for t in listing}=={'lumen_memory_learning_context','lumen_memory_learn'}
    result=rpc(native,'tools/call',dict(name='lumen_memory_learning_context',arguments={}),2).json()['result']
    assert not result.get('isError'),result
    result=rpc(native,'tools/call',dict(name='lumen_memory_learn',arguments=dict(memories=[dict(path='',correction=False,**item) if 'path' not in item else item for item in items])),3).json()['result']
    if result.get('isError'):raise ValueError('Learning rejected')
    return 'Tool submission completed'



def completed(client, user, prompt):
    response = client.post(
        "/api/tasks",
        json=dict(
            kind="assistant",
            prompt=prompt,
            idempotency_key=str(uuid4()),
        ),
    )
    assert response.status_code == 200, response.text
    with connection() as db:
        return db.execute(
            "UPDATE tasks SET state='completed',result='Synthetic answer' WHERE id=%s RETURNING *",
            (response.json()["id"],),
        ).fetchone()


def test_personal_learning_review_automatic_correction_and_consent(monkeypatch):
    client, user = account()
    item = dict(title="回答", text="短く答える。", evidence="短く", kind="preference", scope="global")
    calls = []

    def respond(task, context, check):
        check()
        calls.append(task)
        assert task["_memory_learning"] and task["_native"]["learning"]
        return submit(task,[item])

    monkeypatch.setattr(native_worker, "respond", respond)
    task = completed(client, user, "短く")
    learn(task)
    assert not calls
    settings = client.get("/api/memory/preferences").json()
    settings = client.put("/api/memory/preferences", json=dict(settings, enabled=True, learn=True)).json()
    learn(task)
    learn(task)
    assert len(calls) == 1
    proposals = client.get("/api/tasks/" + str(task["id"]) + "/proposals").json()
    assert len(proposals) == 1
    status = client.get("/api/memory/learning-status").json()
    assert status["pending"] == 1 and status["saved"] == 0 and status["task_id"] == str(task["id"])
    assert (
        client.get("/api/documents", params=dict(kind="memory")).json()
        == []
    )
    saved = client.post("/api/proposals/" + proposals[0]["id"] + "/approve", json={}).json()
    assert saved["memory_meta"]["automatic"] and saved["memory_meta"]["evidence"] == "短く"
    settings = client.put("/api/memory/preferences", json=dict(settings, automatic=True)).json()
    item.update(path=saved["id"], text="少し詳しく答える。", evidence="詳しく", correction=True)
    learn(completed(client, user, "詳しく"))
    updated = client.get("/api/documents/" + saved["id"]).json()
    assert updated["revision"] == 2 and updated["body"] == item["text"]
    assert updated["memory_meta"]["correction"]
    status = client.get("/api/memory/learning-status").json()
    assert status["saved"] == 1 and status["pending"] == 0
    client.patch(
        "/api/documents/" + saved["id"],
        json=dict(title=updated["title"], body="Manual decision", revision=2, confirmed=True),
    ).raise_for_status()
    learn(completed(client, user, "詳しく"))
    assert client.get("/api/documents/" + saved["id"]).json()["body"] == "Manual decision"

    def revoke(task, context, check):
        client.put("/api/memory/preferences", json=dict(settings, learn=False)).raise_for_status()
        return json.dumps(dict(memories=[dict(item, path="", title="Different")]))

    monkeypatch.setattr(native_worker, "respond", revoke)
    task = completed(client, user, "詳しく")
    learn(task)
    assert client.get("/api/tasks/" + str(task["id"]) + "/proposals").json() == []
    with connection() as db:
        assert (
            db.execute("SELECT memory_learning FROM tasks WHERE id=%s", (task["id"],)).fetchone()[
                "memory_learning"
            ]
            == "failed"
        )


def test_forgetting_removes_proposal_copies_and_blocks_automatic_relearning(monkeypatch):
    client, user = account()
    settings = client.get("/api/memory/preferences").json()
    client.put(
        "/api/memory/preferences", json=dict(settings, enabled=True, learn=True, automatic=True)
    ).raise_for_status()
    item = dict(
        title="ONLY_SYNTHETIC_TITLE", text="ONLY_SYNTHETIC_BODY", evidence="记住", kind="fact", scope="global"
    )
    monkeypatch.setattr(native_worker, "respond", lambda task,*args: submit(task,[item]))
    first = completed(client, user, "记住")
    learn(first)
    rows = client.get(
        "/api/documents", params=dict(kind="memory")
    ).json()
    assert len(rows) == 1
    client.delete(
        "/api/documents/" + rows[0]["id"], params=dict(revision=rows[0]["revision"])
    ).raise_for_status()
    history = client.get("/api/tasks/" + str(first["id"]) + "/proposals").json()
    assert history[0]["body"] == history[0]["title"] == "" and history[0]["before"] == {}
    learn(completed(client, user, "记住"))
    assert (
        client.get("/api/documents", params=dict(kind="memory")).json()
        == []
    )
    assert client.get("/api/memory/learning-status").json()["state"] == "completed"
    assert client.get("/api/memory/learning-status").json()["saved"] == 0


def test_empty_learning_is_distinct_from_malformed_model_output(monkeypatch):
    client, user = account()
    settings = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json=dict(settings, enabled=True, learn=True)).raise_for_status()
    for raw, expected in [('{}', 'failed'), ('{"memories":null}', 'failed'), ('{"memories":[]}', 'completed')]:
        monkeypatch.setattr(native_worker, "respond", lambda task,*args: submit(task,[]) if raw=='{\"memories\":[]}' else raw)
        learn(completed(client, user, "Synthetic message"))
        status = client.get("/api/memory/learning-status").json()
        assert status["state"] == expected and status["saved"] == status["pending"] == 0


def test_learning_trace_preserves_the_foreground_trace(monkeypatch):
    client, user = account()
    settings = client.get('/api/memory/preferences').json()
    client.put('/api/memory/preferences', json=dict(settings, enabled=True, learn=True)).raise_for_status()
    task = completed(client, user, 'Synthetic preference')
    with connection() as db:
        db.execute("""UPDATE tasks SET engine_trace='{"model":"foreground-model"}' WHERE id=%s""", (task['id'],))

    def respond(task, context, check):
        task['_trace']([{'info': {'role': 'assistant', 'tokens': {'input': 1}}, 'parts': [{'type': 'text', 'text': 'private'}]}], 'learning-model')
        return submit(task, [])

    monkeypatch.setattr(native_worker, 'respond', respond)
    learn(task)
    with connection() as db:
        row = db.execute('SELECT engine_trace,memory_learning FROM tasks WHERE id=%s', (task['id'],)).fetchone()
    trace = row['engine_trace']
    assert row['memory_learning'] == 'completed' and trace['model'] == 'foreground-model'
    assert trace['learning']['model'] == 'learning-model' and trace['learning']['usage'] == [{'input': 1}]
    assert 'activity' not in trace['learning'] and 'private' not in json.dumps(trace)


def test_two_learning_passes_of_one_person_take_turns(monkeypatch):
    client, user = account()
    settings = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json=dict(settings, enabled=True, learn=True, automatic=True)).raise_for_status()
    first, second = completed(client, user, "短く"), completed(client, user, "詳しく")
    item = dict(title="回答", text="短く答える。", evidence="短く", kind="preference", scope="global")
    asked, existing, later = [], [], []

    def call(task, name, arguments, number):
        result = rpc(task["_native"], "tools/call", dict(name=name, arguments=arguments), number).json()["result"]
        assert not result.get("isError"), result
        return result

    with ThreadPoolExecutor(1) as other:
        def respond(task, context, check):
            asked.append(task["id"])
            if task["id"] == first["id"]:
                later.append(other.submit(learn, second))
                # Long enough for the second pass to start and ask its model, if nothing held it back.
                time.sleep(8)
                assert asked == [first["id"]]
                return submit(task, [item])
            existing.append(call(task, "lumen_memory_learning_context", {}, 2)["content"][0]["text"])
            call(task, "lumen_memory_learn", dict(memories=[]), 3)
            return "Tool submission completed"

        monkeypatch.setattr(native_worker, "respond", respond)
        learn(first)
        later[0].result(timeout=120)
    # The second pass reads what the first one saved, and both learn.
    assert asked == [first["id"], second["id"]] and item["text"] in existing[0]
    with connection() as db:
        states = db.execute("SELECT memory_learning FROM tasks WHERE id=ANY(%s)", ([first["id"], second["id"]],)).fetchall()
    assert [row["memory_learning"] for row in states] == ["completed", "completed"]
