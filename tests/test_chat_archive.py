"""„Archiviert“ (migration 474): one person puts a chat away, as with „Stumm“. Nothing is deleted and nobody else learns
of it; a new message brings the chat back, a muted one only when the message names her."""
import pytest

from database import connection
from test_chat import CHATS, changed, cursor, group, listed, mute, ok, people as people, send, show, withdraw, last
from test_chat_guests import invite, say
from test_chat_links import project
from test_search import said


def archive(who, chat, archived=True):
    return who.client.post(f"{CHATS}/{chat}/archive", json=dict(archived=archived))


def away(who, chat):
    """Whether the list and the chat itself say it is archived; both say the same."""
    row, page = listed(who)[chat], show(who, chat)
    assert row["archived"] is page["archived"]
    return row["archived"]


def test_archiving_is_hers_alone_and_deletes_nothing(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Quitten holen"))
    start_anna, start_ben = cursor(anna), cursor(ben)
    ok(archive(ben, chat))
    assert changed(ben, start_ben) == [chat], "her other pages learn of it"
    assert changed(anna, start_anna) == [], "and nobody else"
    assert away(ben, chat) and not away(anna, chat)
    assert "archived" not in str(show(anna, chat)["members"])
    # Everything is where it was: the search finds it, the chat opens, and reading does not bring it back.
    assert said(ben, q="quitten") == ["Quitten holen"]
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    ok(ben.client.post(f"{CHATS}/{chat}/pin", json=dict(pinned=True)))
    assert away(ben, chat)
    ok(archive(ben, chat, False))
    assert not away(ben, chat)
    assert archive(cleo, chat).status_code == 404
    with connection(ben.id) as db:
        assert db.execute("UPDATE chat_members SET archived=true WHERE chat_id=%s AND user_id=%s",
                          (chat, anna.id)).rowcount == 0, "nobody archives another's chat"


@pytest.mark.parametrize("kind", ["group", "direct", "project"])
def test_a_new_message_brings_the_chat_back(people, kind):
    anna, ben, cleo = people
    if kind == "direct":
        chat = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    else:
        chat = group(anna, ben)
    if kind == "project":
        ok(anna.client.put(f"{CHATS}/{chat}/project", json=dict(id=project(anna, "Laube")["id"])))
    ok(send(anna, chat, "eins"))
    ok(archive(ben, chat))
    ok(send(anna, chat, "zwei"))
    assert not away(ben, chat)
    # Her own word in an archived chat brings it back as well.
    ok(archive(ben, chat))
    ok(send(ben, chat, "drei"))
    assert not away(ben, chat)
    # Taking back and changing are no new message.
    ok(send(anna, chat, "vier"))
    message = last(anna, chat)["id"]
    ok(archive(ben, chat))
    ok(anna.client.patch(f"{CHATS}/{chat}/messages/{message}", json=dict(text="vier!")))
    ok(withdraw(anna, chat, message))
    assert away(ben, chat)


def test_a_muted_chat_comes_back_only_when_she_is_named(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(mute(ben, chat))
    ok(archive(ben, chat))
    for words in ("eins", "@Cleo schau mal", "ben, ohne Zeichen"):
        ok(send(anna, chat, words))
        assert away(ben, chat), words
    ok(send(anna, chat, "@Ben schau mal"))
    assert not away(ben, chat) and listed(ben)[chat]["muted"]


def test_a_guest_brings_it_back_like_anyone(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "eins"))
    guest = invite(anna, chat)
    ok(archive(ben, chat))
    ok(say(guest["key"], "Guten Tag"))
    assert not away(ben, chat)
    ok(mute(ben, chat))
    ok(archive(ben, chat))
    ok(say(guest["key"], "Noch etwas"))
    assert away(ben, chat)
    ok(say(guest["key"], "@Ben, noch etwas"))
    assert away(ben, chat), "a guest names nobody: no Mitteilung either"


def test_an_archived_chat_is_not_counted_until_it_is_back(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "eins"))
    ok(archive(ben, chat))
    assert listed(ben)[chat]["unread"] == 1 and away(ben, chat), "it keeps what is unread"


def test_archiving_settles_what_the_app_symbol_counts(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "eins"))
    ok(send(anna, chat, "@Ben zwei"))

    def counted():
        return ok(ben.client.get("/api/notifications/count"))["unread"]

    assert counted() == 2
    ok(archive(ben, chat, False))
    assert counted() == 2, "only putting it away settles"
    ok(archive(ben, chat))
    assert counted() == 0


@pytest.mark.parametrize("muted", [False, True])
def test_naming_her_by_a_change_brings_the_chat_back(people, muted):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    if muted:
        ok(mute(ben, chat))
    ok(send(anna, chat, "Wer bringt Brot"))
    message = last(anna, chat)["id"]
    ok(archive(ben, chat))

    def change(words):
        ok(anna.client.patch(f"{CHATS}/{chat}/messages/{message}", json=dict(text=words)))
        return away(ben, chat)

    assert change("Wer bringt Butter") and change("@Cleo bringst du Brot")
    assert not change("@Ben bringst du Brot")
    # Named already: a further change of the words is no news of her.
    ok(archive(ben, chat))
    assert change("@Ben bringst du das Brot")
