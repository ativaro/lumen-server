"""A question that follows a turn goes on, although a note the conversation made lies in the bin because she took its step back.

N21-1: a conversation held a step („Notiz anlegen“), she allowed it, the woken turn read the note and linked it in its answer,
she took the step back (the note went to the bin), and her next question failed at once with „Verarbeitung fehlgeschlagen“:
the check of the earlier turns' receipts (`proposal_sources::reads`) found a note it had read gone. What she took back herself
is no source the conversation relies on any more; what she deleted or locked for Lumen by hand still is (that guard is told by
the tests of `test_task_control` and `test_memory_in_every_run`)."""
from uuid import uuid4

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_auth import account
from test_chat_lumen import person
from test_held_changes import decide, ended, notes, steps
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_taskexec import note, submit
from test_taskexec_tools import call, value

TITLE = "Notiz V"
QUESTION = "Wie viel ist 3 plus 3? Antworte in einem kurzen Satz."


def note_id(title=TITLE):
    with connection() as db:
        return str(db.execute("SELECT id FROM documents WHERE title=%s", (title,)).fetchone()["id"])


def answering(text, reads=None, conversation=None):
    """The scripted model: it may read the note with the tool (and the conversation, as the run of the page did) and answers with a link to it."""
    def respond(task, context, check, progress):
        if conversation:
            value(call(task["_native"], "lumen_conversation_read", {}, 2))
            value(call(task["_native"], "lumen_conversation_read", dict(view="turn", id=conversation), 3))
        if reads:
            value(call(task["_native"], "lumen_notes_read", {"id": reads()}, 4))
        check()
        return text

    return respond


def state(identity):
    with connection() as db:
        return db.execute("SELECT state,error,model FROM tasks WHERE id=%s", (identity,)).fetchone()


def asks(who, parent, monkeypatch):
    """Her next question in the same conversation, run by the worker; what the turn became."""
    asked = []
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: asked.append(task["prompt"]) or "Sechs.")
    identity = submit(who.client, QUESTION, tools=True, parent_id=str(parent))
    native_worker.execute(identity)
    return state(identity), asked


def held_note(anna, source=None):
    """The first turn read the inbox (and `source`, a note of hers) and holds one step: a note that waits for her yes."""
    run = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(run, "lumen_inbox_tasks", {})
    if source:
        tool_dispatch.invoke(run, "lumen_notes_read", {"id": source["id"]})
    assert tool_dispatch.invoke(run, "lumen_notes_create", dict(title=TITLE, body="Testnotiz"))["done"] is False
    step, = steps(anna, run)
    ended(run)
    return run, step


def woken_turn(anna, run, step, monkeypatch, reads):
    """She allows the step; the turn it wakes answers (and reads the note, if `reads`) and is over."""
    assert decide(anna, step)["state"] == "done" and notes(anna) == [TITLE]
    woken = [row for row in turns(run) if row["id"] != run["id"]][0]
    monkeypatch.setattr(native_worker, "respond", answering(f"Die [Notiz „{TITLE}“](https://example.test/?note=1) ist angelegt.", note_id if reads else None, str(run["id"]) if reads else None))
    native_worker.execute(str(woken["id"]))
    assert state(woken["id"])["state"] == "completed", state(woken["id"])
    return woken


def turns(run):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE conversation_id=%s ORDER BY created,id", (run["conversation_id"],)).fetchall()


def takes_back(anna, step):
    answer = anna.client.post(f"/api/acts/{step['id']}/undo", json={})
    assert answer.status_code == 200 and answer.json()["state"] == "undone", answer.text
    assert notes(anna) == []


@pytest.mark.parametrize("reads", [True, False], ids=["the woken turn read the note", "the woken turn only linked it"])
def test_a_question_after_the_woken_turn_goes_on(reads, isolated_database, rust_server, monkeypatch):
    """(a) Her yes woke the conversation, the woken turn answered; the next question is an ordinary turn."""
    anna = person("Anna")
    run, step = held_note(anna)
    woken = woken_turn(anna, run, step, monkeypatch, reads)
    task, asked = asks(anna, woken["id"], monkeypatch)
    assert task["state"] == "completed" and len(asked) == 1, task


@pytest.mark.parametrize("reads", [True, False], ids=["the woken turn read the note", "the woken turn only linked it"])
def test_a_question_after_she_took_the_step_back_goes_on(reads, isolated_database, rust_server, monkeypatch):
    """(b) The step is taken back, the note is in the bin: the conversation goes on, whatever the woken turn did with the note."""
    anna = person("Anna")
    run, step = held_note(anna)
    woken = woken_turn(anna, run, step, monkeypatch, reads)
    takes_back(anna, step)
    task, asked = asks(anna, woken["id"], monkeypatch)
    assert task["state"] == "completed" and len(asked) == 1, task


def test_a_question_straight_after_the_turn_that_held_the_step_goes_on(isolated_database, rust_server, monkeypatch):
    """(d) No wake: the first turn holds the step, and she asks on without deciding it."""
    anna = person("Anna")
    run, step = held_note(anna)
    task, asked = asks(anna, run["id"], monkeypatch)
    assert task["state"] == "completed" and len(asked) == 1, task
    assert [row["state"] for row in steps(anna, run)] == ["proposed"]


GONE = "Eine Quelle, die Lumen in diesem Gespräch gelesen hat, wurde gelöscht, geändert oder Lumen entzogen. Deshalb geht das Gespräch nicht weiter. Beginne ein neues Gespräch."


def deleted(client, source):
    client.delete(f"/api/documents/{source['id']}", params={"revision": source["revision"]}).raise_for_status()


def edited(client, source):
    client.patch(f"/api/documents/{source['id']}", json=dict(revision=source["revision"], title=TITLE, body="Von Hand geändert")).raise_for_status()


def withdrawn(client, source):
    client.patch(f"/api/documents/{source['id']}", json=dict(revision=source["revision"], title=source["title"], body=source["body"], ai_allowed=False)).raise_for_status()


@pytest.mark.parametrize("reads,by_hand,goes_on", [(True, deleted, False), (False, deleted, True), (True, edited, True), (True, withdrawn, False)],
                         ids=["read, put in the bin", "only linked, put in the bin", "read, changed", "read, withdrawn from Lumen"])
def test_a_note_she_takes_away_by_hand_ends_the_conversation_and_one_she_changes_does_not(reads, by_hand, goes_on, isolated_database, rust_server, monkeypatch):
    """(c) No card, no wake: an answer links a note, she puts it in the bin, changes it or withdraws it from Lumen by hand. A note a run read
    with a tool and may no longer read ends the conversation there (a note it only linked is none): the turn fails, but with a text that says
    what happened and what she can do, in the words of the memory, naming neither note nor id. A note that only changed ends nothing (the
    owner's decision of 25.12.2026)."""
    client, _ = account()
    source = note(client, TITLE, "Testnotiz", ai_allowed=True)
    monkeypatch.setattr(native_worker, "respond", answering(f"Die [Notiz „{TITLE}“](https://example.test/?note=1) liegt vor.", (lambda: source["id"]) if reads else None))
    first = submit(client, "Lies die Notiz", tools=True)
    native_worker.execute(first)
    assert state(first)["state"] == "completed", state(first)
    by_hand(client, source)
    asked = []
    monkeypatch.setattr(native_worker, "respond", lambda task, context, check, progress: asked.append(1) or "Sechs.")
    second = submit(client, QUESTION, tools=True, parent_id=first)
    native_worker.execute(second)
    after = state(second)
    assert (after["state"], bool(asked)) == (("completed", True) if goes_on else ("failed", False)), after
    if goes_on:
        assert not after["error"], after
    else:
        assert after["error"] == GONE, after
        assert TITLE not in after["error"] and str(source["id"]) not in after["error"], after


def test_the_turn_her_yes_wakes_says_so_too(isolated_database, rust_server, monkeypatch):
    """The conversation read a note, she puts it in the bin and then allows the step: a wake runs that turn, but the conversation is hers,
    so it says what happened in the same words instead of asking her to try again."""
    anna = person("Anna")
    source = note(anna.client, "Quelle", "Testnotiz", ai_allowed=True)
    run, step = held_note(anna, source)
    deleted(anna.client, source)
    assert decide(anna, step)["state"] == "done"
    woken, = [row for row in turns(run) if row["id"] != run["id"]]
    native_worker.execute(str(woken["id"]))
    after = state(woken["id"])
    assert (after["state"], after["error"]) == ("failed", GONE), after
