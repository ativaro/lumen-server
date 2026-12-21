"""`@Lumen` in a chat and the two chat tools (`rust/src/chat.rs`, `chat_tool.rs`, migration 297).

Asking is an ordinary task of the asking person. Where her question stands in the chat the others read along; with
"Nur ich" it is hers alone. Reading and sending are tools of any run of hers, and sending waits for her yes.
"""
import json
import re
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_auth import account
from test_chat import CHATS, drive, group, ok, send, show, texts
from test_run_continuity import folder, keep
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_rust_subtask import relay
from test_taskexec_tools import call, value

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
    ("allowed", None), ("declined", "declined"), ("waiting", "proposed"), ("expired", "declined"), ("changed", "failed"),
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
    assert [(row["name"], row["state"], row["step"]) for row in rows] == [("lumen_chat_write", "completed", step)]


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
    with connection() as db:
        notice = db.execute("SELECT title,body FROM notifications WHERE task_id=%s", (identity,)).fetchone()
    assert notice["title"] == "Eine Nachricht wartet auf deine Erlaubnis"
    assert "in „Gartenhaus“" in notice["body"] and "Um acht" not in notice["body"]  # where, not what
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
    """Stufe „planfelder“: The Mitteilung while the run waits (`notice`) and what the run hears of her yes (`outcome`) are read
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
