"""„Als ungelesen markieren“ (migration 489): a person's own flag on a chat beside her read mark, which only goes forward.

With nothing new in it the chat counts as one in her list and at „Chat & Meet“; nobody else learns of it, no Mitteilung
comes of it, and what Lumen reads as new messages stays as it is. It goes when she opens the chat, writes there or says
that it is read; her browser says with each read that she already has the chat open, and then it stays.
"""
from native_worker import running_task
from test_chat import CHATS, changed, cursor, group, last, listed, mitteilungen, ok, person, send, show
from test_chat_forward import forward
from test_chat_lumen import decide, parked, person as account_of, waiting
import pytest
import tool_dispatch


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def leave(who, chat, unread=True):
    return ok(who.client.post(f"{CHATS}/{chat}/read", json=dict(unread=unread)))


def read(who, chat, seq, **more):
    return ok(who.client.post(f"{CHATS}/{chat}/read", json=dict(seq=seq, **more)))


def mine(who, chat):
    row = listed(who)[chat]
    return row["unread"], row["by_hand"], show(who, chat)["left_unread"]


def test_a_read_chat_left_unread_counts_as_one_and_only_she_knows(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    seq = ok(send(anna, chat, "@Ben bis Freitag?"))["seq"]
    read(ben, chat, seq)
    assert mine(ben, chat) == (0, False, False)
    ticks = show(anna, chat)["members"]
    told = mitteilungen(ben), mitteilungen(anna)
    before = cursor(anna), cursor(ben)

    leave(ben, chat)
    assert mine(ben, chat) == (1, True, True)
    row = listed(ben)[chat]
    assert not row["mentioned"] and row["call"] is None, "one that was left unread holds nothing new"
    # The others' ticks, their events and everybody's Mitteilungen are as they were; her own pages read again.
    assert show(anna, chat)["members"] == ticks
    assert changed(anna, before[0]) == [] and chat in changed(ben, before[1])
    assert (mitteilungen(ben), mitteilungen(anna)) == told
    assert listed(anna)[chat]["unread"] == 0 and show(anna, chat)["left_unread"] is False

    # With something new the count is that of the new ones, not one more.
    ok(send(anna, chat, "eins"))
    ok(send(anna, chat, "zwei"))
    assert mine(ben, chat) == (2, False, True)


def test_it_goes_when_she_opens_writes_or_says_read_and_stays_while_she_is_in_it(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    first = ok(send(anna, chat, "eins"))["seq"]
    read(ben, chat, first)

    # She is in the chat: a new message arrives, her browser reads it and says that she has the chat open.
    leave(ben, chat)
    second = ok(send(anna, chat, "zwei"))["seq"]
    read(ben, chat, second, stays=True)
    assert mine(ben, chat) == (1, True, True)
    # A read that says nothing about that is an opening, as an older iPhone reports it, also where nothing moves.
    before = cursor(ben)
    read(ben, chat, second)
    assert mine(ben, chat) == (0, False, False) and chat in changed(ben, before)

    # Her browser at the next opening.
    leave(ben, chat)
    leave(ben, chat, False)
    assert mine(ben, chat) == (0, False, False)

    # Writing there, and somebody else's writing does not.
    leave(ben, chat)
    ok(send(anna, chat, "drei"))
    assert show(ben, chat)["left_unread"] is True
    ok(send(ben, chat, "Ja."))
    assert show(ben, chat)["left_unread"] is False

    # Only a member has one to set.
    cleo = person("Cleo")
    assert cleo.client.post(f"{CHATS}/{chat}/read", json=dict(unread=True)).status_code == 404


def test_passing_a_message_on_and_her_yes_to_lumens_words_are_writing_there_too():
    anna, ben = account_of("Anna"), account_of("Ben")
    chat, other = group(anna, ben), group(anna, ben, name="Keller")
    ok(send(ben, other, "Bring Brot mit"))
    leave(anna, chat)
    ok(forward(anna, other, last(anna, other)["id"], chat))
    assert show(anna, chat)["left_unread"] is False

    leave(anna, chat)
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Ich auch."))
    parked(task)
    assert show(anna, chat)["left_unread"] is True, "asked for, nothing written yet"
    ok(decide(anna, task, waiting(anna, task)[0]["id"], True))
    assert show(anna, chat)["left_unread"] is False


def test_muted_and_archived_keep_it_in_their_list_and_lumen_reads_nothing_new():
    anna, ben = account_of("Anna"), account_of("Ben")
    chat = group(anna, ben)
    read(ben, chat, ok(send(anna, chat, "eins"))["seq"])
    leave(ben, chat)
    task = running_task(ben.account, tools_enabled=True)
    rows = tool_dispatch.invoke(task, "lumen_chat_read", {})["chats"]
    assert [row["unread"] for row in rows if row["chat"] == chat] == [0]
    for what, body in (("mute", "muted"), ("archive", "archived")):
        ok(ben.client.post(f"{CHATS}/{chat}/{what}", json={body: True}))
        # The list still shows it; that the number at „Chat & Meet“ leaves such a chat out is in test_chat_devices.py.
        assert listed(ben)[chat]["unread"] == 1
        ok(ben.client.post(f"{CHATS}/{chat}/{what}", json={body: False}))
