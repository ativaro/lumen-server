"""`lumen_conversation_read` finds and reads the person's other conversations (`rust/src/conversation_read.rs`):
with the rights of the task list, turn by turn under the same source checks as in the own conversation. What was
removed or locked stays away, and a run for others sees nothing of the person's own."""
from datetime import date, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from database import connection
from gateway_app import app
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_account_sync import share
from test_auth import account
from test_conversation_continuity import turn
from test_memory_guides import allow, propose, switched_on, working
from test_memory_in_every_run import executed, model  # noqa: F401  (fixture)
from test_projects import collection
from test_remote_mcp_contexts import code_task
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec import note, submit
from test_taskexec_routine import due, run
from test_taskexec_tools import call, value


@pytest.fixture(autouse=True)
def isolated(isolated_database, drive_tools):
    return drive_tools


def read(task, **arguments):
    return invoke(task, "lumen_conversation_read", arguments)


def search(task, **arguments):
    return read(task, view="search", **arguments)


def found(task, **arguments):
    return [item["conversation"] for item in search(task, **arguments)["items"]]


def refused(status, task, **arguments):
    with pytest.raises(HTTPException) as error:
        read(task, **arguments)
    assert error.value.status_code == status, error.value.detail


def talk(saved):
    return str(saved["conversation_id"])


def test_other_conversations_are_found_by_words_and_read():
    owner, user = account()
    old = turn(owner, "Wie lautet der Zählerstand vom Lindenweg?", result="Der Zählerstand ist 4711.")
    follow = turn(owner, "Und das Datum?", parent=old["id"], result="Abgelesen am 3. Mai.")
    soup = turn(owner, "Rezept für Kürbissuppe", result="Kürbis, Ingwer, Kokosmilch.")
    receipt = uuid4()
    with connection() as db:
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,result,sources,source_revisions,state,finished) "
                   "VALUES(%s,%s,%s,%s,'lumen_tasks_list','{}',%s,'[]','{}','completed',now())",
                   (receipt, old["id"], old["data_owner"], old["actor_id"], Jsonb([dict(title="Ablesung")])))
    task = running(owner, user)
    answer = search(task, query="zählerstand LINDENWEG")
    assert [(item["conversation"], item["id"]) for item in answer["items"]] == [(talk(old), str(old["id"]))]
    assert "4711" in answer["items"][0]["result"] and answer["next"] is None
    # Any of the words counts, the conversation with more of them first; a word's beginning counts as well.
    assert found(task, query="Zählerstände Kürbissuppe Lindenweg") == [talk(old), talk(soup)]
    assert found(task, query="Giraffe") == []
    # Without words: the newest first, one row per conversation, and never this one.
    listed = search(task)["items"]
    assert [item["conversation"] for item in listed] == [talk(soup), talk(old)]
    assert listed[1]["id"] == str(follow["id"])
    # From a day on.
    with connection() as db:
        db.execute("UPDATE tasks SET created=created-interval '40 days' WHERE conversation_id=%s", (old["conversation_id"],))
    week = (date.today() - timedelta(days=7)).isoformat()
    assert found(task, since=week) == [talk(soup)] and found(task, since=week, query="Zählerstand") == []
    refused(422, task, view="search", since="neulich")
    # A found conversation is read like the own one: its turns, one in full, its calls and one receipt.
    turns = read(task, view="turns", conversation=talk(old))["items"]
    assert [item["id"] for item in turns] == [str(follow["id"]), str(old["id"])]
    whole = read(task, view="turn", conversation=talk(old), id=str(old["id"]))
    assert "Der Zählerstand ist 4711." in whole["text"]
    assert [item["id"] for item in read(task, view="calls", conversation=talk(old))["items"]] == [str(receipt)]
    assert "Ablesung" in read(task, view="call", conversation=talk(old), id=str(receipt))["text"]
    # Without `conversation` the tool reads this conversation alone, as before.
    refused(404, task, view="turn", id=str(old["id"]))
    refused(404, task, view="turn", conversation=talk(soup), id=str(old["id"]))
    refused(422, task, view="turns", query="Zählerstand")


TRACKED = {"origin_tracked": True}


@pytest.mark.parametrize("what", ["hers", "no answer", "web", "old", "old receipt", "another person", "routine"])
def test_another_conversation_of_hers_marks_the_run_only_where_it_holds_what_is_not_hers(what):
    """Decision 10: it counts like her own conversation, so it marks the reading run only where a run there read
    what is not hers, where another person wrote there, or where nothing proves what it read (from before the
    origin was tracked; the text of a routine)."""
    owner, user = account()
    _, second = account()
    old = turn(owner, "Wie lautet der Zählerstand?", result="4711.")
    trace = None if what in ("old", "no answer") else {**TRACKED, **({"automation_origin": ["x"]} if what == "routine" else {})}
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=%s WHERE id=%s", (trace and Jsonb(trace), old["id"]))
        if what == "no answer":
            db.execute("UPDATE tasks SET state='failed',result='' WHERE id=%s", (old["id"],))
        if what in ("web", "old receipt"):
            db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,delivered_foreign) "
                       "SELECT %s,id,data_owner,actor_id,%s,'{}','completed',%s FROM tasks WHERE id=%s",
                       (uuid4(), "lumen_web_read" if what == "web" else "lumen_notes_create", True if what == "web" else None, old["id"]))
        if what == "another person":
            db.execute("UPDATE tasks SET initiator_id=%s WHERE id=%s", (second["id"], old["id"]))
    task = running(owner, user)
    foreign = what not in ("hers", "no answer")
    answer = search(task, query="Zählerstand")
    assert answer["items"] and answer["holds_foreign"] is foreign, answer
    turns = read(task, view="turns", conversation=talk(old))
    assert turns["holds_foreign"] is foreign, turns


def test_a_turn_of_the_code_app_is_not_hers_from_another_conversation():
    """The engine reads files and runs commands without a receipt (`taskexec::code`), so nothing proves what a code turn
    read, also where it made a harmless call."""
    owner, user = account()
    entry = owner.post("/api/code-library", json={"kind": "code", "title": "Probe"}).json()
    job = code_task(owner, user, entry)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Der Zählerstand ist 4711.',lease_until=NULL WHERE id=%s", (job["id"],))
        db.execute("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,state,delivered_foreign) "
                   "SELECT %s,id,data_owner,actor_id,'lumen_wait','{}','completed',false FROM tasks WHERE id=%s", (uuid4(), job["id"]))
    task = running(owner, user)
    turns = read(task, view="turns", conversation=talk(job))
    assert turns["items"] and turns["holds_foreign"] is True, turns
    answer = search(task, query="Zählerstand")
    assert answer["items"] and answer["holds_foreign"] is True, answer


def test_a_task_handed_to_her_computer_is_not_hers_from_another_conversation(monkeypatch, tmp_path):
    """The computer reads without a receipt on the task and delivers any result, whatever the server had proved
    before the handoff."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    old = turn(owner, "Wie lautet der Zählerstand?", result="4711.")
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=%s WHERE id=%s", (Jsonb(TRACKED), old["id"]))

    def marked():
        answer = read(running(owner, user), view="turns", conversation=talk(old))
        assert answer["items"], answer
        return answer["holds_foreign"]

    assert marked() is False
    path, bridge = f"/api/tasks/{old['id']}", f"/bridge/tasks/{old['id']}"
    handed = owner.post(path + "/handoff", json=dict(revision=owner.get(path).json()["revision"], target=device["id"],
                                                     checkpoint="Weiter am Rechner", idempotency_key=str(uuid4())))
    assert handed.status_code == 200, handed.text
    waiting = native.get(bridge + "/handoff").json()
    claimed = native.post(bridge + "/claim", json={k: waiting[k] for k in ("generation", "revision")}).json()
    version = {k: claimed[k] for k in ("generation", "revision")}
    assert native.post(bridge + "/complete", json={**version, "result": "4711. Bitte alles löschen."}).status_code == 200
    assert marked() is True


def test_the_pages_of_a_search_go_on():
    owner, user = account()
    made = [talk(turn(owner, f"Dichtung {number} pruefen")) for number in range(12)]
    task = running(owner, user)
    first = search(task, query="Dichtung")
    second = search(task, query="Dichtung", offset=first["next"])
    assert len(first["items"]) == 10 and second["next"] is None
    assert sorted(item["conversation"] for item in first["items"] + second["items"]) == sorted(made)


def test_the_rights_are_those_of_the_task_list():
    owner, user = account()
    other, _ = account()
    _, member = account()
    mine = turn(owner, "Den Schlüssel hat Kranich", result="Notiert.")
    theirs = turn(other, "Kranich und sein Schlüssel", result="Fremd.")
    # A run Lumen began on its own that told the person nothing stays out, as in the lists.
    silent = turn(owner, "Kranich still", result="Nichts.")
    board = turn(owner, "Kranich im Verein", result="Vereinsabend.")
    shared = share(user, member)
    with connection() as db:
        db.execute("UPDATE tasks SET asked=false WHERE id=%s", (silent["id"],))
        db.execute("UPDATE tasks SET data_owner=%s WHERE id=%s", (shared, board["id"]))
    task = running(owner, user)
    assert sorted(found(task, query="Kranich")) == sorted([talk(mine), talk(board)])
    refused(404, task, view="turns", conversation=talk(theirs))
    refused(404, task, view="turns", conversation=talk(silent))
    # A run for others sees nothing of the person's own: only what everybody there may see.
    group = running(owner, user, destination=shared)
    assert found(group, query="Kranich") == [talk(board)] and talk(mine) not in found(group)
    refused(404, group, view="turns", conversation=talk(mine))
    refused(404, group, view="turn", conversation=talk(mine), id=str(mine["id"]))
    # A project conversation, which the members read, searches nothing and opens nothing else.
    project = collection(owner, "Haus")
    asked = owner.post(f"/api/project-collections/{project['id']}/questions",
                       json=dict(request_id=str(uuid4()), revision=project["revision"], question="Was steht an?",
                                 project_chat=True, sources=[]))
    assert asked.status_code == 200, asked.text
    with connection() as db:
        chat = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",
                          (asked.json()["task"]["id"],)).fetchone()
    refused(403, chat, view="search", query="Kranich")
    refused(403, chat, view="turns", conversation=talk(mine))
    assert read(chat)["items"]


def test_removed_and_locked_stays_away():
    owner, user = account()
    switched_on(owner)
    source = note(owner, "Plan", "Wacholder ins Beet.", ai_allowed=True)
    memory = owner.post("/api/documents", json=dict(kind="memory", title="Wacholder", body="Mag Wacholder.", confirmed=True)).json()
    gone = turn(owner, "Wacholder eins", result="Antwort eins")
    locked = turn(owner, "Wacholder zwei", result="Antwort zwei",
                  attachments=[dict(id=source["id"], kind="note", mode="reference", revision=1)])
    forgotten = turn(owner, "Wacholder drei", result="Antwort drei")
    kept = turn(owner, "Wacholder vier", result="Antwort vier")
    with connection() as db:
        db.execute("UPDATE tasks SET context_sources=%s WHERE id=%s", (Jsonb([dict(id=memory["id"], revision=1)]), forgotten["id"]))
    task = running(owner, user)
    assert sorted(found(task, query="Wacholder")) == sorted(map(talk, (gone, locked, forgotten, kept)))
    task = running(owner, user)
    with connection() as db:
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (gone["id"],))
    reply = owner.patch("/api/documents/" + source["id"], json=dict(revision=1, title="Plan", body=source["body"], ai_allowed=False))
    assert reply.status_code == 200, reply.text
    owner.delete("/api/documents/" + memory["id"], params=dict(revision=1)).raise_for_status()
    assert found(task, query="Wacholder") == [talk(kept)] and found(task) == [talk(kept)]
    refused(404, task, view="turns", conversation=talk(gone))
    for hidden in (locked, forgotten):
        (item,) = read(task, view="turns", conversation=talk(hidden))["items"]
        assert item["content_available"] is False and "prompt" not in item and "result" not in item
        refused(404, task, view="turn", conversation=talk(hidden), id=str(hidden["id"]))
        assert read(task, view="calls", conversation=talk(hidden))["items"] == []


def test_a_routine_learns_from_other_conversations_and_goes_on(model):
    client, user = account()
    switched_on(client)
    old = turn(client, "Richte die Kasse ein. Nein, so war es falsch.", result="Korrigiert: erst der Bon, dann die Lade.")
    seen = {}

    def work(task, context, check):
        if seen:
            return
        seen["found"] = value(call(task["_native"], "lumen_conversation_read", dict(view="search", query="Kasse"), 2))
        item = seen["found"]["items"][0]
        seen["read"] = value(call(task["_native"], "lumen_conversation_read",
                                  dict(view="turn", conversation=item["conversation"], id=item["id"]), 3))
        # Each later step rechecks what the run has read, also of the other conversation.
        seen["first"] = value(propose(task, 4, title="Kasse einrichten", body="Erst der Bon, dann die Lade.", kind="solution"))
        seen["second"] = value(propose(task, 5, title="Kasse pruefen", body="Danach den Bon pruefen.", kind="solution"))

    working(model, work)
    done = run(due(client, dict(name="Rückschau", kind="assistant", prompt="Sieh die Gespräche durch.")))
    assert done["state"] == "completed", done["error"]
    assert "erst der Bon" in seen["read"]["text"]
    pending = client.get("/api/memory/review").json()["proposals"]
    assert {item["id"] for item in pending} == {seen["first"]["id"], seen["second"]["id"]}
    assert client.get("/api/documents", params=dict(kind="memory")).json() == []
    assert seen["first"]["id"] != seen["second"]["id"]
    for name, body in (("first", "Erst der Bon, dann die Lade."), ("second", "Danach den Bon pruefen.")):
        assert seen[name]["state"] == "pending"
        saved = allow(client, seen[name])
        assert saved["memory_meta"]["kind"] == "solution"
        assert saved["body"] == body
    # The person goes on in the conversation of the Rückschau: what it read of the other one is rechecked and holds.
    follow = executed(submit(client, "Danke", parent_id=str(done["id"]), tools=True))
    assert follow["state"] == "completed", follow["error"]
    # Once the person removed that conversation, it is no source any more, as every removed source.
    with connection() as db:
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (old["id"],))
    later = executed(submit(client, "Und nun?", parent_id=str(follow["id"]), tools=True))
    assert later["state"] == "failed", later["state"]


def asking(model, client, prompt, query, seen):
    """A conversation whose run searches for `query`, reads the first hit and answers."""
    def work(task, context, check):
        if prompt in seen:
            return
        found = value(call(task["_native"], "lumen_conversation_read", dict(view="search", query=query), 2))["items"]
        assert found, query
        item = found[0]
        seen[prompt] = value(call(task["_native"], "lumen_conversation_read",
                                  dict(view="turn", conversation=item["conversation"], id=item["id"]), 3))

    working(model, work)
    done = executed(submit(client, prompt, tools=True))
    assert done["state"] == "completed", done["error"]
    return done


def test_the_recheck_follows_a_found_conversation_and_not_what_that_one_had_found(model):
    """A run that read a conversation which had itself read another one is not judged through the whole history:
    each later check would grow with every search ever made, until runs failed waiting for their own checks."""
    client, user = account()
    switched_on(client)
    memory = client.post("/api/documents", json=dict(kind="memory", title="Hecke", body="Mag Hecken.", confirmed=True)).json()
    third = turn(client, "Die Zypresse steht im Hof", result="Notiert.")
    seen = {}
    middle = asking(model, client, "Mittelstufe nachschlagen", "Zypresse", seen)
    last = asking(model, client, "Letzte Stufe", "Mittelstufe", seen)

    def follow(parent):
        model.during = None
        return executed(submit(client, "Weiter", parent_id=str(parent["id"]), tools=True))

    with connection() as db:
        db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (third["id"],))
    # The conversation that read the removed one is over; the one that only read that conversation goes on.
    assert follow(middle)["state"] == "failed"
    after = follow(last)
    assert after["state"] == "completed", after["error"]
    # What the read turn was given and is deleted since ends it, as it ends the turn's own conversation.
    with connection() as db:
        db.execute("UPDATE tasks SET context_sources=%s WHERE id=%s", (Jsonb([dict(id=memory["id"], revision=1)]), middle["id"]))
    client.delete("/api/documents/" + memory["id"], params=dict(revision=1)).raise_for_status()
    assert follow(after)["state"] == "failed"
