"""Lumen Chat & Meet, the writing half (`rust/src/chat.rs`, migration 282): two or three accounts write each other.

Membership is the only right. Every case reads as a person would over the API; row security is checked once more
directly in the database for the removed one.
"""
import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest

from database import connection
from test_auth import account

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


def sees_nothing(who, chat, message):
    """No read, no write, not listed, and nothing of it left for them in the database either."""
    for response in (who.client.get(f"{CHATS}/{chat}"), send(who, chat, "darf ich?"),
                     who.client.post(f"{CHATS}/{chat}/read", json=dict(seq=1)),
                     who.client.post(f"{CHATS}/{chat}/members", json=dict(people=[who.id])),
                     who.client.patch(f"{CHATS}/{chat}", json=dict(name="Meins"))):
        assert response.status_code == 404, response.text
    assert chat not in listed(who) and message not in json.dumps(ok(who.client.get(CHATS)))
    with connection(who.id) as db:
        for table, column in (("chats", "id"), ("chat_members", "chat_id"), ("chat_messages", "chat_id")):
            assert db.execute(f"SELECT count(*) AS n FROM {table} WHERE {column}=%s", (chat,)).fetchone()["n"] == 0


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
    assert reply["quote"] == dict(sender=anna.id, text="Hallo Ben,\nbist du da?") and reply["reply"] == quoted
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

    # Added again, he reads from now on, not what he had or missed.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[ben.id])))
    assert texts(ben, chat) == [] and notes(ben, chat) == [("added", ben.id)]

    ok(anna.client.post(f"{CHATS}/{chat}/members/{cleo.id}/admin", json={}))
    assert show(cleo, chat)["admin"] and notes(anna, chat)[-1] == ("admin", cleo.id)
    ok(cleo.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    sees_nothing(anna, chat, "Nach Ben")
    # Anyone may leave.
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    sees_nothing(ben, chat, "Nach Ben")
    assert notes(cleo, chat)[-1] == ("left", ben.id)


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
                     send(ben, chat, "vom Telefon")):
        assert response.status_code == 403, response.text


def test_every_text_of_the_page_has_an_english_one():
    root = Path(__file__).resolve().parents[1] / "web/src"
    english = json.loads((root / "en.json").read_text())
    import re
    page = (root / "chat.tsx").read_text()
    used = {m[1] for m in re.finditer(r'(?:\btr|\bsay)\(\s*"((?:[^"\\]|\\.)*)"', page)}
    assert used and not sorted(used - set(english))
    server = (root.parents[1] / "rust/src/chat.rs").read_text()
    details = {m[1] for m in re.finditer(r'ApiError\(\s*StatusCode::\w+,\s*"([^"]+)"', server)}
    assert details and not sorted(details - set(english))


def test_chat_means_people_and_nothing_else():
    """One word per thing: a talk with Lumen is a „Gespräch“, also in Code."""
    root = Path(__file__).resolve().parents[1]
    sources = [*(root / "web/src").glob("*.ts*"), root / "web/src/en.json", *(root / "rust/src").rglob("*.rs")]
    old = ("Code-Chat", "Code chat", "code chat", "offenen Chat", "Im Chat entwickeln")
    assert [(path.name, word) for path in sources for word in old if word in path.read_text()] == []
