"""Native `lumen.execute` body (`rust/src/taskexec.rs`): claim, live guards, context, settlement.

The model is scripted through the debug engine seam (`native_worker.respond`); everything else is
the real worker step against the test database.
"""
from uuid import uuid4

import pytest

import native_worker
from server.db import connection
from test_auth import account


def submit(client, prompt="Synthetic question", *, kind="assistant", tools=False, **fields):
    response = client.post("/api/tasks", json=dict(kind=kind, prompt=prompt, idempotency_key=str(uuid4()), **fields))
    assert response.status_code == 200, response.text
    identity = response.json()["id"]
    if not tools:
        with connection() as db:
            db.execute("UPDATE tasks SET tools_enabled=false WHERE id=%s", (identity,))
    return identity


def run(identity):
    assert native_worker.step(f"execute:{identity}:1") == {"ran": "native"}
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def note(client, title, body, **fields):
    response = client.post("/api/documents", json=dict(kind="note", title=title, body=body, **fields))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def chat(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = []

    def respond(task, context, check, progress):
        check()
        seen.append((task, context))
        progress("Teil")
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    return client, user, seen


def test_answer_is_published_with_its_result_file_and_events(chat):
    client, user, seen = chat
    source = note(client, "Plan", "Synthetic source body", ai_allowed=True)
    identity = submit(client, context_ids=[source["id"]])
    task = run(identity)
    assert task["state"] == "completed" and task["result"] == "Synthetic answer" and task["artifact_id"]
    (_, context), = seen
    assert context == (f"\n\nSource-ID: {source['id']}\nSource-kind: note; revision: 1; "
                       "reader: lumen_notes_read\nPlan\nSynthetic source body")
    assert task["context_sources"] == [{"id": source["id"], "revision": 1}]
    with connection() as db:
        kinds = [row["kind"] for row in db.execute(
            "SELECT kind FROM events WHERE payload->>'id'=%s ORDER BY id", (identity,)).fetchall()]
        file = db.execute("SELECT purpose,name,size FROM files WHERE id=%s", (task["artifact_id"],)).fetchone()
    assert kinds[-1] == "task.completed" and kinds.count("task.changed") >= 2
    assert file == dict(purpose="task_result", name=f"Lumen-Bericht-{identity}.md", size=len("Synthetic answer"))
    # A redelivered job finds nothing to claim.
    assert run(identity)["revision"] == task["revision"]


def test_followup_quotes_the_earlier_turn_and_rechecks_its_source(chat):
    client, user, seen = chat
    source = note(client, "Plan", "First body", ai_allowed=True)
    first = submit(client, "Erste Frage", context_ids=[source["id"]])
    assert run(first)["state"] == "completed"
    second = submit(client, "Zweite Frage", parent_id=first)
    task = run(second)
    assert task["state"] == "completed"
    context = seen[-1][1]
    assert f"Turn {first}; state=completed\nUser: Erste Frage\nAssistant: Synthetic answer" in context
    assert "Source-ID: " + source["id"] in context
    # The inherited note is locked for Lumen: the next turn stops with the fixed source text.
    client.patch("/api/documents/" + source["id"], json=dict(title="Plan", body="First body", revision=1, ai_allowed=False)).raise_for_status()
    third = submit(client, "Dritte Frage", parent_id=second)
    task = run(third)
    assert task["state"] == "failed" and len(seen) == 2
    with connection() as db:
        notice = db.execute("SELECT title,body,kind,attention FROM notifications WHERE task_id=%s", (third,)).fetchone()
    assert notice["title"] == "Lumen konnte den Auftrag nicht abschließen" and notice["kind"] == "problem"
    assert notice["body"] == task["error"] and notice["attention"]


def test_shown_and_hidden_failures(monkeypatch, isolated_database, rust_server):
    client, user = account()

    def shown(task, context, check):
        raise RuntimeError("Modellanbieter: APIError. Anbindung oder Kontingent in Einstellungen prüfen.")

    monkeypatch.setattr(native_worker, "respond", shown)
    task = run(submit(client))
    assert task["state"] == "failed" and task["error"].startswith("Modellanbieter: APIError.")

    def hidden(task, context, check):
        raise OSError("secret provider body")

    monkeypatch.setattr(native_worker, "respond", hidden)
    task = run(submit(client))
    assert task["state"] == "failed" and task["error"] == "Verarbeitung fehlgeschlagen. Bitte erneut versuchen."


def test_cancel_during_the_model_run_is_not_overwritten(monkeypatch, isolated_database, rust_server):
    client, user = account()
    stopped = []

    def respond(task, context, check):
        client.post(f"/api/tasks/{task['id']}/cancel").raise_for_status()
        with pytest.raises(RuntimeError, match="Auftrag abgebrochen oder Berechtigung entzogen."):
            check()
        stopped.append(True)
        return "Late answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    task = run(submit(client))
    assert stopped and task["state"] == "cancelled" and task["result"] != "Late answer" and not task["artifact_id"]


def test_pause_request_settles_after_the_body(monkeypatch, isolated_database, rust_server):
    client, user = account()

    def respond(task, context, check):
        with connection() as db:
            db.execute("UPDATE tasks SET state='pause_requested' WHERE id=%s", (task["id"],))
        return "Answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    assert run(submit(client))["state"] == "paused"


def test_summary_and_backup_overview_need_no_model(monkeypatch, isolated_database, rust_server):
    client, user = account()

    def never(*args):
        raise AssertionError("A model was called")

    monkeypatch.setattr(native_worker, "respond", never)
    note(client, "Einkauf", "Milch", ai_allowed=True)
    note(client, "Privat", "Geheim", ai_allowed=False)
    task = run(submit(client, "Übersicht", kind="summary"))
    assert task["state"] == "completed" and task["result"] == "Notizübersicht\n\n• Einkauf\nMilch"
    task = run(submit(client, "Sicherungen", kind="backup_check"))
    assert task["state"] == "completed" and task["result"] == "Sicherungsübersicht\n\nNoch kein Gerät gekoppelt."


def test_learning_only_and_device_tasks_are_not_claimed(isolated_database, rust_server, monkeypatch):
    client, user = account()
    monkeypatch.setattr(native_worker, "respond", lambda *args: pytest.fail("A task of another body reached the model"))
    for change in ("kind='memory_learning'", "target='device'"):
        identity = submit(client)
        with connection() as db:
            db.execute(f"UPDATE tasks SET {change} WHERE id=%s", (identity,))
        native_worker.execute(identity)
        with connection() as db:
            assert db.execute("SELECT state FROM tasks WHERE id=%s", (identity,)).fetchone()["state"] == "queued"

