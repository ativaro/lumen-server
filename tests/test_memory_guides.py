"""Ordinary runs can save guides directly when allowed."""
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
TOLD = "save a guide"  # the sentence of the general instruction (`GUIDES` in rust/src/taskexec_engine.rs)
OFF = "Anleitungen sind ausgeschaltet"


def switched_on(client, **change):
    preferences(client, **{**dict(enabled=True, learn=True, solutions=True), **change})


def held(client, title=TITLE, body=GUIDE, kind="solution"):
    response = client.post("/api/documents", json=dict(kind="memory", title=title, body=body, confirmed=True, memory_kind=kind))
    assert response.status_code == 200, response.text
    return response.json()


def document(client, identity):
    return client.get("/api/documents/" + identity).json()


def turns(engine):
    return engine.seen


def working(engine, work):
    engine.during = work


def propose(task, identity=2, **arguments):
    return call(task["_native"], "lumen_memory_propose", arguments, identity)


def allow(client, proposal):
    response = client.post(f"/api/proposals/{proposal['id']}/approve", json={})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("source", ["conversation", "routine"])
def test_a_saved_guide_is_given_whole_on_the_next_run(model, source):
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
    (result,) = proposed
    if source == "routine":
        assert result["state"] == "pending" and result["memory_meta"]["kind"] == "solution"
        assert client.get("/api/documents", params=dict(kind="memory")).json() == []
        task = executed(submit(client, ASK, tools=True))
        assert task["state"] == "completed" and "LETZTER-SCHRITT" not in turns(model)[-1][1]
        saved = allow(client, result)
    else:
        assert result["status"] == "gemerkt"
        saved, = client.get("/api/documents", params=dict(kind="memory")).json()
        assert result["id"] == saved["id"]
    assert client.get("/api/memory/review").json()["proposals"] == []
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
    assert kept["id"] == guide["id"] and changed["id"] == fact["id"]
    assert kept["revision"] == changed["revision"] == 2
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
    assert fact["status"] == "gemerkt"
    assert document(client, fact["id"])["memory_meta"]["kind"] == "fact"
    assert "LETZTER-SCHRITT" not in turns(model)[-1][1] and task["context_sources"] == []


def told(model):
    return TOLD in turns(model)[-1][0]["_system"]


@pytest.mark.parametrize("where", ["conversation", "routine"])
@pytest.mark.parametrize("switches,said", [
    (dict(), True), (dict(learn=False), False), (dict(solutions=False), False), (dict(enabled=False), False)],
    ids=["all on", "learning off", "guides off", "memory off"])
def test_the_run_is_told_to_save_guides_only_while_memory_learning_and_guides_are_on(model, where, switches, said):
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




def test_direct_correction_is_undoable_only_at_its_saved_revision(model):
    client, _ = account()
    switched_on(client)
    first = held(client, "Reise", "Mit der Bahn", "preference")
    second = held(client, "Stichtag", "Mitte Mai", "fact")
    def work(task, *_):
        for index, row in enumerate([first, second], 2):
            value(propose(task, index, id=row["id"], revision=1, title="Plan " + str(index), body="Ab Juni", kind="decision"))
    working(model, work)
    task = executed(submit(client, ASK, tools=True))
    assert task["state"] == "completed"
    url = f"/api/tasks/{task['id']}/sources"
    shown = {r["id"]:r for r in client.get(url).json()["remembered"]}
    assert client.get(f"/api/tasks/{task['id']}/proposals").json() == []
    undo = "/api/proposals/" + shown[first["id"]]["undo"] + "/undo"
    other, _ = account()
    assert other.post(undo, json={}).status_code == 404
    response = client.post(undo, json={})
    assert response.status_code == 200, response.text
    restored = document(client, first["id"])
    assert restored["revision"] == 3 and restored["body"] == first["body"] and restored["title"] == first["title"]
    assert restored["memory_meta"]["kind"] == "preference"
    assert client.post(undo, json={}).status_code == 409
    changed = client.patch("/api/documents/" + second["id"], json=dict(revision=2,title="Aktuell",body="Juli",confirmed=True))
    changed.raise_for_status()
    assert client.post("/api/proposals/" + shown[second["id"]]["undo"] + "/undo", json={}).status_code == 409
    assert document(client, second["id"])["body"] == "Juli"
    assert not client.get(url).json().get("remembered")


def test_inbox_owner_saves_guide_but_cannot_create_arbitrary_proposals(model, monkeypatch, tmp_path):
    from test_inbox import setup
    from uuid import uuid4
    owner, _, _ = setup(monkeypatch, tmp_path)
    switched_on(owner)
    started = owner.post("/api/inbox/chat", json={"area":"preferences", "operation_id":str(uuid4()),
                                                "prompt":"Merk dir die Anleitung zur Farbauswahl."})
    started.raise_for_status()
    saved = []
    working(model, lambda task, *_: saved.append(value(propose(task, title="Farbe", body="Zuerst Blau prüfen.", kind="solution"))))
    identity = started.json()["id"]
    assert executed(identity)["state"] == "completed"
    assert saved[0]["status"] == "gemerkt" and document(owner, saved[0]["id"])["body"] == "Zuerst Blau prüfen."
    assert owner.get("/api/memory/review").json()["proposals"] == []
    assert owner.post(f"/api/tasks/{identity}/proposals", json={"title":"Extra", "body":"Fremd"}).status_code == 403


def test_forgetting_a_corrected_memory_erases_the_undo_copy(model):
    client, _ = account()
    switched_on(client)
    old = held(client, "Unique item", "Synthetic first version", kind="fact")
    working(model, lambda task, *_: value(propose(task, id=old["id"], revision=1,
                                                   title="Updated item", body="Synthetic second version")))
    task = executed(submit(client, "Update my item.", tools=True))
    assert task["state"] == "completed"
    url = f"/api/tasks/{task['id']}/sources"
    entry, = client.get(url).json()["remembered"]
    assert entry["revision"] == 2 and entry["id"] == old["id"]
    client.delete("/api/documents/" + old["id"], params={"revision": 2}).raise_for_status()
    assert not client.get(url).json().get("remembered")
    assert client.post("/api/proposals/" + entry["undo"] + "/undo", json={}).status_code in (404, 409)
    with connection() as db:
        history = db.execute("SELECT title,body,before FROM proposals WHERE id=%s", (entry["undo"],)).fetchone()
        assert not history or not (history["before"] or history["body"] or history["title"])
    assert client.get("/api/documents", params={"kind":"memory"}).json() == []


@pytest.mark.parametrize("existing", [False, True])
def test_undo_covers_all_saves_of_one_memory_in_a_response(model, existing):
    client, _ = account()
    switched_on(client)
    prior = []
    if existing:
        working(model, lambda task, *_: prior.append(value(propose(
            task, title="Training", body="Freitag", kind="preference"))))
        assert executed(submit(client, ASK, tools=True))["state"] == "completed"
    original = document(client, prior[0]["id"]) if existing else None
    saved = []

    def work(task, *_):
        previous = original
        for index, day in enumerate(["Montag", "Donnerstag"], 2):
            target = dict(id=previous["id"], revision=previous["revision"]) if previous else {}
            previous = value(propose(task, index, title="Termin", body=day, kind="fact", **target))
            saved.append(previous)
        saved.append(value(propose(task, 4, title="Anderer Eintrag", body="Dienstag", kind="fact")))

    working(model, work)
    task = executed(submit(client, ASK, tools=True))
    assert task["state"] == "completed" and saved[0]["id"] == saved[1]["id"]
    identity = saved[1]["id"]
    url = f"/api/tasks/{task['id']}/sources"
    shown = client.get(url).json()["remembered"]
    assert len(shown) == 2
    entry, = [item for item in shown if item["id"] == identity]
    assert entry["revision"] == saved[1]["revision"] and document(client, identity)["body"] == "Donnerstag"
    undo = "/api/proposals/" + entry["undo"] + "/undo"
    response = client.post(undo, json={})
    assert response.status_code == 200, response.text
    assert [item["id"] for item in client.get(url).json()["remembered"]] == [saved[2]["id"]]
    assert document(client, saved[2]["id"])["body"] == "Dienstag"
    active = client.get("/api/documents", params={"kind": "memory"}).json()
    fresh = client.get("/api/documents/" + identity)
    if existing:
        assert {item["id"] for item in active} == {identity, saved[2]["id"]}
        restored = fresh.json()
        assert restored["revision"] == entry["revision"] + 1
        for key in ("id", "title", "body", "memory_meta", "source_task", "confirmed"):
            assert restored[key] == original[key]
    else:
        assert [item["id"] for item in active] == [saved[2]["id"]]
        assert fresh.status_code == 404
    assert client.post(undo, json={}).status_code in (404, 409)


@pytest.mark.parametrize("between", [False, True])
def test_undo_does_not_cross_a_manual_edit(model, between):
    client, _ = account()
    switched_on(client)

    def manual(entry):
        response = client.patch("/api/documents/" + entry["id"], json=dict(
            title="Eigener Termin", revision=entry["revision"], body="Dienstag", confirmed=True))
        response.raise_for_status()
        return response.json()

    def work(task, *_):
        first = value(propose(task, 2, title="Training", body="Montag", kind="fact"))
        previous = manual(first) if between else first
        value(propose(task, 3, id=previous["id"], revision=previous["revision"],
                      title="Training", body="Donnerstag", kind="fact"))

    working(model, work)
    task = executed(submit(client, ASK, tools=True))
    assert task["state"] == "completed"
    entry, = client.get(f"/api/tasks/{task['id']}/sources").json()["remembered"]
    if not between:
        manual(entry)
    current = document(client, entry["id"])
    assert current["body"] == ("Donnerstag" if between else "Dienstag")
    assert client.post("/api/proposals/" + entry["undo"] + "/undo", json={}).status_code == 409
    assert document(client, entry["id"]) == current
