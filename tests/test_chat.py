"""Lumen Chat & Meet, the writing half (`rust/src/chat.rs`, migrations 282, 283, 288 and 290): two or three accounts write
each other.

Membership is the only right. Every case reads as a person would over the API; row security is checked once more
directly in the database for the removed one.
"""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from database import connection
from test_answer_notice import choose
from test_auth import account
from test_request_budget import round_trips

CHATS = "/api/chats"


def person(name):
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET name=%s WHERE id=%s", (name, user["id"]))
    return SimpleNamespace(client=client, id=str(user["id"]), name=name)


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def show(who, chat, **span):
    return ok(who.client.get(f"{CHATS}/{chat}", params=span))


def texts(who, chat):
    return [row["text"] for row in show(who, chat)["messages"] if not row["note"]]


def notes(who, chat):
    return [(row["note"], row["about"]) for row in show(who, chat)["messages"] if row["note"]]


def send(who, chat, text, reply_to=None, key=None):
    return who.client.post(f"{CHATS}/{chat}/messages",
                           json=dict(text=text, reply_to=reply_to, key=key or str(uuid.uuid4())))


def listed(who):
    return {row["id"]: row for row in ok(who.client.get(CHATS))["chats"]}


def changed(who, after=0):
    """The chats this account's event stream says have changed."""
    return [row["payload"]["id"] for row in ok(who.client.get("/api/events", params=dict(after=after)))
            if row["kind"] == "chat.changed"]


def cursor(who):
    rows = ok(who.client.get("/api/events", params=dict(after=0)))
    return max((row["id"] for row in rows), default=0)


def group(owner, *members, name="Gartenhaus"):
    return ok(owner.client.post(CHATS, json=dict(name=name, icon="house", people=[m.id for m in members])))["id"]


def reads(answer, text):
    """Whether an answer says this text to a person. The whole text, never a number out of it: ids and times are random digits
    and hold "4712" now and then (the third group of a UUID starts with 4, so one in 4096 does). And a text with an umlaut stands
    as it is: json.dumps would write it as an escape and never find it."""
    return text in json.dumps(answer, ensure_ascii=False)


def test_random_digits_of_an_id_or_a_time_are_not_a_text_and_an_umlaut_is_found():
    code = "Türcode 4712"
    answer = dict(chats=[dict(id="a3e869b2-1957-4712-8030-038bc895a5ca", created="2026-12-21T10:48:52.471234+01:00", last=None)])
    assert not reads(answer, code)
    assert reads(dict(answer, last=dict(text=code)), code)


def sees_nothing(who, chat, message):
    """No read, no write, not listed, and nothing of it left for them in the database either."""
    for response in (who.client.get(f"{CHATS}/{chat}"), send(who, chat, "darf ich?"),
                     who.client.post(f"{CHATS}/{chat}/read", json=dict(seq=1)),
                     who.client.post(f"{CHATS}/{chat}/members", json=dict(people=[who.id])),
                     who.client.patch(f"{CHATS}/{chat}", json=dict(name="Meins"))):
        assert response.status_code == 404, response.text
    assert chat not in listed(who) and not reads(ok(who.client.get(CHATS)), message)
    with connection(who.id) as db:
        for table, column in (("chats", "id"), ("chat_members", "chat_id"), ("chat_messages", "chat_id")):
            assert db.execute(f"SELECT count(*) AS n FROM {table} WHERE {column}=%s", (chat,)).fetchone()["n"] == 0


def test_a_message_costs_the_database_the_same_however_many_are_told(people):
    """Everybody in the chat is told in one statement: the write holds the chat's lock, and seventy may write at once."""
    anna, ben, cleo = people
    cost = []
    for members in ((ben,), (ben, cleo)):
        chat = group(anna, *members)
        ok(send(anna, chat, "eins"))
        answer = send(anna, chat, "zwei")
        ok(answer)
        cost.append(round_trips(answer))
    assert cost[0] == cost[1], cost


def test_two_accounts_write_each_other_and_a_third_sees_nothing(people):
    anna, ben, cleo = people
    # Names and nothing else of the other accounts.
    others = ok(anna.client.get(f"{CHATS}/people"))["people"]
    assert {row["id"] for row in others} >= {ben.id, cleo.id} and anna.id not in {row["id"] for row in others}
    assert all(set(row) == {"id", "name"} for row in others) and "@" not in json.dumps(others)

    chat = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    # One chat per pair, whoever opens it.
    assert ok(ben.client.post(CHATS, json=dict(person=anna.id)))["id"] == chat
    start = cursor(ben)

    key = str(uuid.uuid4())
    first = ok(send(anna, chat, "Hallo Ben,\nbist du da?", key=key))["seq"]
    assert ok(send(anna, chat, "Hallo Ben,\nbist du da?", key=key))["seq"] == first, "a repeat stores nothing"
    assert changed(ben, start) == [chat]

    row = listed(ben)[chat]
    assert (row["kind"], row["unread"], row["last"]["text"]) == ("direct", 1, "Hallo Ben,\nbist du da?")
    assert ok(ben.client.get(CHATS))["names"][anna.id] == "Anna"
    assert listed(anna)[chat]["unread"] == 0

    seen = show(ben, chat)
    assert [m["text"] for m in seen["messages"]] == ["Hallo Ben,\nbist du da?"] and seen["older"] is False
    mine = {m["id"]: m for m in seen["members"]}
    assert mine[ben.id]["read"] < first <= mine[anna.id]["read"], "sent, not read yet"
    # The sender's page recognises its own pending bubble by the key; nobody else gets it.
    assert show(anna, chat)["messages"][0]["key"] == key and seen["messages"][0]["key"] is None

    before = cursor(anna)
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    assert changed(anna, before) == [chat], "the sender's page learns that it was read"
    assert {m["id"]: m["read"] for m in show(anna, chat)["members"]}[ben.id] == first
    assert listed(ben)[chat]["unread"] == 0
    after = cursor(anna)
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=first)))
    assert changed(anna, after) == [], "reading again changes nothing"

    quoted = seen["messages"][0]["id"]
    ok(send(ben, chat, "Ja!", reply_to=quoted))
    reply = show(anna, chat)["messages"][-1]
    assert reply["quote"] == dict(sender=anna.id, lumen=False, text="Hallo Ben,\nbist du da?", file=None, voice=None, withdrawn=False)
    assert reply["reply"] == quoted
    assert texts(anna, chat) == ["Hallo Ben,\nbist du da?", "Ja!"]
    assert [m["text"] for m in show(anna, chat, after=first)["messages"]] == ["Ja!"]
    assert [m["text"] for m in show(anna, chat, before=reply["seq"])["messages"]] == ["Hallo Ben,\nbist du da?"]

    sees_nothing(cleo, chat, "Hallo Ben")
    assert changed(cleo) == []
    # A direct chat has nothing to manage and nobody leaves it.
    for response in (anna.client.patch(f"{CHATS}/{chat}", json=dict(name="Unsers")),
                     anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])),
                     anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}"),
                     ben.client.delete(f"{CHATS}/{chat}/members/{anna.id}")):
        assert response.status_code == 409, response.text


def test_a_group_is_managed_a_newcomer_reads_from_joining_and_the_removed_sees_nothing(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    old = ok(send(anna, chat, "Vor Cleo"))["seq"]
    assert notes(ben, chat) == [("created", None)]
    assert show(anna, chat)["admin"] and not show(ben, chat)["admin"]
    for response in (ben.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])),
                     ben.client.patch(f"{CHATS}/{chat}", json=dict(name="Meins")),
                     ben.client.delete(f"{CHATS}/{chat}/members/{anna.id}"),
                     ben.client.post(f"{CHATS}/{chat}/members/{ben.id}/admin", json={})):
        assert response.status_code == 403, response.text

    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id, cleo.id, anna.id])))
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert notes(cleo, chat) == [("added", cleo.id)] and texts(cleo, chat) == []
    assert listed(cleo)[chat]["unread"] == 0
    # A reply to something from before she joined does not bring its text along.
    older = show(anna, chat)["messages"]
    hidden = next(m["id"] for m in older if m["seq"] == old)
    ok(send(ben, chat, "Dazu noch", reply_to=hidden))
    seen = show(cleo, chat)["messages"][-1]
    assert seen["reply"] == hidden and seen["quote"] is None and "Vor Cleo" not in json.dumps(show(cleo, chat))
    assert show(anna, chat)["messages"][-1]["quote"]["text"] == "Vor Cleo"
    assert send(cleo, chat, "Zitat", reply_to=hidden).status_code == 400
    # Not even past the API can her view of the history be rewritten.
    with connection(cleo.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("UPDATE chat_members SET since=0 WHERE chat_id=%s AND user_id=%s", (chat, cleo.id))

    ok(anna.client.patch(f"{CHATS}/{chat}", json=dict(name="Gartenfest", icon="leaf")))
    assert listed(cleo)[chat]["name"] == "Gartenfest" and listed(cleo)[chat]["icon"] == "leaf"
    assert [what for what, _ in notes(anna, chat)] == ["created", "added", "renamed", "pictured"]

    start = cursor(ben)
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert changed(ben, start) == [chat], "the removed one's page learns of it"
    ok(send(anna, chat, "Nach Ben"))
    assert changed(ben, start) == [chat], "and of nothing after it"
    sees_nothing(ben, chat, "Nach Ben")
    assert notes(cleo, chat)[-1] == ("removed", ben.id)
    assert ben.id not in {m["id"] for m in show(anna, chat)["members"]}
    assert anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}").status_code == 404

    # Added again, he reads what he had and what comes from now on, not what he missed (`test_chat_return.py`).
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[ben.id])))
    assert texts(ben, chat) == ["Vor Cleo", "Dazu noch"] and notes(ben, chat)[-1] == ("added", ben.id)
    assert "removed" not in [what for what, _ in notes(ben, chat)]

    ok(anna.client.post(f"{CHATS}/{chat}/members/{cleo.id}/admin", json={}))
    assert show(cleo, chat)["admin"] and notes(anna, chat)[-1] == ("admin", cleo.id)
    ok(cleo.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    sees_nothing(anna, chat, "Nach Ben")
    # Anyone may leave.
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    sees_nothing(ben, chat, "Nach Ben")
    assert notes(cleo, chat)[-1] == ("left", ben.id)


def test_co_managing_can_be_taken_back_and_someone_keeps_managing(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(anna.client.post(f"{CHATS}/{chat}/members/{ben.id}/admin", json={}))
    before = cursor(ben)
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}/admin"))
    assert not show(ben, chat)["admin"] and show(anna, chat)["admin"]
    assert changed(ben, before) == [chat]
    assert ben.client.delete(f"{CHATS}/{chat}/members/{anna.id}/admin").status_code == 403
    # The last one who manages stays it, and asking again for someone who does not changes nothing.
    assert anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}/admin").status_code == 409
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}/admin"))
    assert show(anna, chat)["admin"]
    assert anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}/admin").status_code == 404
    ok(anna.client.post(f"{CHATS}/{chat}/members/{ben.id}/admin", json={}))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}/admin"))
    assert not show(anna, chat)["admin"] and show(ben, chat)["admin"]


def test_the_list_brings_the_first_unread_words_that_want_her(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    assert listed(anna)[chat]["call"] is None
    ok(send(ben, chat, "Nur so"))
    assert listed(anna)[chat]["call"] is None
    ok(send(ben, chat, "@Anna bringst du Brot?"))
    ok(send(ben, chat, "@Anna und Butter?"))
    ok(send(ben, direct, "Mach du den Einkauf"))
    ok(send(ben, direct, "Bitte heute"))
    assert (listed(anna)[chat]["call"]["sender"], listed(anna)[chat]["call"]["text"]) == (ben.id, "@Anna bringst du Brot?")
    assert listed(anna)[direct]["call"]["text"] == "Mach du den Einkauf"
    assert listed(ben)[direct]["call"] is None
    ok(anna.client.post(f"{CHATS}/{direct}/read", json=dict(seq=last(anna, direct)["seq"])))
    assert listed(anna)[direct]["call"] is None


def test_when_the_last_manager_leaves_the_oldest_member_takes_over(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    sees_nothing(anna, chat, "Gartenhaus")
    assert show(ben, chat)["admin"] and not show(cleo, chat)["admin"]
    assert notes(cleo, chat)[-2:] == [("admin", ben.id), ("left", anna.id)]
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert show(cleo, chat)["admin"]
    ok(cleo.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    sees_nothing(cleo, chat, "Gartenhaus")


def test_only_real_input_from_a_signed_in_browser(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    other = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    elsewhere = ok(send(anna, other, "Nur zu zweit"))["seq"]
    elsewhere = next(m["id"] for m in show(anna, other)["messages"] if m["seq"] == elsewhere)

    for body in (dict(), dict(person=anna.id), dict(person=str(uuid.uuid4())), dict(person=ben.id, name="x"),
                 dict(name="", icon="house", people=[ben.id]), dict(name="x" * 61, icon="house", people=[ben.id]),
                 dict(name="Gruppe", icon="rocket", people=[ben.id]), dict(name="Gruppe", icon="house", people=[]),
                 dict(name="Gruppe", icon="house", people=[str(uuid.uuid4())])):
        assert anna.client.post(CHATS, json=body).status_code in (400, 422), body
    assert send(anna, chat, "  \n ").status_code == 422 and send(anna, chat, "x" * 8001).status_code == 422
    assert send(anna, chat, "Zitat", reply_to=elsewhere).status_code == 400
    assert send(anna, str(uuid.uuid4()), "ins Leere").status_code == 404
    assert texts(anna, chat) == []

    token = anna.client.headers.pop("X-Lumen-CSRF")
    assert send(anna, chat, "ohne CSRF").status_code == 403
    anna.client.headers["X-Lumen-CSRF"] = token

    # A disabled account is offered to nobody and cannot be added.
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (cleo.id,))
    assert cleo.id not in {row["id"] for row in ok(anna.client.get(f"{CHATS}/people"))["people"]}
    assert anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])).status_code == 400
    assert cleo.client.get(CHATS).status_code == 401

    # A paired device has no chat yet.
    device = str(uuid.uuid4())
    with connection() as db:
        db.execute("INSERT INTO devices(id,user_id,name,token_hash,kind,capabilities) VALUES(%s,%s,'Telefon',%s,'mobile',%s)",
                   (device, ben.id, device, ["tasks"]))
        db.execute("UPDATE sessions SET device_id=%s WHERE user_id=%s", (device, ben.id))
    for response in (ben.client.get(CHATS), ben.client.get(f"{CHATS}/people"), ben.client.get(f"{CHATS}/{chat}"),
                     send(ben, chat, "vom Telefon"), mute(ben, chat), react(ben, chat, str(uuid.uuid4())),
                     pin(ben, chat, str(uuid.uuid4())),
                     ben.client.get(f"{CHATS}/{chat}/messages/{uuid.uuid4()}/file")):
        assert response.status_code == 403, response.text


def last(who, chat):
    return show(who, chat)["messages"][-1]


def react(who, chat, message, sign="👍", on=True):
    return who.client.post(f"{CHATS}/{chat}/messages/{message}/reactions", json=dict(sign=sign, on=on))


def reactions(who, chat):
    return {(row["message"], row["sign"]): row["who"] for row in show(who, chat)["reactions"]}


def test_reactions_belong_to_who_may_read_the_message(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    seq = ok(send(anna, chat, "Fertig!"))["seq"]
    message = last(anna, chat)["id"]
    start = cursor(anna)
    ok(react(ben, chat, message))
    ok(react(ben, chat, message))
    assert changed(anna, start) == [chat], "the same sign again changes nothing"
    ok(react(anna, chat, message))
    ok(react(anna, chat, message, "❤️"))
    assert reactions(ben, chat) == {(message, "👍"): [ben.id, anna.id], (message, "❤️"): [anna.id]}
    # A page that asks only for news still learns of reactions on what it shows.
    news = show(ben, chat, after=seq, **{"from": 1})
    assert news["messages"] == [] and len(news["reactions"]) == 2 and news["names"][anna.id] == "Anna"
    ok(react(ben, chat, message, on=False))
    ok(react(ben, chat, message, "❤️", on=False))
    assert reactions(anna, chat) == {(message, "👍"): [anna.id], (message, "❤️"): [anna.id]}, "only one's own"
    assert react(ben, chat, message, "🚀").status_code == 422
    assert react(ben, chat, str(uuid.uuid4())).status_code == 404

    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert react(cleo, chat, message).status_code == 404 and show(cleo, chat)["reactions"] == []
    ok(react(ben, chat, message))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert react(ben, chat, message, on=False).status_code == 404
    with connection(ben.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_reactions").fetchone()["n"] == 0


def drive(who, name, content, mime="text/plain"):
    return ok(who.client.post("/api/files", files={"file": (name, content, mime)}))


def attach(who, chat, file, text="", voice=None):
    return who.client.post(f"{CHATS}/{chat}/messages",
                           json=dict(text=text, reply_to=None, key=str(uuid.uuid4()), file=file, voice=voice))


def test_a_file_stays_in_the_senders_drive_and_only_the_chat_reads_it(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    plan = drive(anna, "plan.txt", b"Der Plan")
    ok(attach(anna, chat, plan["id"]))
    row = last(ben, chat)
    assert (row["text"], row["voice"], row["file"]) == ("", None, dict(name="plan.txt", mime="text/plain", size=8))
    assert listed(ben)[chat]["last"]["file"]["name"] == "plan.txt"
    url = f"{CHATS}/{chat}/messages/{row['id']}/file"
    got = ben.client.get(url)
    assert got.status_code == 200 and got.content == b"Der Plan", got.text
    assert got.headers["content-disposition"].startswith("attachment") and got.headers["cache-control"] == "no-store"
    assert ben.client.get(url, params=dict(preview=1)).headers["content-disposition"].startswith("inline")
    # It is not part of Ben's Drive, and he cannot pass it on as his own.
    assert ben.client.get(f"/api/files/{plan['id']}/content").status_code in (403, 404)
    assert plan["id"] not in json.dumps(ok(ben.client.get("/api/files")))
    assert attach(ben, chat, plan["id"]).status_code == 400
    ok(send(ben, chat, "Danke", reply_to=row["id"]))
    assert last(anna, chat)["quote"]["file"]["name"] == "plan.txt"

    # A newcomer does not read what was sent before, the removed one nothing any more.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert cleo.client.get(url).status_code == 404
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert ben.client.get(url).status_code == 404
    # In the sender's trash it is gone for the chat too.
    ok(anna.client.patch(f"/api/files/{plan['id']}",
                         json=dict(name="plan.txt", revision=plan["revision"], trashed=True)))
    assert anna.client.get(url).status_code == 404


def test_a_voice_message_is_a_recording_with_its_length(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    take = drive(anna, "Sprachnachricht.wav", b"RIFF0000WAVEfmt ", "audio/wav")
    ok(attach(anna, chat, take["id"], voice=14))
    row = last(ben, chat)
    assert row["voice"] == 14 and row["file"]["mime"] == "audio/wav"
    played = ben.client.get(f"{CHATS}/{chat}/messages/{row['id']}/file", params=dict(preview=1),
                            headers=dict(range="bytes=0-3"))
    assert (played.status_code, played.content, played.headers["content-type"]) == (206, b"RIFF", "audio/wav")
    # A browser that can record small sends AAC in MP4: taken, and handed out under its own kind, in parts.
    small = drive(anna, "Sprachnachricht.m4a", b"\0\0\0\x18ftypM4A ", "audio/mp4")
    ok(attach(anna, chat, small["id"], voice=9))
    row = last(ben, chat)
    assert (row["voice"], row["file"]["mime"]) == (9, "audio/mp4")
    url = f"{CHATS}/{chat}/messages/{row['id']}/file"
    played = ben.client.get(url, params=dict(preview=1), headers=dict(range="bytes=4-7"))
    assert (played.status_code, played.content, played.headers["content-type"]) == (206, b"ftyp", "audio/mp4")
    # Without asking for it to be shown the kind is not said, which is why the player asks.
    assert ben.client.get(url).headers["content-type"] == "application/octet-stream"
    note = drive(anna, "a.txt", b"x")
    for response in (attach(anna, chat, note["id"], voice=3), attach(anna, chat, take["id"], voice=0),
                     attach(anna, chat, take["id"], voice=601), attach(anna, chat, None, "Text", voice=3),
                     attach(anna, chat, None), attach(anna, chat, str(uuid.uuid4()))):
        assert response.status_code in (400, 422), response.text
    assert last(ben, chat)["id"] == row["id"]


def test_arrived_means_a_page_of_the_person_has_loaded_it(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    seq = ok(send(anna, chat, "Da?"))["seq"]

    def state(key):
        return {member["id"]: member[key] for member in show(anna, chat)["members"]}

    assert state("delivered")[ben.id] < seq
    start, own = cursor(anna), cursor(ben)
    assert listed(ben)[chat]["unread"] == 1
    assert changed(ben, own) == [], "the page that fetched it is not told to read everything again"
    assert state("delivered")[ben.id] == seq > state("delivered")[cleo.id] and state("read")[ben.id] < seq
    assert changed(anna, start) == [chat], "the sender's page learns that it arrived"
    after = cursor(anna)
    listed(ben)
    assert changed(anna, after) == []


def test_arrived_and_read_tell_only_whom_they_change_something(people):
    """„angekommen“ and „gelesen“ go to who wrote the message, „gelesen“ also to the reader's own pages. Telling every
    member made each page read the chat again for each of the others."""
    anna, ben, cleo = people
    dora, emil, finn, gina = (person(name) for name in ("Dora", "Emil", "Finn", "Gina"))
    everyone = [anna, ben, cleo, dora, emil, finn, gina]
    chat = group(*everyone)

    def told(action, *more):
        """Whose event stream says that the chat changed, and how often."""
        before = [(who, cursor(who)) for who in [*everyone, *more]]
        action()
        return {who.name: len(found) for who, after in before if (found := changed(who, after))}

    def read(who):
        return lambda: ok(who.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))

    def marks(key):
        return {member["id"]: member[key] for member in show(anna, chat)["members"]}

    # One message to six: seven are told of it, then only Anna that it arrived, then her and the reader that it was read.
    assert told(lambda: ok(send(anna, chat, "An alle"))) == {who.name: 1 for who in everyone}
    first = last(anna, chat)["seq"]
    for who in everyone[1:]:
        assert told(lambda: listed(who)) == {"Anna": 1}, who.name
    assert told(read(ben)) == {"Anna": 1, "Ben": 1}
    assert told(read(cleo)) == {"Anna": 1, "Cleo": 1}
    # What the pages read then is what they showed before: the ticks, the count of unread ones, the Mitteilung.
    assert {value for who, value in marks("delivered").items() if who != anna.id} == {first}
    assert marks("read")[ben.id] == first > marks("read")[dora.id]
    assert [listed(who)[chat]["unread"] for who in (ben, cleo, dora)] == [0, 0, 1]
    assert mitteilungen(ben)[0]["resolved"] and not mitteilungen(dora)[0]["resolved"]

    # A mark that passes messages of two people tells both; what was behind it already tells nobody again.
    ok(send(ben, chat, "Antwort"))
    assert told(lambda: listed(cleo)) == {"Ben": 1}
    assert told(read(cleo)) == {"Ben": 1, "Cleo": 1}
    assert told(read(dora)) == {"Anna": 1, "Ben": 1, "Dora": 1}
    assert told(read(dora)) == {}

    # Never more than before: who left the chat hears nothing of it, although his message is among the ones read.
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert told(read(emil)) == {"Anna": 1, "Emil": 1}
    # A newcomer reads from joining on: nobody's tick moves.
    hans = person("Hans")
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[hans.id])))
    assert told(read(hans), hans) == {"Hans": 1}


def mute(who, chat, muted=True):
    return who.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=muted))


def mitteilungen(who):
    with connection() as db:
        return db.execute("SELECT title,body,kind,read,resolved,push_pending,origin FROM notifications "
                          "WHERE user_id=%s AND origin->>'kind'='chat' ORDER BY id", (who.id,)).fetchall()


def test_a_new_message_is_a_mitteilung_without_its_words_unless_muted(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    choose(ben.client, message="immediate")
    ok(mute(cleo, chat))
    assert listed(cleo)[chat]["muted"] and show(cleo, chat)["muted"] and not show(ben, chat)["muted"]
    assert "muted" not in json.dumps(show(ben, chat)["members"]), "nobody learns who muted"

    ok(send(anna, chat, "Geheimer Wortlaut"))
    [notice] = mitteilungen(ben)
    assert (notice["title"], notice["body"], notice["kind"]) == ("Neue Nachricht in „Gartenhaus“", "Von Anna", "message")
    assert notice["origin"]["id"] == chat and notice["push_pending"] and not notice["read"]
    assert mitteilungen(anna) == [] and mitteilungen(cleo) == []
    assert "Wortlaut" not in json.dumps(ok(ben.client.get("/api/notifications")))
    # Reading the chat settles it; a newer message renews the same one.
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    [notice] = mitteilungen(ben)
    assert notice["read"] and notice["resolved"] and not notice["push_pending"]
    ok(send(anna, chat, "Noch eine"))
    [notice] = mitteilungen(ben)
    assert not notice["read"] and not notice["resolved"] and notice["push_pending"]
    # Writing cannot skip somebody else's unread words, even when answering twice.
    def mark():
        return next(m["read"] for m in listed(ben)[chat]["members"] if m["id"] == ben.id)

    before = mark()
    ok(send(ben, chat, "Bin da"))
    own = ok(send(ben, chat, "Gleich zurück"))["seq"]
    assert mark() == before and listed(ben)[chat]["unread"] == 1
    assert mitteilungen(ben) == [notice] and mitteilungen(anna)[0]["title"] == "Neue Nachricht in „Gartenhaus“"
    # Reading through the other person's message suffices. The two own ones do not count.
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=int(notice["origin"]["item_ref"]))))
    assert mark() < own and listed(ben)[chat]["unread"] == 0 and mitteilungen(ben)[0]["resolved"]
    last_sent = ok(send(ben, chat, "Wieder da"))["seq"]
    assert mark() == last_sent

    ok(mute(cleo, chat, False))
    ok(send(anna, chat, "Für alle"))
    [other] = mitteilungen(cleo)
    # Without a choice of her own it goes to the phone, as a message of a chat of two does.
    assert other["push_pending"] and not other["resolved"]
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    assert mitteilungen(cleo)[0]["resolved"] and mute(cleo, chat).status_code == 404

    direct = ok(anna.client.post(CHATS, json=dict(person=cleo.id)))["id"]
    ok(send(anna, direct, "Nur du"))
    assert (mitteilungen(cleo)[-1]["title"], mitteilungen(cleo)[-1]["body"]) == ("Neue Nachricht von Anna", "")


def edit(who, chat, message, text):
    return who.client.patch(f"{CHATS}/{chat}/messages/{message}", json=dict(text=text))


def withdraw(who, chat, message):
    return who.client.delete(f"{CHATS}/{chat}/messages/{message}")


def resend(who, chat, text, key, changed=False):
    return who.client.post(f"{CHATS}/{chat}/messages", json=dict(text=text, reply_to=None, key=key, changed=changed))


def news(who, chat, after):
    """What a page that has every message up to `after` reads."""
    return show(who, chat, after=after, **{"from": 1})


def told(who):
    """The Mitteilung about something new (the one about being named is another)."""
    return next(row for row in mitteilungen(who) if row["title"].startswith("Neue Nachricht"))


def test_the_sender_changes_an_own_message_and_everyone_who_has_it_reads_it_again(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Wir treffn uns um 7"))
    message = last(anna, chat)["id"]
    ok(send(ben, chat, "Gut", reply_to=message))
    reply = last(anna, chat)["seq"]
    assert news(ben, chat, reply)["changed"] == [] and not last(ben, chat)["edited"]
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=reply)))

    start = cursor(ben)
    ok(edit(anna, chat, message, "Wir treffen uns um 7"))
    assert changed(ben, start) == [chat], "the others' pages learn of it at once"
    # The changed one and the one that quotes it, with the new words.
    page = news(ben, chat, reply)
    first, quoting = page["changed"]
    assert page["messages"] == [] and (first["id"], first["text"], first["edited"]) == (message, "Wir treffen uns um 7", True)
    assert quoting["seq"] == reply and quoting["quote"]["text"] == "Wir treffen uns um 7" and not quoting["edited"]
    assert texts(ben, chat) == ["Wir treffen uns um 7", "Gut"] and "treffn" not in json.dumps(show(ben, chat))
    # Nobody is told again and nothing counts as new.
    assert listed(ben)[chat]["unread"] == 0 and mitteilungen(ben)[0]["resolved"]
    after = cursor(ben)
    ok(edit(anna, chat, message, " Wir treffen uns um 7 "))
    assert changed(ben, after) == [], "the same words change nothing"

    note_row = next(m["id"] for m in show(anna, chat)["messages"] if m["note"])
    assert edit(ben, chat, message, "Meins").status_code == 403
    assert edit(anna, chat, note_row, "Meins").status_code == 404 and edit(anna, chat, str(uuid.uuid4()), "x").status_code == 404
    assert edit(anna, chat, message, "  ").status_code == 422 and edit(anna, chat, message, "x" * 8001).status_code == 422
    assert edit(cleo, chat, message, "Meins").status_code == 404
    with connection(ben.id) as db:
        assert db.execute("UPDATE chat_messages SET body='x' WHERE id=%s", (message,)).rowcount == 0
    # A file keeps its message without words; a voice message has none to change.
    take = drive(anna, "Aufnahme.wav", b"RIFF0000WAVEfmt ", "audio/wav")
    ok(attach(anna, chat, take["id"], voice=3))
    assert edit(anna, chat, last(anna, chat)["id"], "Text dazu").status_code == 422
    ok(attach(anna, chat, drive(anna, "a.txt", b"x")["id"], text="Mit Wörtern"))
    ok(edit(anna, chat, last(anna, chat)["id"], ""))
    assert last(ben, chat)["text"] == "" and last(ben, chat)["file"]["name"] == "a.txt"

    # Changed before it was sent again although the first try had arrived: no second message, the new words.
    key = str(uuid.uuid4())
    seq = ok(resend(anna, chat, "Erster Versuch", key))["seq"]
    assert ok(resend(anna, chat, "Zweiter Versuch", key, changed=True)) == dict(seq=seq, text="Zweiter Versuch")
    assert (last(ben, chat)["text"], last(ben, chat)["edited"]) == ("Zweiter Versuch", True)
    assert ok(resend(anna, chat, "Erster Versuch", key))["seq"] == seq, "a mere repeat changes nothing"
    assert texts(ben, chat).count("Zweiter Versuch") == 1 and "Erster Versuch" not in texts(ben, chat)

    # Who has left changes nothing any more; added again, what came before is not theirs to change either.
    ours = next(m["id"] for m in show(ben, chat)["messages"] if m["text"] == "Gut")
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert edit(ben, chat, ours, "Anders").status_code == 404 and withdraw(ben, chat, ours).status_code == 404
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[ben.id])))
    assert edit(ben, chat, ours, "Anders").status_code == 404 and withdraw(ben, chat, ours).status_code == 404
    assert "Gut" in texts(anna, chat)


def test_taking_back_keeps_the_place_and_nothing_of_what_was_said(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    choose(ben.client, message="immediate")
    plan = drive(anna, "geheimplan.txt", b"Datei bleibt")
    key = str(uuid.uuid4())
    ok(anna.client.post(f"{CHATS}/{chat}/messages",
                        json=dict(text="Geheimer Wortlaut @Ben", reply_to=None, key=key, file=plan["id"])))
    row = last(ben, chat)
    message, url = row["id"], f"{CHATS}/{chat}/messages/{row['id']}/file"
    ok(react(ben, chat, message))
    ok(react(anna, chat, message, "❤️"))
    # Only one's own, and others' signs stay theirs until the message is taken back.
    assert withdraw(ben, chat, message).status_code == 403 and withdraw(cleo, chat, message).status_code == 404
    with connection(ben.id) as db:
        assert db.execute("UPDATE chat_messages SET withdrawn=now(),body='' WHERE id=%s", (message,)).rowcount == 0
    with connection(anna.id) as db:
        assert db.execute("DELETE FROM chat_reactions WHERE message_id=%s AND user_id=%s", (message, ben.id)).rowcount == 0
    ok(send(ben, chat, "Antwort darauf", reply_to=message))
    ok(anna.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    before = last(anna, chat)["seq"]

    start = cursor(ben)
    ok(withdraw(anna, chat, message))
    assert changed(ben, start) == [chat]
    gone, quoting = news(ben, chat, before)["changed"]
    assert (gone["id"], gone["withdrawn"], gone["edited"], gone["text"], gone["file"], gone["reply"], gone["mentions"]) \
        == (message, True, False, "", None, None, [])
    assert quoting["quote"] == dict(sender=anna.id, lumen=False, text="", file=None, voice=None, withdrawn=True)
    assert news(ben, chat, before)["reactions"] == []
    everything = json.dumps([show(ben, chat), ok(ben.client.get(CHATS)), ok(ben.client.get("/api/notifications"))])
    assert "Geheim" not in everything and "geheimplan" not in everything
    with connection() as db:
        kept = db.execute("SELECT body,file,voice,links,reply_to,mentions FROM chat_messages WHERE id=%s", (message,)).fetchone()
        assert kept == dict(body="", file=None, voice=None, links=0, reply_to=None, mentions=[])
        assert db.execute("SELECT count(*) AS n FROM chat_reactions WHERE message_id=%s", (message,)).fetchone()["n"] == 0
    # The chat gives the file to nobody any more; in the sender's Drive it stays.
    assert ben.client.get(url).status_code == 404 and anna.client.get(url).status_code == 404
    assert anna.client.get(f"/api/files/{plan['id']}/content").content == b"Datei bleibt"

    # Again changes nothing, nothing brings it back, nothing more goes onto it. Answering it still works.
    after = cursor(ben)
    ok(withdraw(anna, chat, message))
    assert changed(ben, after) == []
    assert edit(anna, chat, message, "Doch nicht").status_code == 409
    assert react(ben, chat, message).status_code == 404
    assert ok(resend(anna, chat, "Geheimer Wortlaut", key, changed=True)) == dict(seq=gone["seq"])
    assert changed(ben, after) == [] and "Geheim" not in json.dumps(show(ben, chat))
    ok(send(ben, chat, "Was stand da?", reply_to=message))
    assert last(anna, chat)["quote"]["withdrawn"]

    # The last message of the list says so. What nobody has read stops counting, and with nothing else waiting its
    # Mitteilung is settled and no longer goes to the phone.
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    ok(send(anna, chat, "Falscher Chat"))
    wrong = last(ben, chat)["id"]
    ok(send(anna, chat, "Noch falscher"))
    worse = last(ben, chat)["id"]
    assert listed(ben)[chat]["unread"] == 2
    ok(withdraw(anna, chat, wrong))
    assert listed(ben)[chat]["unread"] == 1 and not told(ben)["resolved"], "one still waits"
    ok(withdraw(anna, chat, worse))
    assert listed(ben)[chat]["unread"] == 0 and listed(ben)[chat]["last"]["withdrawn"] and listed(ben)[chat]["last"]["text"] == ""
    assert told(ben)["resolved"] and not told(ben)["push_pending"]


def test_who_is_named_in_a_group_is_told_even_when_they_muted_it(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    choose(cleo.client, message="immediate")
    ok(mute(ben, chat))
    ok(mute(cleo, chat))
    seq = ok(send(anna, chat, "@cleo, kommst du? Post an a@ben.de, ich bin @Anna"))["seq"]
    row = last(cleo, chat)
    assert row["mentions"] == [cleo.id] and show(cleo, chat)["names"][cleo.id] == "Cleo"
    [notice] = mitteilungen(cleo)
    assert (notice["title"], notice["body"]) == ("Anna hat dich in „Gartenhaus“ erwähnt", "")
    assert notice["origin"] == dict(kind="chat", id=chat, item_ref=str(seq), item_id=row["id"]) and notice["push_pending"]
    assert mitteilungen(ben) == [] and mitteilungen(anna) == [], "muted and not named, and oneself: nothing"
    assert listed(cleo)[chat]["mentioned"] and not listed(ben)[chat]["mentioned"]
    ok(cleo.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    assert mitteilungen(cleo)[0]["resolved"] and not listed(cleo)[chat]["mentioned"]

    # Naming someone by changing a message tells them, and nobody a second time; taking the name out settles it.
    ok(send(anna, chat, "Wer bringt Brot?"))
    bread = last(anna, chat)["id"]
    ok(edit(anna, chat, bread, "Wer bringt Brot, @Ben?"))
    [notice] = mitteilungen(ben)
    assert notice["title"] == "Anna hat dich in „Gartenhaus“ erwähnt" and not notice["resolved"]
    assert last(ben, chat)["mentions"] == [ben.id] and mitteilungen(cleo)[0]["resolved"]
    ok(edit(anna, chat, bread, "Wer bringt Brot?"))
    assert mitteilungen(ben)[0]["resolved"] and last(ben, chat)["mentions"] == []

    # A later message does not wipe out the mention, and taking the naming message back settles it.
    ok(mute(ben, chat, False))
    ok(send(anna, chat, "@Ben @Cleo bitte"))
    naming = last(anna, chat)["id"]
    ok(send(cleo, chat, "Bin dabei"))
    waiting = [(row["title"], row["resolved"]) for row in mitteilungen(ben)]
    assert ("Anna hat dich in „Gartenhaus“ erwähnt", False) in waiting and ("Neue Nachricht in „Gartenhaus“", False) in waiting
    ok(withdraw(anna, chat, naming))
    waiting = {row["title"]: row["resolved"] for row in mitteilungen(ben)}
    assert waiting == {"Anna hat dich in „Gartenhaus“ erwähnt": True, "Neue Nachricht in „Gartenhaus“": False}
    assert not listed(ben)[chat]["mentioned"]

    # Only who can read the message: no newcomer for what was written before, nobody who has left, none in a pair.
    old = bread
    dana = person("Dana")
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[dana.id])))
    ok(edit(anna, chat, old, "Wer bringt Brot, @Dana?"))
    assert mitteilungen(dana) == [] and next(m for m in show(ben, chat)["messages"] if m["id"] == old)["mentions"] == []
    ok(cleo.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    ok(send(anna, chat, "Ohne @Cleo"))
    assert last(ben, chat)["mentions"] == []
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    ok(send(anna, direct, "@Ben hallo"))
    assert last(ben, direct)["mentions"] == [] and mitteilungen(ben)[-1]["title"] == "Neue Nachricht von Anna"


def named_notice(who):
    """The Mitteilung that this person was named."""
    return next(row for row in mitteilungen(who) if row["title"].endswith("erwähnt"))


def test_a_corrected_name_tells_whom_it_means_although_they_have_read_the_message(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(send(anna, chat, "Bringst du Brot, @Cleo?"))
    message = last(ben, chat)
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=message["seq"])))
    # The wrong name is put right: taking Cleo's Mitteilung away must not take Ben's new one with it.
    ok(edit(anna, chat, message["id"], "Bringst du Brot, @Ben?"))
    assert not named_notice(ben)["resolved"] and named_notice(cleo)["resolved"]


def test_reading_again_settles_a_name_put_into_words_already_read(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Wer bringt Brot?"))
    message = last(ben, chat)
    read = dict(seq=message["seq"])
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=read))
    ok(edit(anna, chat, message["id"], "Wer bringt Brot, @Ben?"))
    assert not named_notice(ben)["resolved"]
    before = named_notice(ben)
    ok(send(ben, chat, "Unterwegs"))
    assert named_notice(ben) == before
    # The page that shows the new words says "read up to here" once more: nothing moves, the Mitteilung is settled.
    start = cursor(anna)
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=read))
    assert named_notice(ben)["resolved"] and changed(anna, start) == []
    # Whatever is still unread keeps its own.
    ok(send(anna, chat, "@Ben und Butter"))
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=read))
    assert not named_notice(ben)["resolved"]


def pin(who, chat, message, on=True):
    return who.client.post(f"{CHATS}/{chat}/messages/{message}/pin", json=dict(on=on))


def pins(who, chat, **span):
    return [(row["id"], row["text"]) for row in show(who, chat, **span)["pins"]]


def test_anyone_in_the_chat_pins_a_message_for_everyone_who_can_read_it(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Türcode 4711"))
    code = last(anna, chat)["id"]
    ok(send(ben, chat, "Grillen am Freitag"))
    barbecue = last(anna, chat)["id"]
    assert pins(anna, chat) == []
    start = cursor(anna)
    ok(pin(ben, chat, code))
    ok(pin(ben, chat, code))
    assert changed(anna, start) == [chat], "the same pin again changes nothing"
    ok(pin(anna, chat, barbecue))
    assert pins(ben, chat) == [(barbecue, "Grillen am Freitag"), (code, "Türcode 4711")], "the one pinned last first"
    # Also with an answer that holds no messages: a pin may be older than what the page shows.
    seq = last(anna, chat)["seq"]
    assert pins(ben, chat, after=seq) == pins(ben, chat, before=1) == pins(ben, chat)
    assert show(ben, chat, before=1)["names"][anna.id] == "Anna"
    ok(anna.client.patch(f"{CHATS}/{chat}/messages/{code}", json=dict(text="Türcode 4712")))
    assert pins(ben, chat)[1] == (code, "Türcode 4712")
    # Whoever pinned it, anyone there takes it away.
    ok(pin(anna, chat, code, on=False))
    assert pins(ben, chat) == [(barbecue, "Grillen am Freitag")]
    ok(pin(ben, chat, code))

    # A newcomer reads from joining on: no old pin, and none to set on what came before.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert pins(cleo, chat) == [] and not reads(show(cleo, chat), "Türcode 4712")
    assert pin(cleo, chat, code).status_code == 404 and pin(cleo, chat, code, on=False).status_code == 404
    added = next(m["id"] for m in show(anna, chat)["messages"] if m["note"] == "added")
    assert pin(anna, chat, added).status_code == 404 and pin(anna, chat, str(uuid.uuid4())).status_code == 404
    other = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    assert pin(anna, other, code).status_code == 404, "only in its own chat"
    with connection(cleo.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_pins").fetchone()["n"] == 0
        assert db.execute("DELETE FROM chat_pins").rowcount == 0
    with connection(cleo.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("INSERT INTO chat_pins(message_id) VALUES(%s) ON CONFLICT DO NOTHING", (code,))

    # Taken back, a message loses its pin and gets none again.
    ok(ben.client.delete(f"{CHATS}/{chat}/messages/{barbecue}"))
    assert pins(anna, chat) == [(code, "Türcode 4712")] and pin(anna, chat, barbecue).status_code == 404
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM chat_pins WHERE message_id=%s", (barbecue,)).fetchone()["n"] == 0
        # Taken back by a server that does not know pins (a rollout, going back): its pin stays but does not show.
        db.execute("INSERT INTO chat_pins(message_id) VALUES(%s)", (barbecue,))
    assert pins(anna, chat) == [(code, "Türcode 4712")]

    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert pin(ben, chat, code, on=False).status_code == 404
    sees_nothing(ben, chat, "Türcode 4712")
    assert pins(anna, chat) == [(code, "Türcode 4712")], "a pin stays when who set it is gone"

    # A message that is only a file is named by it.
    ok(attach(anna, chat, drive(anna, "adresse.txt", b"Gartenweg 3")["id"]))
    ok(pin(anna, chat, last(anna, chat)["id"]))
    assert show(anna, chat)["pins"][0]["file"]["name"] == "adresse.txt"


def test_every_text_of_the_page_has_an_english_one():
    root = Path(__file__).resolve().parents[1] / "web/src"
    english = json.loads((root / "en.json").read_text())
    import re
    page = "".join((root / name).read_text() for name in ("chat.tsx", "chat-face.tsx", "chat-files-view.tsx", "chat-forward.tsx", "routine-chat.tsx", "chat-links.tsx", "chat-make.tsx", "search.tsx"))
    used = {m[1] for m in re.finditer(r'(?:\btr|\bsay)\(\s*"((?:[^"\\]|\\.)*)"', page)}
    assert used and not sorted(used - set(english))
    server = "".join((root.parents[1] / "rust/src" / name).read_text() for name in ("chat.rs", "chat_forward.rs", "chat_links.rs", "search.rs"))
    details = {m[1] for m in re.finditer(r'ApiError\(\s*StatusCode::\w+,\s*"([^"]+)"', server)}
    assert details and not sorted(details - set(english))


def test_chat_means_people_and_nothing_else():
    """One word per thing: a talk with Lumen is a „Gespräch“, also in Code."""
    root = Path(__file__).resolve().parents[1]
    sources = [*(root / "web/src").glob("*.ts*"), root / "web/src/en.json", *(root / "rust/src").rglob("*.rs")]
    old = ("Code-Chat", "Code chat", "code chat", "offenen Chat", "Im Chat entwickeln")
    assert [(path.name, word) for path in sources for word in old if word in path.read_text()] == []


def test_without_a_choice_every_chat_message_goes_to_the_phone_in_a_group_too(people):
    anna, ben, cleo = people
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    room = group(anna, ben, cleo)

    def settings(**change):
        value = ok(ben.client.get("/api/notifications/delivery"))
        value.update(change)
        return ok(ben.client.put("/api/notifications/delivery", json=value))

    def pushed():
        """Of Ben's chat notices: by (chat, was he named) whether the phone gets it, and its mode."""
        with connection() as db:
            return {(str(row["origin"]["id"]), row["source_key"].endswith(":mention")): (row["push_pending"], row["push_mode"])
                    for row in db.execute("SELECT origin,source_key,push_pending,push_mode FROM notifications "
                                          "WHERE user_id=%s AND origin->>'kind'='chat'", (ben.id,)).fetchall()}

    assert "message" not in settings()["modes"], "asking fills nothing in"
    ok(send(anna, direct, "Hallo"))
    ok(send(anna, room, "An alle"))
    ok(send(anna, room, "@Ben bitte"))
    at_once, quiet = (True, "immediate"), (False, "inbox")
    assert pushed() == {(direct, False): at_once, (room, False): at_once, (room, True): at_once}
    # Every notice names its message, also one that names nobody.
    with connection() as db:
        for row in db.execute("SELECT origin FROM notifications WHERE user_id=%s AND origin->>'kind'='chat'", (ben.id,)):
            assert row["origin"]["item_id"] in {message["id"] for message in show(ben, row["origin"]["id"])["messages"]}

    # Saving something else reschedules what waits: the default holds for it, and no choice is written down.
    settings(modes=dict(reminder="immediate"))
    assert pushed() == {(direct, False): at_once, (room, False): at_once, (room, True): at_once}
    with connection() as db:
        stored = db.execute("SELECT delivery FROM notification_preferences WHERE user_id=%s", (ben.id,)).fetchone()
    assert stored["delivery"]["modes"] == {"reminder": "immediate"}

    # Her own choice wins, also over what waits already.
    settings(modes=dict(message="inbox"))
    assert set(pushed().values()) == {quiet}
    ok(ben.client.post(f"{CHATS}/{direct}/read", json=dict(seq=10**12)))
    ok(send(anna, direct, "Noch einmal"))
    assert pushed()[(direct, False)] == quiet


def test_a_pinned_chat_stands_on_top_of_her_list_alone_and_more_signs_react(people):
    anna, ben, cleo = people
    older = group(anna, ben, cleo, name="Älter")
    newer = group(anna, ben, cleo, name="Neuer")
    ok(send(anna, older, "eins"))
    ok(send(anna, newer, "zwei"))
    order = lambda who: [(row["id"], row["pinned"]) for row in ok(who.client.get(CHATS))["chats"]]
    assert order(anna) == [(newer, False), (older, False)]
    ok(anna.client.post(f"{CHATS}/{older}/pin", json=dict(pinned=True)))
    assert order(anna) == [(older, True), (newer, False)] and order(ben) == [(newer, False), (older, False)]
    assert show(anna, older)["pinned"] is True and show(ben, older)["pinned"] is False
    ok(anna.client.post(f"{CHATS}/{older}/pin", json=dict(pinned=False)))
    assert order(anna) == [(newer, False), (older, False)]

    message = show(anna, newer)["messages"][-1]["id"]
    for sign in ("😂", "🎉", "💪", "😄"):
        ok(anna.client.post(f"{CHATS}/{newer}/messages/{message}/reactions", json=dict(sign=sign, on=True)))
    assert {row["sign"] for row in show(ben, newer)["reactions"]} == {"😂", "🎉", "💪", "😄"}
    assert anna.client.post(f"{CHATS}/{newer}/messages/{message}/reactions",
                            json=dict(sign="💩", on=True)).status_code == 422


def test_seventy_people_write_at_the_same_moment_and_nobody_is_turned_away():
    crowd = [person(f"Person {n}") for n in range(70)]
    chat = group(*crowd)
    with ThreadPoolExecutor(len(crowd)) as pool:
        sent = list(pool.map(lambda who: send(who, chat, "Hallo"), crowd))
    assert [answer.status_code for answer in sent] == [200] * len(crowd), {a.text for a in sent if a.status_code != 200}
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM chat_messages WHERE chat_id=%s AND body='Hallo'", (chat,)).fetchone()["n"] == len(crowd)


def test_muting_settles_pending_notices_for_her_except_mentions(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    other = group(anna, ben)
    choose(ben.client, message="immediate")
    ok(send(anna, chat, "Eins"))
    ok(send(anna, chat, "@Ben zwei"))
    ok(send(anna, other, "Drei"))
    before = cursor(ben)
    ok(mute(ben, chat))
    ordinary, mention, elsewhere = mitteilungen(ben)
    assert ordinary["resolved"] and ordinary["read"] and not ordinary["push_pending"]
    assert all(not row["resolved"] and not row["read"] for row in (mention, elsewhere, mitteilungen(cleo)[0]))
    assert listed(ben)[chat]["unread"] == 2
    assert any(e["kind"] == "notification.changed" for e in ok(ben.client.get("/api/events", params=dict(after=before))))
    ok(mute(ben, chat, False))
    assert mitteilungen(ben)[0]["resolved"]
