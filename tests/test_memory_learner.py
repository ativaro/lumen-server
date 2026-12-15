import json
from uuid import uuid4
import pytest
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


@pytest.mark.parametrize("stored", [False, True])
def test_legacy_learning_switch_is_always_off_and_never_overwrites_the_stored_value(stored):
    client, user = account()
    url = "/api/memory/preferences"
    with connection() as db:
        db.execute("INSERT INTO memory_preferences(user_id,automatic) VALUES(%s,%s)", (user["id"], stored))
    current = client.get(url).json()
    assert current["automatic"] is False
    for legacy in ({"automatic": not stored}, {}, {"automatic": stored}):
        request = dict(enabled=True, learn=True, solutions=False, revision=current["revision"], **legacy)
        response = client.put(url, json=request)
        response.raise_for_status()
        current = response.json()
        assert current == dict(request, automatic=False, revision=request["revision"] + 1)
        assert client.get(url).json() == current
        assert client.put(url, json=request).status_code == 409
        with connection() as db:
            assert db.execute("SELECT automatic FROM memory_preferences WHERE user_id=%s",
                              (user["id"],)).fetchone()["automatic"] is stored
    for invalid in ({"automatic": None}, {"automatic": "false"}, {"unknown": True}):
        assert client.put(url, json=dict(current, **invalid)).status_code == 422


def test_new_client_can_enable_learning_without_legacy_switch():
    client, _ = account()
    response = client.put("/api/memory/preferences", json=dict(enabled=True, learn=True, solutions=True, revision=0))
    response.raise_for_status()
    assert response.json() == dict(enabled=True, learn=True, solutions=True, automatic=False, revision=1)


def test_personal_learning_review_correction_and_consent(monkeypatch):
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
    settings = client.put("/api/memory/preferences", json=dict(settings, automatic=True)).json()
    assert client.get("/api/memory/review").json()["proposals"][0]["id"] == proposals[0]["id"]
    saved = client.post("/api/proposals/" + proposals[0]["id"] + "/approve", json={}).json()
    assert saved["memory_meta"]["automatic"] and saved["memory_meta"]["evidence"] == "短く"
    item.update(path=saved["id"], text="少し詳しく答える。", evidence="詳しく", correction=True)
    with connection() as db:
        db.execute("UPDATE memory_preferences SET automatic=true WHERE user_id=%s", (user["id"],))
    for allow in (False, True):
        learn(completed(client, user, "詳しく"))
        status = client.get("/api/memory/learning-status").json()
        assert status["saved"] == 0 and status["pending"] == 1
        assert client.get("/api/documents/" + saved["id"]).json()["body"] == saved["body"]
        proposal, = client.get("/api/memory/review").json()["proposals"]
        assert proposal["document_id"] == saved["id"] and proposal["body"] == item["text"]
        path = "/api/proposals/" + proposal["id"]
        if allow:
            client.post(path + "/approve", json={}).raise_for_status()
        else:
            client.delete(path).raise_for_status()
            assert client.get("/api/documents/" + saved["id"]).json()["revision"] == 1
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
    proposal, = client.get("/api/memory/review").json()["proposals"]
    client.post("/api/proposals/" + proposal["id"] + "/approve", json={}).raise_for_status()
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
    assert client.get("/api/memory/review").json()["waiting"] == 0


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


def test_a_learning_pass_has_its_five_minutes_from_its_start_not_from_the_answer(monkeypatch):
    client, user = account()
    settings = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json=dict(settings, enabled=True, learn=True)).raise_for_status()
    task = completed(client, user, "短く")
    with connection() as db:  # The answer is old when its pass starts: it waited its turn.
        db.execute("UPDATE tasks SET updated=now()-interval '10 minutes' WHERE id=%s", (task["id"],))
    seen = []

    def learning():
        with connection() as db:
            return db.execute("SELECT memory_learning FROM tasks WHERE id=%s", (task["id"],)).fetchone()["memory_learning"]

    def respond(asked, context, check):
        native_worker.recover_expired()  # The clock's round while the model works.
        seen.append(learning())
        return submit(asked, [])

    monkeypatch.setattr(native_worker, "respond", respond)
    learn(task)
    assert seen == ["running"] and learning() == "completed"
