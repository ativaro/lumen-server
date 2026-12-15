"""`@Lumen` in a chat and the two chat tools (`rust/src/chat.rs`, `chat_tool.rs`, migration 297).

Asking is an ordinary task of the asking person. Where her question stands in the chat the others read along; with
"Nur ich" it is hers alone. Reading and sending are tools of any run of hers, and sending waits for her yes.
"""
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_auth import account
from test_chat import CHATS, group, ok, send, show, texts
from test_run_continuity import folder, keep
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
