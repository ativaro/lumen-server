"""`@Lumen` in a chat and the two chat tools (`rust/src/chat.rs`, `chat_tool.rs`, migration 297).

Asking is an ordinary task of the asking person. Where her question stands in the chat the others read along; with
"Nur ich" it is hers alone. Reading and sending are tools of any run of hers, and sending waits for her yes.
"""
import json
import re
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from psycopg.types.json import Json

import native_worker
import tool_dispatch
from database import connection
from document_fixtures import pdf
from native_tool import reader_launcher
from native_worker import execute, running_task
from test_auth import account
from test_chat import CHATS, drive, group, last, listed, mitteilungen, ok, send, show, texts
from test_inbox_tasks import inbox_target  # noqa: F401 (fixture)
from test_run_continuity import folder, keep
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_rust_subtask import relay
from test_taskexec_tools import call, value
from test_vault_remote_unlock import mobile

PERSONAL = ("lumen_inbox_read", "lumen_files_search", "lumen_tasks_list")


def person(name):
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET name=%s WHERE id=%s", (name, user["id"]))
    return SimpleNamespace(client=client, id=str(user["id"]), name=name, account=user)


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def asks(who, chat, words, key=None):
    return who.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text=words, reply_to=None, key=key or str(uuid.uuid4()), lumen=words + "\n\n(Gefragt im Chat.)"))


def asks_alone(who, chat, words, key=None):
    return who.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=key or str(uuid.uuid4()), prompt=words))


def turns(who):
    with connection() as db:
        return db.execute("SELECT t.*,r.chat_id,r.message_id FROM tasks t LEFT JOIN chat_runs r ON r.task_id=t.id "
                          "WHERE t.actor_id=%s ORDER BY t.created", (who.id,)).fetchall()


def claimed(identity):
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',tools_enabled=true,lease_until=now()+interval '10 minutes' "
                          "WHERE id=%s RETURNING *", (identity,)).fetchone()


def refused(task, name, arguments):
    try:
        result = tool_dispatch.invoke(task, name, arguments)
    except HTTPException as error:
        return str(error.detail)
    assert "error" in result, result
    return result["error"]


def heard(task, **arguments):
    return [row["text"] for row in tool_dispatch.invoke(task, "lumen_chat_read", arguments)["messages"]
            if "event" not in row]


def waiting(who, task):
    return ok(who.client.get(f"/api/tasks/{task['id']}/tool-approvals"))


def decide(who, task, request, allow):
    return who.client.post(f"/api/tasks/{task['id']}/approvals/tool/{request}", json=dict(allow=allow))


def parked(task):
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval',lease_until=NULL WHERE id=%s", (task["id"],))


@pytest.mark.parametrize("end", ["completed", "cancelled", "failed", "interrupted"])
def test_only_the_asking_person_reads_the_answer_while_lumen_writes(people, end):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen Wann fahren wir?"))
    task, = turns(anna)
    claimed(task["id"])
    assert show(anna, chat)["runs"][0]["result"] is None
    half = "Der Zug fährt"
    for state, words in [("running", half), (end, half + " morgen." if end == "completed" else half)]:
        with connection() as db:
            db.execute("UPDATE tasks SET state=%s,result=%s WHERE id=%s", (state, words, task["id"]))
        run, = show(anna, chat)["runs"]
        # `result` is a finished answer: a page from before an update shows whatever stands there as one.
        assert (run["state"], run["result"], run.get("written")) == (state, *((words, None) if state == "completed" else (None, words)))
        assert show(ben, chat)["runs"] == [] and half not in " ".join(texts(ben, chat))


def test_asking_lumen_is_an_ordinary_task_of_the_asking_person(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    key = str(uuid.uuid4())
    first = ok(asks(anna, chat, "@Lumen wann ist Abfahrt?", key))
    assert ok(asks(anna, chat, "@Lumen wann ist Abfahrt?", key)) == first  # the same sending once more
    task, = turns(anna)
    message = show(anna, chat)["messages"][-1]
    assert (task["kind"], task["state"], task["watched"], task["prompt"]) == (
        "assistant", "queued", True, "@Lumen wann ist Abfahrt?\n\n(Gefragt im Chat.)")
    assert (str(task["chat_id"]), str(task["message_id"]), message["lumen"]) == (chat, message["id"], False)
    assert task["title"] == "@Lumen wann ist Abfahrt?"  # in the lists, her words
    run, = show(anna, chat)["runs"]
    assert (run["task"], run["message"], run["state"], run["question"], run["sent"]) == (
        str(task["id"]), message["id"], "queued", None, False)
    assert show(ben, chat)["runs"] == [] and "@Lumen wann ist Abfahrt?" in texts(ben, chat)

    # "Nur ich": nothing goes into the chat, and nobody else is told.
    before = texts(ben, chat)
    key = str(uuid.uuid4())
    alone = ok(asks_alone(anna, chat, "Was habe ich Ben versprochen?", key))
    assert ok(asks_alone(anna, chat, "Was habe ich Ben versprochen?", key)) == alone and len(turns(anna)) == 2
    assert texts(ben, chat) == before and show(ben, chat)["runs"] == []
    run = show(anna, chat)["runs"][-1]
    assert (run["task"], run["message"], run["question"]) == (alone["task"], None, "Was habe ich Ben versprochen?")

    # Whoever is not in the chat can neither ask into it nor ask from it.
    assert asks(cleo, chat, "@Lumen was steht da?").status_code == 404
    assert asks_alone(cleo, chat, "Was steht da?").status_code == 404
    assert turns(cleo) == [] and texts(ben, chat) == before
    with connection(cleo.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_runs").fetchone()["n"] == 0


def test_a_run_waiting_for_the_provider_says_so_in_her_chat_column(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen leg es ab"))
    with connection() as db:
        db.execute("UPDATE tasks SET state='queued',engine_trace=%s WHERE actor_id=%s",
                   (Json(dict(provider=dict(state="waiting", message="Grenze erreicht"))), anna.id))
    run = show(anna, chat)["runs"][0]
    # Only that it waits, so that her yes can be given: what the provider wrote stays in the run's own view.
    assert run["state"] == "queued" and run["engine_trace"] == dict(provider=dict(state="waiting"))


def test_where_others_read_along_lumen_reaches_only_what_they_share(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Der Türcode ist 4711"))  # before Cleo
    private = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    ok(send(anna, private, "Cleo bekommt ein Fahrrad"))
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    ok(send(ben, chat, "Abfahrt um acht"))
    ok(asks(anna, chat, "@Lumen fass zusammen"))
    public = claimed(turns(anna)[-1]["id"])

    offered = {row["name"] for row in tool_dispatch.catalogue(public)}
    assert {"lumen_chat_read", "lumen_chat_write"} <= offered and not offered & set(PERSONAL)
    assert heard(public) == ["Abfahrt um acht", "@Lumen fass zusammen"]  # nothing Cleo never saw
    assert tool_dispatch.invoke(public, "lumen_chat_read", dict(query="Türcode")) == {"hits": []}
    for arguments in (dict(chat=private), dict(chat=private, query="Fahrrad")):
        assert "nur der Chat" in refused(public, "lumen_chat_read", arguments)
    assert "nur der Chat" in refused(public, "lumen_chat_write", dict(chat=private, text="Hallo"))
    for name in PERSONAL:
        refused(public, name, {})

    # "Nur ich", and any other run of hers: all of her chats, as she sees them.
    alone = claimed(ok(asks_alone(anna, chat, "Was habe ich vor?"))["task"])
    elsewhere = running_task(anna.account, tools_enabled=True)
    for task in (alone, elsewhere):
        assert set(PERSONAL) <= {row["name"] for row in tool_dispatch.catalogue(task)}
        assert heard(task, chat=chat)[0] == "Der Türcode ist 4711"
        assert heard(task, chat=private) == ["Cleo bekommt ein Fahrrad"]
        listed = tool_dispatch.invoke(task, "lumen_chat_read", {})["chats"]
        assert {row["chat"]: row["name"] for row in listed} == {chat: "Gartenhaus", private: "Ben"}
        hit, = tool_dispatch.invoke(task, "lumen_chat_read", dict(query="fahrrad"))["hits"]
        assert (hit["chat"], hit["from"], hit["own"]) == (private, "Anna", True)

    # Cleo is not in the other chat: her own runs get nothing of it.
    hers = running_task(cleo.account, tools_enabled=True)
    assert "Fahrrad" not in str(tool_dispatch.invoke(hers, "lumen_chat_read", dict(query="Fahrrad")))
    refused(hers, "lumen_chat_read", dict(chat=private))
    refused(hers, "lumen_chat_write", dict(chat=private, text="Hallo ihr"))
    assert texts(anna, private) == ["Cleo bekommt ein Fahrrad"] and waiting(cleo, hers) == []


def test_her_memory_is_given_along_only_where_nobody_reads_along(people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    anna.client.post("/api/documents", json=dict(
        kind="memory", title="Abfahrt", body="Vor der Abfahrt heimlich die Torte holen", confirmed=True)).raise_for_status()
    given = []
    monkeypatch.setattr(native_worker, "respond", lambda task, context, *_: given.append(str(context)) or "Gut.")
    ok(asks(anna, chat, "@Lumen wann ist Abfahrt?"))
    execute(turns(anna)[-1]["id"])
    execute(ok(asks_alone(anna, chat, "Wann ist Abfahrt?"))["task"])
    assert "Torte" not in given[0] and "Torte" in given[1], given


def test_nothing_is_sent_without_her_yes(people):
    anna, ben, cleo = people
    chat = group(ben, anna)
    task = running_task(anna.account, tools_enabled=True)
    asked = tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Ich bringe Brot mit, @Ben."))
    assert asked["sent"] is False and texts(ben, chat) == []
    parked(task)
    row, = waiting(anna, task)
    assert (row["body"], row["chat"], row["device_name"]) == ("Ich bringe Brot mit, @Ben.", chat, "Gartenhaus")
    # Her yes, nobody else's.
    assert decide(ben, task, row["id"], True).status_code in (403, 404, 409) and texts(ben, chat) == []
    ok(decide(anna, task, row["id"], True))
    assert decide(anna, task, row["id"], True).status_code == 409
    message = show(ben, chat)["messages"][-1]
    assert (message["text"], message["sender"], message["lumen"], message["mentions"]) == (
        "Ich bringe Brot mit, @Ben.", anna.id, True, [ben.id])
    assert texts(ben, chat) == ["Ich bringe Brot mit, @Ben."]

    declined = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(declined, "lumen_chat_write", dict(chat=chat, text="Doch kein Brot"))
    parked(declined)
    ok(decide(anna, declined, waiting(anna, declined)[0]["id"], False))
    assert texts(ben, chat) == ["Ich bringe Brot mit, @Ben."]

    # Out of the chat before her yes: nothing goes out.
    late = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(late, "lumen_chat_write", dict(chat=chat, text="Zu spät"))
    parked(late)
    request = waiting(anna, late)[0]["id"]
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    assert decide(anna, late, request, True).status_code == 404
    assert texts(ben, chat) == ["Ich bringe Brot mit, @Ben."]


@pytest.mark.parametrize("answer,step", [
    ("allowed", None), ("declined", "declined"), ("waiting", "proposed"), ("expired", "expired"), ("changed", "failed"),
    ("unreachable", "failed")])
def test_the_steps_of_a_run_count_a_plan_by_her_answer_and_not_by_the_receipt_that_asked(people, answer, step):
    """A plan (a message, a mark, an invitation) returns at once: its receipt says `completed` the moment it asks. The page of
    the run counts "Ausgeführt" from the receipt unless the step says what became of the plan, as it does for a held change
    (`acts`). A plan she declined, that lapsed or that waits is not executed; only her yes makes it so."""
    anna, ben, _ = people
    chat = group(anna, ben)
    task = running_task(anna.account, tools_enabled=True)
    assert tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Ich bringe Brot mit."))["sent"] is False
    parked(task)
    request, = [row["id"] for row in waiting(anna, task)]
    if answer in ("allowed", "declined"):
        ok(decide(anna, task, request, answer == "allowed"))
    elif answer != "waiting":
        with connection() as db:
            db.execute("UPDATE assistant_tool_calls SET decision_state=%s WHERE id=%s", (answer, request))
    rows = ok(anna.client.get(f"/api/tasks/{task['id']}/tools"))
    # The words the page already knows for a held change (`acts`): the page counts "Ausgeführt" only where there is none.
    # A question that ran out never arrives as completed, also where a phone knows nothing of `step`.
    state = "expired" if step == "expired" else "completed"
    assert [(row["name"], row["state"], row["step"]) for row in rows] == [("lumen_chat_write", state, step)]


def test_the_run_waits_for_her_yes_and_hears_how_it_went(people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen sag allen, dass es um acht losgeht"))
    identity = turns(anna)[-1]["id"]
    prompts = []

    def model(turn, *_):
        prompts.append(turn["prompt"])
        if len(prompts) == 1:
            # Through the run's own tool connection, as the engine calls it.
            assert value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, text="Um acht geht es los."), 2))["sent"] is False
            return "Ich habe die Nachricht vorbereitet."
        return "Gesendet."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(identity)
    run, = show(anna, chat)["runs"]
    assert (run["state"], run["sent"], run["waits_for_part"]) == ("waiting_approval", False, False)
    assert run["asked"]  # another revision for each time it asks: the page reads its card anew
    with connection() as db:
        notice = db.execute("SELECT title,body FROM notifications WHERE task_id=%s", (identity,)).fetchone()
    assert notice["title"] == "Eine Nachricht wartet auf deine Erlaubnis"
    # Where, and the words she is asked about: her own list shows them, the phone's hint says only that there is a question.
    assert "in „Gartenhaus“" in notice["body"] and "„Um acht geht es los.“" in notice["body"]
    task = turns(anna)[-1]
    ok(decide(anna, task, waiting(anna, task)[0]["id"], True))
    assert texts(ben, chat)[-1] == "Um acht geht es los."
    # The engine's session of the waiting run, which the scripted model leaves none of.
    keep(folder(tmp_path, anna.account, identity))
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    execute(identity, generation=turns(anna)[-1]["generation"])
    assert "she allowed it and the message has been sent" in prompts[1], prompts
    run, = show(anna, chat)["runs"]
    assert (run["state"], run["sent"], run["result"]) == ("completed", True, "Gesendet.")


@pytest.mark.parametrize("says", [True, False])
def test_what_follows_her_answer_is_what_the_plan_says_and_the_server_knows_no_kind_of_plan(people, monkeypatch, tmp_path, says):
    """Stage „planfelder“: The Mitteilung while the run waits (`notice`) and what the run hears of her yes (`outcome`) are read
    from the plan: other words in the plan are what is said, and `{more}` and `{until}` are filled in by the server. A plan that
    says nothing (a row from before) announces nothing and tells the run nothing, and breaks nothing: the page still knows that
    the message was sent, from the chat itself."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(asks(anna, chat, "@Lumen sag allen, dass es um acht losgeht"))
    identity = turns(anna)[-1]["id"]
    prompts = []

    def model(turn, *_):
        prompts.append(turn["prompt"])
        if len(prompts) == 1:
            assert value(call(turn["_native"], "lumen_chat_write", dict(chat=chat, text="Um acht geht es los."), 2))["sent"] is False
            with connection() as db:
                plan = db.execute("SELECT confirmation FROM assistant_tool_calls WHERE task_id=%s", (identity,)).fetchone()["confirmation"]
                # Every plan says it all: the one of a message names the chat where it goes and what is told of each answer.
                assert plan["notice"]["title"] == "Eine Nachricht wartet auf deine Erlaubnis" and "„Gartenhaus“" in plan["notice"]["body"]
                assert "{more}" in plan["notice"]["body"] and "{until}" in plan["notice"]["body"]
                assert sorted(plan["outcome"]) == ["allowed", "declined", "expired"] and "effect" not in plan
                if says:
                    other = dict(notice=dict(title="Wartet", body="Zwei Wörter{more}, Frist {until}."),
                                 outcome=dict(allowed="ERLAUBT-TEXT", declined="ABGELEHNT-TEXT", expired="ABGELAUFEN-TEXT"))
                    db.execute("UPDATE assistant_tool_calls SET confirmation=confirmation||%s::jsonb WHERE task_id=%s",
                               (json.dumps(other), identity))
                else:
                    db.execute("UPDATE assistant_tool_calls SET confirmation=confirmation-'notice'-'outcome' WHERE task_id=%s", (identity,))
            return "Vorbereitet."
        return "Gesendet."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(identity)
    with connection() as db:
        notice = db.execute("SELECT title,body FROM notifications WHERE task_id=%s", (identity,)).fetchone()
    if says:
        assert notice["title"] == "Wartet"
        assert re.fullmatch(r"Zwei Wörter, Frist \d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}\.", notice["body"]), notice
    else:
        assert notice is None
    task = turns(anna)[-1]
    assert task["state"] == "waiting_approval"
    ok(decide(anna, task, waiting(anna, task)[0]["id"], True))
    assert texts(ben, chat)[-1] == "Um acht geht es los."
    keep(folder(tmp_path, anna.account, identity))
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    execute(identity, generation=turns(anna)[-1]["generation"])
    assert "she allowed it" not in prompts[1] and ("ERLAUBT-TEXT" in prompts[1]) is says, prompts
    run, = show(anna, chat)["runs"]
    assert (run["state"], run["sent"], run["result"]) == ("completed", True, "Gesendet.")


def finished(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Gern.' WHERE id=%s", (identity,))


def asks_after(who, chat, words, after):
    return who.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=str(uuid.uuid4()), prompt=words, after=after))


def test_a_question_before_the_history_continues_the_latest_private_turn(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(asks_alone(anna, chat, "Zug?"))["task"]
    finished(first)
    other = ok(asks_alone(ben, chat, "Anderes Gespräch"))["task"]
    finished(other)
    body = dict(key=str(uuid.uuid4()), prompt="Und zurück?", continue_latest=True)
    task = ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=body))["task"]
    assert str(next(t for t in turns(anna) if str(t["id"]) == task)["parent_id"]) == first
    assert ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=body))["task"] == task


def test_a_question_to_herself_continues_her_conversation_and_never_one_others_read(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(asks_alone(anna, chat, "Was braucht mich?"))["task"]
    finished(first)
    second = ok(asks_after(anna, chat, "Und sonst?", first))["task"]
    rows = {str(row["id"]): row for row in turns(anna)}
    assert str(rows[second]["parent_id"]) == first
    assert rows[second]["conversation_id"] == rows[first]["conversation_id"] and rows[second]["message_id"] is None
    # Continued already: a new conversation, not an error and not a second branch.
    third = ok(asks_after(anna, chat, "Noch etwas?", first))["task"]
    assert {str(row["id"]): row for row in turns(anna)}[third]["parent_id"] is None
    # A deleted conversation is not continued either; the question is still asked.
    finished(third)
    with connection() as db:
        db.execute("UPDATE tasks SET conversation_deleted=true WHERE id=%s", (third,))
    fourth = ok(asks_after(anna, chat, "Und jetzt?", third))["task"]
    assert {str(row["id"]): row for row in turns(anna)}[fourth]["parent_id"] is None
    # The answer to a question the others read along is no start for one she asks herself, and neither is a
    # question of somebody else.
    ok(asks(anna, chat, "@Lumen wann?"))
    public = next(row["id"] for row in turns(anna) if row["message_id"])
    finished(public)
    assert asks_after(anna, chat, "Und privat?", str(public)).status_code == 422
    assert asks_after(ben, chat, "Zeig mir das", first).status_code == 422


def test_what_lumen_reads_says_how_her_answer_shows_the_source(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Angebot kommt Freitag."))
    ok(asks_alone(anna, chat, "Was ist passiert?"))
    task = claimed(turns(anna)[-1]["id"])
    link = f"/?app=chat&chat={chat}&message=n"
    assert link in tool_dispatch.invoke(task, "lumen_chat_read", {"chat": chat})["sources"]
    assert "message=n" in tool_dispatch.invoke(task, "lumen_chat_read", {"query": "Angebot"})["sources"]
    # What the messages do not say is marked as unsure, and a correction is kept in her memory.
    said = tool_dispatch.invoke(task, "lumen_chat_read", {"chat": chat})["sources"]
    assert "unsure" in said and "who can clear it up" in said and "lumen-memory" in said


def test_her_yes_binds_the_message_lumen_answers_and_the_file_it_sends(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Wann kommt das Angebot?"))
    number = show(anna, chat)["messages"][-1]["seq"]
    plan = drive(anna, "Angebot.txt", b"Preis")

    def asked(**more):
        task = running_task(anna.account, tools_enabled=True)
        assert tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Hier ist es.", **more))["sent"] is False
        parked(task)
        return task, waiting(anna, task)[0]

    task, row = asked(answers_number=number, file=plan["id"])
    assert row["lines"] == [dict(label="Antwort auf", text="Ben: Wann kommt das Angebot?"), dict(label="Datei", text="Angebot.txt")]
    assert (row["title"], row["together"], row["chat"] is not None) == ("Nachricht in „Gartenhaus“ senden?", True, True)
    ok(decide(anna, task, row["id"], True))
    message = show(ben, chat)["messages"][-1]
    assert (message["text"], message["quote"]["text"], message["file"]["name"], message["lumen"]) == (
        "Hier ist es.", "Wann kommt das Angebot?", "Angebot.txt", True)

    # Somebody else's file and a number of no message do not even ask.
    other = running_task(anna.account, tools_enabled=True)
    foreign = drive(ben, "Bens.txt", b"x")
    assert "nicht senden" in refused(other, "lumen_chat_write", dict(chat=chat, text="x", file=foreign["id"]))
    assert "gibt es nicht" in refused(other, "lumen_chat_write", dict(chat=chat, text="x", answers_number=999))
    # A file changed after she was asked: nothing goes out.
    sent = len(texts(ben, chat))
    late, row = asked(file=plan["id"])
    ok(anna.client.patch(f"/api/files/{plan['id']}", json=dict(name="Neu.txt", revision=plan["revision"], trashed=False)))
    assert decide(anna, late, row["id"], True).status_code == 404
    assert len(texts(ben, chat)) == sent


def test_a_message_card_asked_before_the_one_card_still_sends_with_her_yes(people):
    """The card of before (the long title, `quote`, `file`, no lines or note) is listed with what it has and is sent as it
    was with her yes; `chat` stays on it (the installed desktop reads it)."""
    anna, ben, _ = people
    chat = group(anna, ben)
    task = running_task(anna.account, tools_enabled=True)
    assert tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Bis Samstag!"))["sent"] is False
    parked(task)
    card, = waiting(anna, task)
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET confirmation=(confirmation-'lines'-'note'-'together')||%s::jsonb WHERE id=%s",
                   ('{"title": "Nachricht in „Gartenhaus“ senden"}', card["id"]))
    old, = waiting(anna, task)
    assert (old["title"], old["lines"], old["note"], old["together"], old["body"]) == (
        "Nachricht in „Gartenhaus“ senden", [], None, False, "Bis Samstag!")
    assert old["chat"] == chat and old["device_name"] == "Gartenhaus"
    ok(decide(anna, task, old["id"], True))
    assert show(ben, chat)["messages"][-1]["text"] == "Bis Samstag!"


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_where_others_read_along_no_connected_service_of_hers_is_reached(people, monkeypatch, peer, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    anna, ben, _ = people
    chat = group(anna, ben)
    service = ok(anna.client.post("/api/services/mcp", json=dict(
        id=str(uuid.uuid4()), revision=0, title="Synthetic MCP", url=peer["origin"] + "/mcp",
        headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True)))
    seen = []

    def model(turn, *_):
        offered = list(turn["_native"].get("remote_mcp") or {})
        seen.append((len(offered), relay(rust_server, service, turn)))
        return "Gut."

    monkeypatch.setattr(native_worker, "respond", model)
    ok(asks(anna, chat, "@Lumen was sagt der Dienst?"))
    execute(str(turns(anna)[-1]["id"]))
    execute(ok(asks_alone(anna, chat, "Was sagt der Dienst?"))["task"])
    (public, denied), (hers, reached) = seen
    assert (public, denied) == (0, 403), "others read along: neither offered nor called"
    assert hers == 1 and reached != 403, "with „Nur ich“ it is hers as before"
    # A guest reading along is a reader too.
    since = ok(anna.client.post(f"{CHATS}/{chat}/guests/preview", json=dict(name="Frau Keller")))["since"]
    ok(anna.client.post(f"{CHATS}/{chat}/guests", json=dict(name="Frau Keller", since=since)))
    ok(asks(anna, chat, "@Lumen und jetzt?"))
    execute(str(turns(anna)[-1]["id"]))
    assert seen[-1] == (0, 403), "with a guest along: neither offered nor called"


def replies(who, chat, words, key=None, **more):
    """An answer typed outside the chat page, as the iPhone sends it from a hint: the server reads whether it asks Lumen."""
    return who.client.post(f"{CHATS}/{chat}/messages",
                           json=dict(text=words, reply_to=None, key=key or str(uuid.uuid4()), ask_alone=True) | more)


def test_a_reply_from_outside_the_page_asks_lumen_by_the_pages_rule(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    words = ["@Lumen wann?", "Frag (@LUMEN)!", "Ben, @lumen, bitte", "a@lumen.de", "@Lumenkraft", "@lumen-x",
             "_@lumen", "@lumen_", "ö@lumen", "Lumen, wann?"]
    source = (Path(__file__).resolve().parents[1] / "web/src/chat-lumen.tsx").read_text(encoding="utf-8")
    rule = re.search(r"asksLumen = \(text: string\) => /(.+)/iu\.test\(text\)", source).group(1)
    script = "const [rule, words] = process.argv.slice(1).map(x => JSON.parse(x));" \
             "console.log(JSON.stringify(words.map(w => new RegExp(rule, 'iu').test(w))))"
    page = json.loads(subprocess.run(["node", "-e", script, json.dumps(rule), json.dumps(words)],
                                     capture_output=True, text=True, check=True).stdout)
    assert True in page and False in page
    assert ["task" in ok(replies(anna, chat, text)) for text in words] == page
    # The text under her words is written in both places: what the page stops saying, the server must stop saying too.
    assert 'fill("Gefragt im Chat „{0}“ (Chat-Kennung {1}).", title, chat)' in source
    assert '"Die Antwort sehe nur ich."' in source


def test_a_reply_that_asks_lumen_is_a_question_to_herself(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Kommst du?"))
    before = texts(ben, chat)
    notices = mitteilungen(anna)
    key = str(uuid.uuid4())
    first = ok(replies(anna, chat, "@Lumen wann ist Abfahrt?", key))
    assert list(first) == ["task"] and ok(replies(anna, chat, "@Lumen wann ist Abfahrt?", key)) == first
    task, = turns(anna)
    assert (str(task["id"]), str(task["chat_id"]), task["message_id"], task["parent_id"]) == (first["task"], chat, None, None)
    assert task["prompt"] == (f"@Lumen wann ist Abfahrt?\n\n(Gefragt im Chat „Gartenhaus“ (Chat-Kennung {chat}). "
                              "Die Antwort sehe nur ich.)")
    assert task["title"] == "@Lumen wann ist Abfahrt?"
    # Nobody else is told. Asking in private does not read the chat, even from a notification.
    assert texts(ben, chat) == before and show(ben, chat)["runs"] == []
    assert listed(anna)[chat]["unread"] == 1 and mitteilungen(anna) == notices

    # Her conversation from this chat goes on as in the page: not while it runs, then from the newest.
    second = ok(replies(anna, chat, "@Lumen und zurück?"))["task"]
    assert {str(row["id"]): row for row in turns(anna)}[second]["parent_id"] is None
    finished(second)
    third = ok(replies(anna, chat, "@Lumen und morgen?"))["task"]
    assert str({str(row["id"]): row for row in turns(anna)}[third]["parent_id"]) == second

    # One to one the chat goes by the other person's name, and the text under her words is in her language.
    private = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    with connection() as db:
        db.execute("INSERT INTO sync_preferences(user_id,profile) VALUES(%s,'{\"language\":\"en\"}')", (anna.id,))
    there = ok(replies(anna, private, "@Lumen what did he want?"))["task"]
    assert {str(row["id"]): row for row in turns(anna)}[there]["prompt"] == (
        f"@Lumen what did he want?\n\n(Asked in the chat “Ben” (chat ID {private}). Only I see the answer.)")

    # Only words are a question: what carries something or quotes is refused and not dropped.
    quoted = show(anna, chat)["messages"][-1]["id"]
    assert replies(anna, chat, "@Lumen und das?", reply_to=quoted).status_code == 422


def test_a_phone_without_the_right_to_ask_writes_and_does_not_ask(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    phone = SimpleNamespace(client=mobile(anna.account))
    with connection() as db:
        db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'tasks') WHERE user_id=%s AND kind='mobile'",
                   (anna.id,))
    before = texts(ben, chat)
    assert replies(phone, chat, "@Lumen wann?").status_code == 403
    assert texts(ben, chat) == before and turns(anna) == []
    ok(replies(phone, chat, "Ja, bis gleich"))
    assert texts(ben, chat)[-1] == "Ja, bis gleich"


@pytest.mark.parametrize("areas", [("chat",), ("chat", "tasks")], ids=["without tasks", "with tasks"])
def test_the_right_to_ask_holds_for_a_chat_window_of_a_desktop_too(people, areas):
    # Here and not on top: that file takes its helpers from this one.
    from test_chat_devices import desktop_of
    from test_desktop_app_scopes import app_client
    _, user, device, native, carl = desktop_of("Carl", areas)
    window = SimpleNamespace(client=app_client(native, user, device, "chat"))
    chat = group(carl, people[1])
    answer = replies(window, chat, "@Lumen wann?")
    if "tasks" in areas:
        assert list(ok(answer)) == ["task"] and len(turns(carl)) == 1
    else:
        assert answer.status_code == 403 and turns(carl) == []
    assert "@Lumen wann?" not in texts(carl, chat)


def asked(who, chat, words):
    """Her run for a question to @Lumen that stands in the chat."""
    ok(asks(who, chat, words))
    return claimed(turns(who)[-1]["id"])


def lent(task, chat):
    """The messages of the chat that name something one may read, as `(number, references)`."""
    rows = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"]
    return [(row["number"], row["readable"]) for row in rows if "readable" in row]


def lock_for_lumen(who, title, chat, read=True):
    note = ok(who.client.post("/api/documents", json=dict(
        kind="note", title=title, body="Nur dort", ai_allowed=False, operation_id=str(uuid.uuid4()))))
    ok(who.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Schau " + title, reply_to=None, key=str(uuid.uuid4()), links=[dict(kind="note", id=note["id"], read=read)])))
    return note


def named(references):
    """Without the ids a receipt is found by once the thing is deleted for good."""
    assert all(len(row["things"]) == 1 for row in references)
    return [{key: value for key, value in row.items() if key != "things"} for row in references]


def test_lumen_reads_what_is_let_be_read_and_a_note_locked_for_lumen_in_that_chat_only(people):
    anna, ben, _ = people
    chat, other = group(anna, ben), group(ben, anna, name="Küche")
    lock_for_lumen(anna, "Gesperrt", chat)
    lock_for_lumen(anna, "Nur ein Verweis", chat, read=False)

    # Asked in this chat, the others reading along or for oneself: named with number and place, and read.
    here = asked(ben, chat, "@Lumen was steht da?")
    [(number, references)] = lent(here, chat)
    assert named(references) == [dict(item=1, kind="note", title="Gesperrt")]
    got = tool_dispatch.invoke(here, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    assert (got["title"], got["text"], got["kind"], got["number"], got["item"]) == ("Gesperrt", "Nur dort", "note", number, 1)
    assert lent(claimed(ok(asks_alone(ben, chat, "Was steht da?"))["task"]), chat) == [(number, references)]

    # The lock stands everywhere else: an ordinary run of the same person, and one that started in another chat.
    for task in (running_task(ben.account, tools_enabled=True), claimed(ok(asks_alone(ben, other, "Was steht da?"))["task"])):
        assert lent(task, chat) == []
        said = str(tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat)))
        assert "Nur dort" not in said and "Gesperrt" not in said.replace("Schau Gesperrt", "")
        refused(task, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    # A place without its number names nothing, nor does a number or a place that holds nothing. A number alone is the
    # thread of that message (`test_chat_threads.py`).
    for arguments in (dict(chat=chat, item=1), dict(chat=chat, number=number, item=2),
                      dict(chat=chat, number=number + 1, item=1)):
        refused(here, "lumen_chat_read", arguments)

    # A note Lumen may read anyway is read from any run of who may read it there.
    open_note = ok(anna.client.post("/api/documents", json=dict(
        kind="note", title="Offen", body="Für alle", ai_allowed=True, operation_id=str(uuid.uuid4()))))
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="", reply_to=None, key=str(uuid.uuid4()), links=[dict(kind="note", id=open_note["id"], read=True)])))
    elsewhere = running_task(ben.account, tools_enabled=True)
    [(second, references)] = lent(elsewhere, chat)
    assert named(references) == [dict(item=1, kind="note", title="Offen")]
    assert tool_dispatch.invoke(elsewhere, "lumen_chat_read", dict(chat=chat, number=second, item=1))["text"] == "Für alle"


def test_lumen_reads_every_kind_that_is_let_be_read(inbox_target, people):
    from test_chat_guests import invite  # these modules import this one
    from test_chat_links import READABLE, readable
    anna, ben, cleo = people
    chat = group(anna, ben)
    wanted, links = [], []
    for kind in READABLE:
        thing, title, words, fields, _ = readable(anna, kind)
        ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
            text="", reply_to=None, key=str(uuid.uuid4()), links=[dict(kind=kind, id=thing["id"], read=True)])))
        links.append(dict(kind=kind, id=thing["id"], read=True))
        wanted.append((kind, title, words, fields))
    here = asked(ben, chat, "@Lumen was steht da?")
    rows = lent(here, chat)
    assert [named(references) for _, references in rows] == [[dict(item=1, kind=kind, title=title)] for kind, title, _, _ in wanted]
    for (number, _), (kind, title, words, fields) in zip(rows, wanted):
        got = tool_dispatch.invoke(here, "lumen_chat_read", dict(chat=chat, number=number, item=1))
        assert (got["kind"], got["title"], got["number"], got["item"]) == (kind, title, number, 1), got
        assert all(word in got["text"] for word in words), got
        assert fields.items() <= got["fields"].items(), got

    # Somebody reads along who does not see them, one who joined later and then a guest: nothing of any kind.
    secrets = [word for _, title, words, _ in wanted for word in (title, *words)]
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    visited = group(anna, ben, name="Mit Gast")
    invite(anna, visited)
    for link in links:
        ok(anna.client.post(f"{CHATS}/{visited}/messages", json=dict(
            text="", reply_to=None, key=str(uuid.uuid4()), links=[link])))
    for where in (chat, visited):
        there = asked(ben, where, "@Lumen und jetzt?")
        assert lent(there, where) == []
        said = tool_dispatch.invoke(there, "lumen_chat_read", dict(chat=where))
        said = json.dumps(said, ensure_ascii=False)
        assert not [word for word in secrets if word in said], said
        numbers = [number for number, _ in rows] if where == chat else [
            row["number"] for row in tool_dispatch.invoke(there, "lumen_chat_read", dict(chat=where))["messages"]]
        for number in numbers:
            refused(there, "lumen_chat_read", dict(chat=where, number=number, item=1))


def test_lumen_reads_nothing_lent_that_somebody_reading_along_does_not_see(people):
    from test_chat_guests import invite  # that module imports this one
    anna, ben, cleo = people
    chat = group(anna, ben)
    lock_for_lumen(anna, "Vorher", chat)
    early = asked(ben, chat, "@Lumen was steht da?")
    [(number, _)] = lent(early, chat)
    refused(early, "lumen_chat_read", dict(chat=chat, number=number, item=1, offset=1))  # a note comes whole
    # Somebody joined: the answer stands where they read, so nothing from before them.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    after = asked(ben, chat, "@Lumen und jetzt?")
    assert lent(after, chat) == []
    refused(after, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    # A guest reads along: neither content nor title.
    guests = group(anna, ben, name="Mit Gast")
    lock_for_lumen(anna, "Intern", guests)
    invite(anna, guests)
    lock_for_lumen(anna, "Danach", guests)
    public = asked(ben, guests, "@Lumen was steht da?")
    assert lent(public, guests) == []
    everything = str(tool_dispatch.invoke(public, "lumen_chat_read", dict(chat=guests)))
    assert "Nur dort" not in everything
    number = [row["number"] for row in tool_dispatch.invoke(public, "lumen_chat_read", dict(chat=guests))["messages"]
              if row.get("text") == "Schau Danach"][0]
    refused(public, "lumen_chat_read", dict(chat=guests, number=number, item=1))


def test_lumen_reads_a_lent_file_and_says_what_it_could_not_read(people):
    from test_chat_links import end, lend  # that module imports this one
    anna, ben, _ = people
    chat = group(anna, ben)
    offer = drive(anna, "Angebot.txt", b"Dach: 12000 Euro")
    data = drive(anna, "Daten.bin", bytes(range(256)), "application/octet-stream")
    long = drive(anna, "Lang.txt", "".join(f"Zeile {n:06} mit Text\n" for n in range(25000)).encode())
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Schau", reply_to=None, key=str(uuid.uuid4()),
        links=[lend("file", offer), lend("file", data), lend("file", long)])))
    run = claimed(ok(asks_alone(ben, chat, "Was kostet das Dach?"))["task"])
    [(number, references)] = lent(run, chat)
    assert [(row["item"], row["kind"], row["title"]) for row in references] == [
        (1, "file", "Angebot.txt"), (2, "file", "Daten.bin"), (3, "file", "Lang.txt")]

    def said(item, **more):
        return tool_dispatch.invoke(run, "lumen_chat_read", dict(chat=chat, number=number, item=item, **more))

    got = said(2)
    assert "contents have not been read" in got["text"] and "Daten.bin" in got["text"], got
    # A long file comes as Drive's files are read: one portion of the reader per call, on with `offset`, to its end.
    got = said(3)
    parts = [got["text"]]
    while got["next_offset"] is not None:
        got = said(3, offset=got["next_offset"])
        parts.append(got["text"])
    assert len(parts) > 6 and "".join(parts) == "".join(f"Zeile {n:06} mit Text\n" for n in range(25000))
    # An offset goes on with one file that is read: not with a listing, not where nothing was read.
    refused(run, "lumen_chat_read", dict(chat=chat, offset=1))
    refused(run, "lumen_chat_read", dict(chat=chat, number=number, item=2, offset=1))
    got = said(1)
    assert (got["title"], got["text"], got["fields"], got["next_offset"]) == (
        "Angebot.txt", "Dach: 12000 Euro", dict(mime="text/plain", size=16, updated=got["updated"]), None)
    # What a run read of it is read again until she ends it.
    receipt = receipt_of(run, "lumen_chat_read")
    finished(run["id"])
    later = running_task(ben.account, tools_enabled=True)
    assert "12000 Euro" in again(later, run["conversation_id"], receipt)
    ok(end(anna, chat, last(anna, chat)["id"], offer, "file"))
    assert "12000 Euro" not in again(running_task(ben.account, tools_enabled=True), run["conversation_id"], receipt)


def test_a_file_replaced_while_lumen_reads_it_is_told_by_the_version_that_was_read(people, monkeypatch, tmp_path):
    held, go = tmp_path / "held", tmp_path / "go"
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(tmp_path / "held-reader.py", before="import time\n"
        f"open({str(held)!r}, 'w').close()\n"
        f"while not os.path.exists({str(go)!r}): time.sleep(.02)")))
    from test_chat_links import lend  # that module imports this one
    anna, ben, _ = people
    chat = group(anna, ben)
    plan = drive(anna, "Plan.txt", b"Alte Fassung")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Schau", reply_to=None, key=str(uuid.uuid4()), links=[lend("file", plan)])))
    run = claimed(ok(asks_alone(ben, chat, "Was steht darin?"))["task"])
    [(number, _)] = lent(run, chat)

    def said():
        return tool_dispatch.invoke(run, "lumen_chat_read", dict(chat=chat, number=number, item=1))

    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(said)
        try:
            deadline = time.monotonic() + 15
            while not held.exists():
                assert time.monotonic() < deadline and not call.done(), "the reading did not start"
                time.sleep(.02)
            ok(anna.client.post("/api/files", data=dict(replaces=plan["id"]),
                                files={"file": ("Plan.txt", b"Neue Fassung", "text/plain")}))
        finally:
            go.touch()
        old = call.result(30)
    # The words are the old ones, the card is the new one: `fields.updated` says which the words are.
    assert old["text"] == "Alte Fassung" and old["fields"]["updated"] != old["updated"], old
    new = said()
    assert new["text"] == "Neue Fassung" and new["fields"]["updated"] == new["updated"] != old["fields"]["updated"], new


def test_a_later_portion_without_its_bookmark_says_to_start_over(people, monkeypatch, tmp_path):
    lost = tmp_path / "lost"
    # The reader that runs out of its time, as it does when a long PDF is read from its first page again.
    monkeypatch.setenv("LUMEN_READER_SANDBOX", str(reader_launcher(
        tmp_path / "slow-reader.py", before=f"if os.path.exists({str(lost)!r}): os.kill(os.getpid(), 9)")))
    from test_chat_links import lend  # that module imports this one
    anna, ben, _ = people
    chat = group(anna, ben)
    scan = drive(anna, "Akte.pdf", pdf(), "application/pdf")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Schau", reply_to=None, key=str(uuid.uuid4()), links=[lend("file", scan)])))
    run = claimed(ok(asks_alone(ben, chat, "Was steht darin?"))["task"])
    [(number, _)] = lent(run, chat)
    lost.touch()
    said = refused(run, "lumen_chat_read", dict(chat=chat, number=number, item=1, offset=1))
    assert "offset 0" in said, said


def attached(who, chat, file, read=True, voice=None, links=()):
    """A message with a file of her own, as a page sends it that showed who reads it."""
    body = dict(text="", reply_to=None, key=str(uuid.uuid4()), file=file["id"], voice=voice, links=list(links))
    ok(who.client.post(f"{CHATS}/{chat}/messages", json=body | (dict(read=True) if read else {})))
    return last(who, chat)


def access(who, chat, message, method="POST"):
    return who.client.request(method, f"{CHATS}/{chat}/messages/{message}/access",
                              json=dict(kind="attachment", id=message))


def files_of(task, chat):
    """What a run may read of the messages, as `{number: [(item, kind, title)]}`."""
    return {number: [(row["item"], row["kind"], row["title"]) for row in references]
            for number, references in lent(task, chat)}


def test_lumen_reads_an_attached_file_its_sender_lets_be_read(people):
    from test_chat import news, withdraw  # this module imports others of its names above
    anna, ben, cleo = people
    chat, other = group(anna, ben), group(ben, cleo, name="Küche")
    offer = drive(anna, "Angebot.txt", b"Dach: 12000 Euro")
    silent = attached(anna, chat, drive(anna, "Still.txt", b"Nicht fuer Lumen"), read=False)
    sent = attached(anna, chat, offer)
    voice = attached(anna, chat, drive(anna, "Ton.wav", b"RIFF0000WAVE", "audio/wav"), voice=3)
    notes = [ok(anna.client.post("/api/documents", json=dict(
        kind="note", title=f"Notiz {n}", body="x", ai_allowed=True, operation_id=str(uuid.uuid4()))))
        for n in range(10)]
    full = attached(anna, chat, drive(anna, "Voll.txt", b"Alles voll"),
                    links=[dict(kind="note", id=note["id"], read=True) for note in notes])
    # A newer version in Drive after sending: the chat got the one that was sent, and so does Lumen.
    ok(anna.client.post("/api/files", data=dict(replaces=offer["id"]),
                        files={"file": ("Angebot.txt", b"Dach: 99999 Euro", "text/plain")}))
    run = claimed(ok(asks_alone(ben, chat, "Was kostet das Dach?"))["task"])
    seen = files_of(run, chat)
    assert seen[sent["seq"]] == [(11, "file", "Angebot.txt")]
    assert silent["seq"] not in seen and voice["seq"] not in seen
    assert [row[0] for row in seen[full["seq"]]] == list(range(1, 12)) and seen[full["seq"]][-1] == (11, "file", "Voll.txt")

    def said(task, message, item=11):
        return tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat, number=message["seq"], item=item))

    got = said(run, sent)
    # The version that was sent, by its own date, not the newer one in Drive.
    with connection() as db:
        then = db.execute("SELECT updated FROM files WHERE id=%s", (offer["id"],)).fetchone()["updated"]
    assert datetime.fromisoformat(got["fields"].pop("updated")) == then
    assert (got["kind"], got["title"], got["text"], got["fields"]) == (
        "file", "Angebot.txt", "Dach: 12000 Euro", dict(mime="text/plain", size=16))
    receipt = receipt_of(run, "lumen_chat_read")
    assert said(run, full)["text"] == "Alles voll"
    for message in (silent, voice):
        refused(run, "lumen_chat_read", dict(chat=chat, number=message["seq"], item=11))
    # Nothing but `lumen_chat_read` gives its words.
    assert ben.client.get(f"{CHATS}/{chat}/messages/{sent['id']}/things/attachment/{offer['id']}").status_code == 404
    # A run whose answer others read in another chat reads nothing of it.
    elsewhere = asked(ben, other, "@Lumen und dort?")
    refused(elsewhere, "lumen_chat_read", dict(chat=chat, number=sent["seq"], item=11))
    finished(run["id"])

    # What was sent without the sentence is read once she lets it be read, and only she can.
    assert access(ben, chat, silent["id"]).status_code == 404
    assert access(anna, chat, voice["id"]).status_code == 404
    before = last(anna, chat)["seq"]
    ok(access(anna, chat, silent["id"]))
    assert [row["file"]["read"] for row in news(ben, chat, before)["changed"] if row["id"] == silent["id"]] == [True]
    second = claimed(ok(asks_alone(ben, chat, "Nochmal."))["task"])
    assert said(second, silent)["text"] == "Nicht fuer Lumen"
    assert "Nicht fuer Lumen" in again(second, second["conversation_id"], receipt_of(second, "lumen_chat_read"))
    held = receipt_of(second, "lumen_chat_read")
    finished(second["id"])
    assert access(ben, chat, silent["id"], "DELETE").status_code == 404
    ok(access(anna, chat, silent["id"], "DELETE"))
    third = claimed(ok(asks_alone(ben, chat, "Jetzt?"))["task"])
    assert silent["seq"] not in files_of(third, chat)
    refused(third, "lumen_chat_read", dict(chat=chat, number=silent["seq"], item=11))
    assert "Nicht fuer Lumen" not in again(third, second["conversation_id"], held)

    # Taken back or in her trash it is gone. A run that had read it cannot go on then, so fresh ones ask.
    held_then = claimed(ok(asks_alone(ben, chat, "Und das Angebot?"))["task"])
    assert "12000 Euro" in again(held_then, run["conversation_id"], receipt)
    ok(withdraw(anna, chat, sent["id"]))
    trashed = drive(anna, "Weg.txt", b"Weg damit")
    gone = attached(anna, chat, trashed)
    ok(anna.client.patch(f"/api/files/{trashed['id']}", json=dict(name="Weg.txt", revision=trashed["revision"], trashed=True)))
    after = claimed(ok(asks_alone(ben, chat, "Noch da?"))["task"])
    assert not {sent["seq"], gone["seq"]} & set(files_of(after, chat))
    for message in (sent, gone):
        refused(after, "lumen_chat_read", dict(chat=chat, number=message["seq"], item=11))
    assert "12000 Euro" not in again(after, run["conversation_id"], receipt)


def test_an_attached_file_is_not_read_past_a_late_joiner_or_a_guest_and_goes_on_only_with_the_sentence(people):
    from test_chat_guests import invite  # that module imports this one
    anna, ben, cleo = people
    chat = group(anna, ben)
    plan = drive(anna, "Plan.txt", b"Der Plan")
    sent = attached(anna, chat, plan)

    def forward(to, read):
        ok(anna.client.post(f"{CHATS}/{chat}/messages/{sent['id']}/forward",
                            json=dict(to=to, key=str(uuid.uuid4())) | (dict(read=True) if read else {})))
        return last(anna, to)

    open_one, closed = group(anna, cleo, name="Offen"), group(anna, cleo, name="Zu")
    copy, mute = forward(open_one, True), forward(closed, False)
    there = claimed(ok(asks_alone(cleo, open_one, "Was steht da?"))["task"])
    # Her own Drive has that name already: the copy carries another one.
    assert files_of(there, open_one) == {copy["seq"]: [(11, "file", copy["file"]["name"])]}
    assert tool_dispatch.invoke(there, "lumen_chat_read", dict(chat=open_one, number=copy["seq"], item=11))["text"] == "Der Plan"
    quiet = claimed(ok(asks_alone(cleo, closed, "Was steht da?"))["task"])
    assert files_of(quiet, closed) == {}
    refused(quiet, "lumen_chat_read", dict(chat=closed, number=mute["seq"], item=11))
    # Somebody joined: the answer stands where they read, so nothing from before them.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    late = asked(ben, chat, "@Lumen und jetzt?")
    assert files_of(late, chat) == {}
    refused(late, "lumen_chat_read", dict(chat=chat, number=sent["seq"], item=11))
    # A guest reads along: Lumen reads nothing of it.
    guests = group(anna, ben, name="Mit Gast")
    invite(anna, guests)
    shown = attached(anna, guests, plan)
    public = asked(ben, guests, "@Lumen was steht da?")
    assert files_of(public, guests) == {}
    refused(public, "lumen_chat_read", dict(chat=guests, number=shown["seq"], item=11))
    # Asked „Nur ich“, the answer is hers alone and no guest reads it: she reads it, as she reads a reference there.
    private = claimed(ok(asks_alone(ben, guests, "Was steht da?"))["task"])
    assert files_of(private, guests) == {shown["seq"]: [(11, "file", "Plan.txt")]}


def receipt_of(task, name):
    with connection() as db:
        return str(db.execute("SELECT id FROM assistant_tool_calls WHERE task_id=%s AND name=%s "
                              "ORDER BY created DESC,id DESC LIMIT 1", (task["id"], name)).fetchone()["id"])


def again(task, conversation, receipt):
    """What `task` gets when it reads that receipt of an earlier conversation, as one text; a refusal as its words."""
    try:
        got = tool_dispatch.invoke(task, "lumen_conversation_read",
                                   dict(view="call", conversation=str(conversation), id=receipt))
    except HTTPException as error:
        return str(error.detail)
    return json.dumps(got, ensure_ascii=False)


def test_what_a_run_read_and_who_can_read_it_again_later(people):
    from test_chat import last
    from test_chat_links import end  # that module imports this one
    anna, ben, cleo = people
    chat, other = group(anna, ben), group(ben, cleo, name="Küche")
    secret = "KENNWORT-DACH-4711"
    body = "".join(f"Zeile {n}: {'x' * 60}\n" for n in range(400)) + secret
    plan = ok(anna.client.post("/api/documents", json=dict(
        kind="note", title="Geheimplan", body=body, ai_allowed=False, operation_id=str(uuid.uuid4()))))
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Schau", reply_to=None, key=str(uuid.uuid4()), links=[dict(kind="note", id=plan["id"], read=True)])))
    message = last(ben, chat)["id"]

    # The asking run reads on in its own cut result and goes on working, though the note is none of his.
    first = claimed(ok(asks_alone(ben, chat, "Was steht da?"))["task"])
    [(number, _)] = lent(first, chat)
    got = tool_dispatch.execute(first, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    assert got["truncated"] and secret not in got["text"]
    text, offset = got["text"], got["offset"]
    while offset is not None:
        part = tool_dispatch.invoke(first, "lumen_conversation_read", dict(view="call", id=got["call"], offset=offset))
        text, offset = text + part["text"], part["next_offset"]
    assert secret in text and lent(first, chat)
    conversation, receipt = first["conversation_id"], got["call"]
    finished(first["id"])

    # Every other run of his, ordinary or asked from another chat, reads nothing of it while it is still let be read.
    for task in (running_task(ben.account, tools_enabled=True),
                 claimed(ok(asks_alone(ben, other, "Was stand da?"))["task"])):
        assert "Zeile" not in again(task, conversation, receipt)
        for arguments in (dict(view="search", query="Was steht da"),
                          dict(view="calls", conversation=str(conversation))):
            try:
                said = json.dumps(tool_dispatch.invoke(task, "lumen_conversation_read", arguments), ensure_ascii=False)
            except HTTPException as error:
                said = str(error.detail)
            assert not [word for word in ("Zeile", secret, "Geheimplan", receipt) if word in said], said

    # A second question from the same chat may read it; what it got that way is judged the same, at any remove.
    second = claimed(ok(asks_alone(ben, chat, "Lies nochmal."))["task"])
    assert "Zeile 0" in again(second, conversation, receipt)
    chained = receipt_of(second, "lumen_conversation_read")
    finished(second["id"])
    third = claimed(ok(asks_alone(ben, chat, "Und du?"))["task"])
    assert "Zeile 0" in again(third, second["conversation_id"], chained)
    finished(third["id"])
    assert "Zeile" not in again(running_task(ben.account, tools_enabled=True), second["conversation_id"], chained)

    # Where others read along, no other conversation of his is opened, in this chat or in one with somebody else.
    def openly():
        for where in (chat, other):
            public = asked(ben, where, "@Lumen was stand da?")
            for arguments in (dict(view="search", query="Was steht da"),
                              dict(view="calls", conversation=str(conversation)),
                              dict(view="call", conversation=str(conversation), id=receipt)):
                try:
                    got = json.dumps(tool_dispatch.invoke(public, "lumen_conversation_read", arguments),
                                     ensure_ascii=False)
                except HTTPException as error:
                    got = str(error.detail)
                assert "Zeile" not in got and secret not in got, got
            finished(public["id"])

    openly()
    # After the ending nobody gets it: no later question from this chat, not her following one, no ordinary run.
    ok(end(anna, chat, message, plan))
    openly()
    for task in (running_task(ben.account, tools_enabled=True),
                 claimed(ok(asks_alone(ben, chat, "Nochmal?"))["task"]),
                 claimed(ok(asks_after(ben, chat, "Weiter?", str(first["id"])))["task"])):
        for where, what in ((conversation, receipt), (second["conversation_id"], chained)):
            assert "Zeile" not in again(task, where, what)


def test_what_lumen_read_of_any_kind_is_read_again_until_it_ends(inbox_target, people):
    from test_chat import last
    from test_chat_links import READABLE, end, readable  # that module imports this one
    anna, ben, _ = people
    chat = group(anna, ben)
    for kind in READABLE:
        thing, _, words, _, _ = readable(anna, kind)
        ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
            text="", reply_to=None, key=str(uuid.uuid4()), links=[dict(kind=kind, id=thing["id"], read=True)])))
        message = last(ben, chat)["id"]
        run = claimed(ok(asks_alone(ben, chat, "Was steht da?"))["task"])
        number = lent(run, chat)[-1][0]
        tool_dispatch.invoke(run, "lumen_chat_read", dict(chat=chat, number=number, item=1))
        receipt = receipt_of(run, "lumen_chat_read")
        finished(run["id"])
        # Not closed to Lumen: another run reads it again as it could read it afresh, and only so long.
        assert words[0] in again(running_task(ben.account, tools_enabled=True), run["conversation_id"], receipt), kind
        ok(end(anna, chat, message, thing, kind))
        assert words[0] not in again(running_task(ben.account, tools_enabled=True), run["conversation_id"], receipt), kind


def answered(identity, result):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result=%s,lease_until=NULL WHERE id=%s", (result, identity))


def said_to(identity, words):
    """What she adds while the run works (`task_control::say`), once the model has read it."""
    with connection() as db:
        db.execute("UPDATE tasks SET said=said||jsonb_build_array(jsonb_build_object('key',%s::text,'text',%s::text,"
                   "'at',clock_timestamp(),'read',true)) WHERE id=%s", (str(uuid.uuid4()), words, identity))


def test_a_sent_conversation_is_read_as_far_as_it_went_when_she_sent_it(people):
    from test_chat import last, listed
    from test_chat_links import lend, links, post, read, ref
    anna, ben, cleo = people
    home, there = group(anna, ben), group(ben, cleo, name="Küche")
    first = claimed(ok(asks_alone(ben, home, "Wie planen wir das Dach?"))["task"])
    answered(first["id"], "So planen wir das Dach.")
    thing = dict(id=str(first["conversation_id"]))
    # She sends it while a turn of it runs: that turn belongs to it, its answer too.
    running = claimed(ok(asks_after(ben, home, "Und die Gauben?", str(first["id"])))["task"])
    said_to(running["id"], "VORHER: auch die Rinne.")
    ok(post(ben, home, lend("conversation", thing)))
    message = last(ben, home)["id"]
    ok(post(ben, home, ref("conversation", thing)))
    old = last(ben, home)["id"]
    said_to(running["id"], "SPAET-Zuruf")
    answered(running["id"], "Zwei Gauben.")
    second = claimed(ok(asks_after(ben, home, "SPAET-Frage, nur ich", str(running["id"])))["task"])
    answered(second["id"], "SPAET-Antwort")
    # A wake writes there later: a turn like any other.
    running_task(ben.account, conversation_id=first["conversation_id"], parent_id=second["id"], state="completed",
                 title="SPAET-Wecker", result="SPAET-gemeldet", engine_trace=Json(dict(woken=True)))

    def seen(who, chat, message):
        got = ok(read(who, chat, message, thing, "conversation"))
        card = links(who, chat, message)[0]
        assert card["title"] == got["title"]
        return got["title"], got["text"]

    title, text = seen(anna, home, message)
    assert title == "Und die Gauben?"
    for words in ("> Wie planen wir das Dach?", "So planen wir das Dach.", "> Und die Gauben?", "VORHER", "Zwei Gauben."):
        assert words in text, text
    assert "SPAET" not in text + json.dumps([show(anna, home), listed(anna)], ensure_ascii=False)
    # Her Lumen reads what she reads, in the list of the chat and the thing itself.
    here = asked(anna, home, "@Lumen was steht da?")
    [(number, [reference])] = lent(here, home)
    assert reference["title"] == "Und die Gauben?"
    got = tool_dispatch.invoke(here, "lumen_chat_read", dict(chat=home, number=number, item=1))
    assert "SPAET" not in json.dumps(got) and "Zwei Gauben." in got["text"]
    # The sender sees her conversation whole, in her own app.
    assert links(ben, home, message)[0]["title"] == "SPAET-Wecker"

    # Forwarded, it goes no further than in the message she passes on: what she asked for herself since stays hers.
    ok(ben.client.post(f"{CHATS}/{home}/messages/{message}/forward", json=dict(to=there, key=str(uuid.uuid4()), read=True)))
    forwarded = last(cleo, there)["id"]
    running_task(ben.account, conversation_id=first["conversation_id"], state="completed", title="DANACH?",
                 result="DANACH.")
    title, text = seen(cleo, there, forwarded)
    assert title == "Und die Gauben?" and "Zwei Gauben." in text and "SPAET" not in text and "DANACH" not in text
    assert seen(anna, home, message)[0] == "Und die Gauben?"
    # „Hier lesen lassen“ under an older message shows it as it was with that message.
    ok(ben.client.post(f"{CHATS}/{home}/messages/{old}/access", json=ref("conversation", thing)))
    title, text = seen(anna, home, old)
    assert title == "Und die Gauben?" and "SPAET" not in text
    # Sent once more, the same chat holds it twice, each as far as it went.
    ok(post(ben, home, lend("conversation", thing)))
    again_ = last(ben, home)["id"]
    assert seen(anna, home, again_)[0] == "DANACH?" and seen(anna, home, message)[0] == "Und die Gauben?"


def follows(who, chat, after=None):
    """Her next question to herself and the turn it goes on from."""
    response = asks_after(who, chat, "Und?", after) if after else asks_alone(who, chat, "Was steht im Plan?")
    task = ok(response)["task"]
    parent = next(row["parent_id"] for row in turns(who) if str(row["id"]) == task)
    return task, str(parent) if parent else None


def next_question(who, chat, way, after):
    """Her next question to herself: from the page, or an answer from a hint of the iPhone, which goes on from her
    newest such turn here by itself."""
    if way == "page":
        return follows(who, chat, after)
    task = ok(replies(who, chat, "@Lumen und jetzt?"))["task"]
    parent = next(row["parent_id"] for row in turns(who) if str(row["id"]) == task)
    return task, str(parent) if parent else None


@pytest.mark.parametrize("way", ["page", "reply"])
def test_a_question_to_herself_goes_on_after_a_run_that_used_her_memory(people, way):
    anna, ben, _ = people
    chat = group(anna, ben)
    memory = ok(ben.client.post("/api/documents", json=dict(
        kind="memory", title="Büro", body="Dachgeschoss", confirmed=True, operation_id=str(uuid.uuid4()))))
    first = claimed(follows(ben, chat)[0])
    tool_dispatch.invoke(first, "lumen_memory_read", dict(id=memory["id"]))
    answered(first["id"], "Gelesen.")
    assert next_question(ben, chat, way, str(first["id"]))[1] == str(first["id"])


@pytest.mark.parametrize("way", ["page", "reply"])
def test_a_question_to_herself_begins_anew_once_her_conversation_cannot_go_on(people, way):
    from test_chat import last
    from test_chat_links import end, lend, post
    anna, ben, _ = people
    chat = group(anna, ben)
    plan = ok(anna.client.post("/api/documents", json=dict(
        kind="note", title="Geheimplan", body="ROT", ai_allowed=False, operation_id=str(uuid.uuid4()))))
    ok(post(anna, chat, lend("note", plan)))
    message = last(ben, chat)["id"]

    # A turn that asked a connected service: only the running task can ask whether that still stands, so this is
    # no reason to begin anew, and what stands behind it is judged all the same.
    def looked(identity):
        task = claimed(identity)
        [(number, _)] = lent(task, chat)
        return task, number

    def service(identity):
        with connection() as db:
            assert db.execute("UPDATE assistant_tool_calls SET source_revisions=source_revisions||"
                              "'{\"_remote_mcp\":{}}' WHERE id=(SELECT id FROM assistant_tool_calls WHERE task_id=%s "
                              "ORDER BY created,id LIMIT 1)", (identity,)).rowcount == 1

    first, number = looked(follows(ben, chat)[0])
    service(first["id"])
    answered(first["id"], "Nachgesehen.")
    second, parent = follows(ben, chat, str(first["id"]))
    assert parent == str(first["id"])
    answered(second, "Weiter.")

    third, number = looked(follows(ben, chat)[0])
    tool_dispatch.invoke(third, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    service(third["id"])
    answered(third["id"], "Da steht ROT.")
    fourth, parent = follows(ben, chat, str(third["id"]))
    assert parent == str(third["id"])
    answered(fourth, "Mai.")
    ok(end(anna, chat, message, plan))

    fifth, parent = next_question(ben, chat, way, fourth)
    assert parent is None
    answered(fifth, "Neu.")
    # The new one goes on like any.
    assert next_question(ben, chat, way, fifth)[1] == fifth


@pytest.mark.parametrize("device", ["chat window", "phone"])
def test_a_question_to_herself_from_a_device_still_goes_on(people, device):
    from test_chat_devices import desktop_of  # that module imports this one
    from test_desktop_app_scopes import app_client
    _, ben, _ = people
    if device == "chat window":
        _, user, seat, native, carl = desktop_of("Carl", ("chat", "tasks"))
        who, asker = carl, SimpleNamespace(client=app_client(native, user, seat, "chat"), id=carl.id)
    else:
        who, asker = ben, SimpleNamespace(client=mobile(ben.account), id=ben.id)
    anna = person("Anna")
    chat = group(anna, who)
    lock_for_lumen(anna, "Dachplan", chat)
    first = claimed(follows(asker, chat)[0])
    [(number, _)] = lent(first, chat)
    tool_dispatch.invoke(first, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    answered(first["id"], "Gelesen.")
    assert follows(asker, chat, str(first["id"]))[1] == str(first["id"])


@pytest.mark.parametrize("change", ["locked", "deleted", "ended", "rewritten"])
def test_what_a_subtask_read_is_a_source_of_the_answer_above_it(people, monkeypatch, tmp_path, change):
    from test_chat import last
    from test_chat_links import end, lend, post
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(native_worker, "run", lambda task, context, check, progress: "Weiter.")
    anna, ben, _ = people
    chat, secret = group(anna, ben), "KENNWORT-DACH-4711"
    plan = ok((anna if change == "ended" else ben).client.post("/api/documents", json=dict(
        kind="note", title="Plan", body=secret, ai_allowed=change != "ended", operation_id=str(uuid.uuid4()))))
    if change == "ended":
        ok(post(anna, chat, lend("note", plan)))
        message = last(ben, chat)["id"]
    first = ok(asks_alone(ben, chat, "Lass das einen Teil lesen."))["task"]
    with connection() as db:
        db.execute("UPDATE tasks SET generation=1,watched=true WHERE id=%s", (first,))
    first = claimed(first)
    tool_dispatch.invoke(first, "lumen_subtask", dict(titel="Lies", auftrag="Lies die Notiz."))
    with connection() as db:
        part = claimed(db.execute("SELECT id FROM tasks WHERE delegated_by=%s", (first["id"],)).fetchone()["id"])
    if change == "ended":
        [(number, _)] = lent(part, chat)
        read = tool_dispatch.invoke(part, "lumen_chat_read", dict(chat=chat, number=number, item=1))
        assert read["text"] == secret
    else:
        assert secret in str(tool_dispatch.invoke(part, "lumen_notes_read", dict(id=plan["id"])))
    answered(part["id"], f"In der Notiz steht {secret}.")
    answered(first["id"], f"Der Teil meldet {secret}.")

    def another():
        # What is closed to Lumen and lent in a chat is read by runs asked from that chat only.
        if change == "ended":
            return claimed(ok(asks_alone(ben, chat, "Was stand da?"))["task"])
        return running_task(ben.account, tools_enabled=True)

    def turn(task=None):
        task = task or another()
        try:
            got = json.dumps(tool_dispatch.invoke(task, "lumen_conversation_read", dict(
                view="turn", conversation=str(first["conversation_id"]), id=str(first["id"]))))
        except HTTPException as error:
            got = str(error.detail)
        return task, got

    if change == "ended":
        assert secret not in turn(running_task(ben.account, tools_enabled=True))[1]
    reading, got = turn()
    assert secret in got
    receipt = receipt_of(reading, "lumen_conversation_read")
    finished(reading["id"])

    if change == "ended":
        ok(end(anna, chat, message, plan))
    elif change == "rewritten":
        # A later wording ends nothing: a subtask's reading never held its run to one version.
        ok(ben.client.patch(f"/api/documents/{plan['id']}", json=dict(revision=1, title="Plan", body="Neu")))
    else:
        with connection() as db:
            db.execute(f"UPDATE documents SET {'ai_allowed=false' if change == 'locked' else 'deleted=true'} "
                       "WHERE id=%s", (plan["id"],))
    stays = change == "rewritten"
    # The answer above the subtask, and what another run had read of it before: both go, or both stay.
    assert (secret in turn()[1]) is stays
    assert (secret in again(another(), reading["conversation_id"], receipt)) is stays
    # Her next question goes on only from an answer that still stands, and its run is judged the same.
    following, parent = follows(ben, chat, str(first["id"]))
    assert parent == (str(first["id"]) if stays else None)
    execute(following)
    with connection() as db:
        row = db.execute("SELECT state,error FROM tasks WHERE id=%s", (following,)).fetchone()
    assert row["state"] == "completed", row


def test_questions_with_attachments_share_the_chat_write_places(people):
    from test_chat_guests import held

    anna, ben, _ = people
    chat = group(anna, ben)
    file = drive(anna, "Offer.txt", b"12000")
    body = dict(key=str(uuid.uuid4()), prompt="How much?", attachments=[
        dict(id=file["id"], kind="file", revision=file["version"], mode="reference")])
    # Hold the chat while the same question arrives once more than there are places to write it.
    places = 16
    with ThreadPoolExecutor(places + 1) as pool, connection() as db:
        held(db, chat)
        questions = [pool.submit(anna.client.post, f"{CHATS}/{chat}/lumen", json=body) for _ in range(places + 1)]
        # Release before the API's two-second lock timeout. Count only writers waiting on this chat.
        deadline = time.monotonic() + 1
        while True:
            waiting = db.execute("SELECT count(*) n FROM pg_locks w JOIN pg_locks held "
                                 "USING (locktype,database,classid,objid,objsubid) WHERE w.locktype='advisory' "
                                 "AND NOT w.granted AND held.pid=pg_backend_pid()").fetchone()["n"]
            if waiting > places or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
    assert waiting == places
    assert len({ok(question.result())["task"] for question in questions}) == 1


def test_her_question_to_herself_takes_what_she_attaches_and_it_stays_hers(people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    offer = drive(anna, "Angebot.txt", b"Dach: 12000 Euro")
    note = ok(anna.client.post("/api/documents", json=dict(
        kind="note", title="Masse", body="Dach 80 Quadratmeter", ai_allowed=True, operation_id=str(uuid.uuid4()))))
    things = [dict(id=offer["id"], kind="file", revision=offer["version"], mode="reference"),
              dict(id=note["id"], kind="note", revision=note["revision"], mode="reference")]
    body = dict(key=str(uuid.uuid4()), prompt="Was kostet das Dach?", attachments=things)
    ask = lambda who, **more: who.client.post(f"{CHATS}/{chat}/lumen", json=body | more)
    # A version that is not the current one is refused like a question in a conversation, and no run begins.
    stale = [things[0] | dict(revision=offer["version"] + 1)]
    assert ask(anna, attachments=stale).status_code == 409 and turns(anna) == []
    # Somebody else in the chat cannot attach her file to his own question.
    assert ask(ben).status_code == 404 and turns(ben) == []
    first = ok(ask(anna))
    task, = turns(anna)
    assert [(row["id"], row["kind"]) for row in task["attachments"]] == [(offer["id"], "file"), (note["id"], "note")]
    run, = show(anna, chat)["runs"]
    assert run["attachments"] == ["Angebot.txt", "Masse"]
    # The run is told of them as a run of a conversation is.
    given = []
    monkeypatch.setattr(native_worker, "respond", lambda task, context, *_: given.append(str(context)) or "Gut.")
    execute(first["task"])
    assert offer["id"] in given[0] and note["id"] in given[0], given
    # Nothing of them is in the chat, and nobody there reads them through it.
    seen = json.dumps(show(ben, chat), ensure_ascii=False)
    assert "Angebot" not in seen and offer["id"] not in seen and "Masse" not in seen
    assert ben.client.get(f"/api/files/{offer['id']}").status_code == 404
    # Her next question goes on from that one, and the run still knows what she attached.
    further = ok(ask(anna, key=str(uuid.uuid4()), prompt="Und die Masse?", after=first["task"], attachments=[]))
    assert str(turns(anna)[-1]["parent_id"]) == first["task"]
    execute(further["task"])
    assert offer["id"] in given[-1], given[-1]
    # Sent once more, the same question answers its run, also when the file is gone by now.
    ok(anna.client.patch(f"/api/files/{offer['id']}", json=dict(name="Angebot.txt", revision=offer["revision"], trashed=True)))
    assert ok(ask(anna)) == first
    assert ask(anna, key=str(uuid.uuid4())).status_code >= 400


def test_a_chat_window_of_a_desktop_attaches_nothing_and_still_asks(people):
    from test_chat_devices import desktop_of
    from test_desktop_app_scopes import app_client
    _, user, device, native, carl = desktop_of("Carl", ["chat", "tasks", "drive"])
    window = app_client(native, user, device, "chat")
    chat = group(carl, people[1])
    offer = drive(carl, "Angebot.txt", b"Dach: 12000 Euro")
    body = dict(key=str(uuid.uuid4()), prompt="Was kostet das Dach?",
                attachments=[dict(id=offer["id"], kind="file", revision=offer["version"], mode="reference")])
    assert window.post(f"{CHATS}/{chat}/lumen", json=body).status_code == 403 and turns(carl) == []
    ok(window.post(f"{CHATS}/{chat}/lumen", json=body | dict(attachments=[])))
    assert len(turns(carl)) == 1


def test_a_question_in_the_chat_reads_the_file_of_its_own_message(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    offer = drive(anna, "Angebot.txt", b"Dach: 12000 Euro")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="@Lumen was kostet das Dach?", reply_to=None, key=str(uuid.uuid4()), file=offer["id"], read=True,
        lumen="@Lumen was kostet das Dach?\n\n(Gefragt im Chat.)")))
    assert "Angebot.txt" in turns(anna)[-1]["prompt"]
    run = claimed(turns(anna)[-1]["id"])
    (number, [reference]), = lent(run, chat)
    said = tool_dispatch.invoke(run, "lumen_chat_read", dict(chat=chat, number=number, item=reference["item"]))
    assert said["text"] == "Dach: 12000 Euro"


def test_a_public_question_names_only_files_lent_to_lumen(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    given = drive(anna, "Grundriss.pdf", b"plan")
    private = drive(anna, "Privat.txt", b"private")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="@Lumen?", key=str(uuid.uuid4()), file=private["id"],
        links=[dict(kind="file", id=given["id"], read=True)], lumen="@Lumen?")))
    task, = turns(anna)
    assert "Grundriss.pdf" in task["prompt"] and "Privat.txt" not in task["prompt"]


def test_no_public_filenames_with_guests(people):
    from test_chat_guests import invite
    anna, ben, _ = people
    chat = group(anna, ben)
    invite(anna, chat)
    linked = drive(anna, "Grundriss.pdf", b"plan")
    attached = drive(anna, "Angebot.txt", b"price")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="@Lumen?", key=str(uuid.uuid4()), file=attached["id"], read=True,
        links=[dict(kind="file", id=linked["id"], read=True)], lumen="@Lumen?")))
    task, = turns(anna)
    assert "Grundriss.pdf" not in task["prompt"] and "Angebot.txt" not in task["prompt"]


@pytest.mark.parametrize("guests", [False, True])
def test_batch_filenames_with_guests_are_checked_when_asking(people, guests):
    from test_chat_guests import invite
    anna, ben, _ = people
    chat = group(anna, ben)
    if guests:
        invite(anna, chat)
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="@Lumen?", key=str(uuid.uuid4()), lumen="@Lumen?", lumen_files=["A.txt", "B.txt"])))
    task, = turns(anna)
    assert all((name in task["prompt"]) == (not guests) for name in ("A.txt", "B.txt"))


def test_what_a_run_read_of_a_lent_note_goes_with_it(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    thing = ok(anna.client.post("/api/documents", json=dict(kind="note", title="zebraaddress", body="words", ai_allowed=True,
                                                            operation_id=str(uuid.uuid4()))))
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="look", reply_to=None, key=str(uuid.uuid4()), links=[dict(kind="note", id=thing["id"], read=True)])))
    task = running_task(anna.account, tools_enabled=True)
    assert "zebraaddress" in json.dumps(tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat)))
    ok(anna.client.delete("/api/documents/" + thing["id"], params=dict(revision=thing["revision"])))
    review = ok(anna.client.post("/api/trash/notes", json=dict(all=True)))
    ok(anna.client.post("/api/trash/notes", json=dict(ids=[i["id"] for i in review["items"]],
                                                       confirmation=review["confirmation"])))
    with connection() as db:
        kept = db.execute("SELECT result::text t FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchone()["t"]
    assert "zebraaddress" not in kept and "readable" in kept
