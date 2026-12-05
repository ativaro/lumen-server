"""Zielbild, Punkt 7: Lumen schreibt sich Anleitungen. Eine Anleitung ist eine Erinnerung der Art `solution`, die ein Lauf mit
dem einen Merk-Werkzeug vorschlägt. Sie gilt erst nach dem Ja der Person und kommt dann beim Start ganz mit. Der Lernlauf kennt
die Art nicht mehr; es gibt diesen einen Weg.

Das Modell ist über die Debug-Naht der Engine geskriptet; Suche, Rechte, Belege und das Ja sind die echten."""
from contextlib import contextmanager
import json
import os
import socket
import struct
from threading import Thread

import pytest

import native_worker
from database import connection
from test_auth import account
from test_memory_in_every_run import executed, model, preferences, queued  # noqa: F401  (fixture)
from test_memory_learner import completed
from test_native_tools import rpc
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_memory_support import bundle
from test_taskexec import submit
from test_taskexec_routine import due, run
from test_taskexec_tools import call, value

ASK = "Mach aus meinen Notizen zum Umzug ein Projekt mit Aufgaben."
TITLE = "Aus Umzugsnotizen ein Projekt mit Aufgaben machen"
# What the person reads and what Lumen gets along: the first line says when it applies, the steps follow.
GUIDE = ("Gilt, wenn aus Notizen zum Umzug ein Projekt mit Aufgaben entstehen soll.\n"
         + "".join(f"{n}. Schritt {n}: Notizen suchen, lesen, nach Datum ordnen und Aufgaben anlegen.\n" for n in range(1, 21))
         + "LETZTER-SCHRITT: Am Ende die Aufgaben nach Fälligkeit ordnen.")
TOLD = "propose a guide"  # the sentence of the general instruction (`GUIDES` in rust/src/taskexec_engine.rs)
OFF = "Anleitungen sind ausgeschaltet"


def switched_on(client, **change):
    preferences(client, **{**dict(enabled=True, learn=True, solutions=True), **change})


def held(client, title=TITLE, body=GUIDE, kind="solution"):
    response = client.post("/api/documents", json=dict(kind="memory", title=title, body=body, confirmed=True, memory_kind=kind))
    assert response.status_code == 200, response.text
    return response.json()


def document(client, identity):
    return client.get("/api/documents/" + identity).json()


def turns(model):
    """The runs of the person; with learning switched on a learning pass follows a conversation through the same seam."""
    return [(task, context) for task, context in model.seen if not task.get("_memory_learning")]


def working(model, work):
    """`work` is what the model does in a run of the person; in the learning pass it does nothing."""
    model.during = lambda task, context, check: None if task.get("_memory_learning") else work(task, context, check)


def propose(task, identity=2, **arguments):
    return call(task["_native"], "lumen_memory_propose", arguments, identity)


def allow(client, proposal):
    response = client.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("source", ["conversation", "routine"])
def test_a_proposed_guide_is_given_only_after_the_yes_and_then_whole(model, source):
    client, user = account()
    switched_on(client)
    proposed = []

    def work(task, context, check):
        if not proposed:
            proposed.append(value(propose(task, title=TITLE, body=GUIDE, kind="solution")))

    working(model, work)
    if source == "conversation":
        assert executed(submit(client, ASK, tools=True))["state"] == "completed"
    else:
        assert run(due(client, dict(name="Umzug", kind="assistant", prompt=ASK)))["state"] == "completed"
    (proposal,) = proposed
    assert proposal["state"] == "pending" and proposal["memory_meta"]["kind"] == "solution"
    assert client.get("/api/documents", params=dict(kind="memory")).json() == []
    # Open, it is not given.
    task = executed(submit(client, ASK, tools=True))
    assert task["state"] == "completed" and "LETZTER-SCHRITT" not in turns(model)[-1][1]
    saved = allow(client, proposal)
    assert saved["memory_meta"]["kind"] == "solution" and saved["memory_meta"]["automatic"] is False
    task = executed(submit(client, ASK, tools=True))
    assert task["state"] == "completed" and GUIDE in turns(model)[-1][1]
    assert task["context_sources"] == [{"id": saved["id"], "revision": 1}]


def test_a_change_without_a_kind_keeps_the_guide_and_a_kind_sets_it(model):
    client, user = account()
    switched_on(client)
    guide = held(client)
    fact = held(client, "Umzug Stichtag", "Der Umzug ist am 3. Mai.", "fact")
    proposed = []

    def work(task, context, check):
        proposed.append(value(propose(task, 2, id=guide["id"], revision=1, title=TITLE, body=GUIDE + "\nMit Korrektur.")))
        proposed.append(value(propose(task, 3, id=fact["id"], revision=1, title="Umzug Stichtag",
                                      body="Gilt, wenn der Umzug geplant wird.\n1. Stichtag 3. Mai.", kind="solution")))

    working(model, work)
    assert executed(submit(client, ASK, tools=True))["state"] == "completed"
    kept, changed = proposed
    # The card knows what it changes without the model saying so.
    assert kept["memory_meta"] == {} and kept["before"]["memory_kind"] == "solution"
    assert changed["memory_meta"]["kind"] == "solution" and changed["before"]["memory_kind"] == "fact"
    allow(client, kept)
    allow(client, changed)
    assert document(client, guide["id"])["memory_meta"]["kind"] == "solution"
    assert document(client, guide["id"])["revision"] == 2
    assert document(client, fact["id"])["memory_meta"]["kind"] == "solution"
    assert len(client.get("/api/documents", params=dict(kind="memory")).json()) == 2


def test_an_unknown_kind_is_refused(model):
    client, user = account()
    switched_on(client)
    seen = []
    working(model, lambda task, context, check: seen.append(propose(task, title="X", body="Y", kind="recipe")))
    task = executed(submit(client, ASK, tools=True))
    assert seen[0]["isError"]
    assert client.get(f"/api/tasks/{task['id']}/proposals").json() == []


def test_with_guides_switched_off_a_new_one_is_refused_and_none_is_given(model):
    client, user = account()
    switched_on(client)
    held(client)
    switched_on(client, solutions=False)
    seen = []

    def work(task, context, check):
        seen.append(propose(task, 2, title=TITLE, body=GUIDE, kind="solution"))
        seen.append(value(propose(task, 3, title="Stichtag", body="3. Mai", kind="fact")))

    working(model, work)
    task = executed(submit(client, ASK, tools=True))
    assert task["state"] == "completed", task["error"]
    refused, fact = seen
    assert refused["isError"] and OFF in refused["content"][0]["text"], refused
    assert fact["state"] == "pending"
    assert "LETZTER-SCHRITT" not in turns(model)[-1][1] and task["context_sources"] == []


def told(model):
    return TOLD in turns(model)[-1][0]["_system"]


@pytest.mark.parametrize("where", ["conversation", "routine"])
@pytest.mark.parametrize("switches,said", [
    (dict(), True), (dict(learn=False), False), (dict(solutions=False), False), (dict(enabled=False), False)],
    ids=["all on", "learning off", "guides off", "memory off"])
def test_the_run_is_told_to_propose_guides_only_while_memory_learning_and_guides_are_on(model, where, switches, said):
    client, user = account()
    switched_on(client, **switches)
    if where == "conversation":
        task = executed(submit(client, ASK, tools=True))
    else:
        task = run(due(client, dict(name="Umzug", kind="assistant", prompt=ASK)))
    assert task["state"] == "completed", task["error"]
    assert told(model) is said, turns(model)[-1][0]["_system"]


def test_a_run_that_cannot_propose_is_not_told_to(model):
    client, user = account()
    switched_on(client)
    # Without tools there is nothing to propose with.
    assert executed(submit(client, ASK))["state"] == "completed" and not told(model)
    # A subtask reads and thinks; its run proposes.
    main = native_worker.running_task(user, tools_enabled=True)
    seen = []
    working(model, lambda task, context, check: seen.append(propose(task, title=TITLE, body=GUIDE, kind="solution")))
    part = executed(queued(user, delegated_by=main["id"], delegated_generation=1, watched=False))
    assert part["state"] == "completed", part["error"]
    assert not told(model) and seen[0]["isError"]
    # Where the person lets Lumen only read notes, a run nobody watches proposes nothing.
    model.during = None
    with connection() as db:
        db.execute("INSERT INTO action_levels(user_id,notes) VALUES(%s,'read')", (user["id"],))
    assert executed(queued(user, watched=False))["state"] == "completed" and not told(model)
    assert executed(submit(client, ASK, tools=True))["state"] == "completed" and told(model)


@contextmanager
def excerpting_model(data):
    """The worker's resident encoder, standing in: every entry fits, and of each it offers a short excerpt."""
    root = data / "memory-search"
    root.mkdir(parents=True, mode=0o700)
    server = socket.socket(socket.AF_UNIX)
    descriptor = os.open(root, os.O_DIRECTORY)
    server.bind(f"/proc/self/fd/{descriptor}/model.sock")
    os.close(descriptor)
    server.listen(4)
    searched = []

    def serve():
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            with client, client.makefile("rb") as stream:
                asked = json.loads(stream.read(struct.unpack("!I", stream.read(4))[0]))
                rows = asked["entries"]
                searched.append(len(rows))
                answer = json.dumps(dict(
                    mode="hybrid", scores=[[row["id"], row["revision"], 0.9] for row in rows],
                    excerpts=[[row["id"], row["revision"], "NUR-EIN-AUSSCHNITT"] for row in rows])).encode()
                client.sendall(struct.pack("!I", len(answer)) + answer)

    Thread(target=serve, daemon=True).start()
    try:
        yield searched
    finally:
        server.close()


@pytest.mark.parametrize("tools", [True, False])
def test_a_memory_found_by_meaning_comes_whole_up_to_1900_characters(model, monkeypatch, tmp_path, tools):
    bundle(tmp_path / "model")
    monkeypatch.setenv("LUMEN_MEMORY_HOME", str(tmp_path / "model"))
    client, user = account()
    switched_on(client)
    held(client)
    held(client, "Lang", "ANFANG " + "wort " * 600 + "HINTER-DER-GRENZE", "fact")
    with excerpting_model(model.data) as searched:
        task = executed(submit(client, "Wie ziehe ich um?", tools=tools))
    assert task["state"] == "completed", task["error"]
    assert 2 in searched, searched
    context = turns(model)[-1][1]
    assert GUIDE in context and "NUR-EIN-AUSSCHNITT" not in context
    assert "ANFANG" in context and "HINTER-DER-GRENZE" not in context


def test_the_learning_pass_knows_no_guides(monkeypatch, isolated_database, rust_server):
    client, user = account()
    switched_on(client)
    old = held(client)
    with connection() as db:
        db.execute("UPDATE documents SET memory_meta=memory_meta||'{\"automatic\":true}' WHERE id=%s", (old["id"],))
    seen = {}

    def respond(task, context, check):
        check()
        native = task["_native"]
        listed = {tool["name"]: tool for tool in rpc(native, "tools/list").json()["result"]["tools"]}
        seen["schema"] = listed["lumen_memory_learn"]["inputSchema"]["properties"]["memories"]["items"]
        seen["context"] = value(call(native, "lumen_memory_learning_context", {}, 2))
        item = dict(title="Weg", text="Gilt, wenn X.", evidence="geklappt", path="", scope="global", kind="solution",
                    correction=False)
        seen["refused"] = call(native, "lumen_memory_learn", dict(memories=[item]), 3)
        return "done"

    monkeypatch.setattr(native_worker, "respond", respond)
    task = completed(client, user, "Das hat geklappt.")
    native_worker.learn(task)
    assert seen["schema"]["properties"]["kind"]["enum"] == ["preference", "fact", "decision"]
    assert not {"source_answer", "confirmed"} & set(seen["schema"]["properties"])
    # An old automatic guide is no candidate: the pass cannot turn it into something else.
    assert seen["context"]["existing"] == []
    assert seen["refused"]["isError"]
    assert client.get(f"/api/tasks/{task['id']}/proposals").json() == []
    assert [row["id"] for row in client.get("/api/documents", params=dict(kind="memory")).json()] == [old["id"]]
