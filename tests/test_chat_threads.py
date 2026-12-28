"""Threads in a group chat (migration 445): who answers says whether the answer goes into the thread of that message.

Without saying so it is a quote in the chat, except that what answers a message of a thread stays there. The number of the
thread's first message is set by the database, whoever writes. Reading one thread is the ordinary read of the chat with
`thread`; no right changes: what a member, a newcomer or a stranger may see is what they see in the chat.
"""
import uuid

import pytest

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import CHATS, group, listed, mitteilungen, ok, send, show, withdraw
from test_chat_guests import invite, look, say
from test_chat_lumen import claimed, decide, parked, person, refused, turns, waiting


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def post(who, chat, text, to=None, thread=True, **more):
    """As the page sends it; `thread`: „Im Faden antworten“, else a plain „Antworten“."""
    return who.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text=text, reply_to=to and to["id"], key=str(uuid.uuid4()), **({"in_thread": True} if to and thread else {}), **more))


def said(who, chat, text, to=None, thread=True):
    """Sends and answers the stored message; `to`: the message it answers."""
    seq = ok(post(who, chat, text, to, thread))["seq"]
    return next(row for row in show(who, chat, at=seq)["messages"] if row["seq"] == seq)


def lines(who, chat, **span):
    return [row["text"] for row in show(who, chat, **span)["messages"] if not row["note"]]


def threads(who, chat, **span):
    return {row["thread"]: row for row in show(who, chat, **span)["threads"]}


def test_an_answer_and_an_answer_to_it_stand_in_the_thread_of_the_first_message(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    question = said(anna, chat, "Wer kommt Samstag?")
    assert question["thread"] is None and threads(anna, chat) == {}
    first = said(ben, chat, "Ich, ab zehn.", question)
    # What answers a message of a thread stays there, asked for or not.
    second = said(cleo, chat, "Ich auch.", first, thread=False)
    other = said(ben, chat, "Hat jemand den Schlüssel?")
    assert (first["thread"], second["thread"], other["thread"]) == (question["seq"], question["seq"], None)
    # The quote stays as it was: a page that knows no threads shows an answer with its quote.
    assert second["reply"] == first["id"] and second["quote"]["text"] == "Ich, ab zehn."
    summary = threads(anna, chat)[question["seq"]]
    assert summary["count"] == 2
    assert (summary["first"]["id"], summary["first"]["sender"], summary["first"]["text"]) == (
        question["id"], anna.id, "Wer kommt Samstag?")
    # It covers what the page asks for: also a span that holds only an answer.
    assert set(threads(anna, chat, at=second["seq"])) == {question["seq"]}
    # The first message quoted in the chat stays in the chat and is no answer of the thread.
    quoted = said(ben, chat, "Zur Frage von oben", question, thread=False)
    assert (quoted["thread"], quoted["reply"], quoted["quote"]["text"]) == (None, question["id"], "Wer kommt Samstag?")
    assert threads(anna, chat)[question["seq"]]["count"] == 2
    assert lines(anna, chat, thread=question["seq"]) == ["Wer kommt Samstag?", "Ich, ab zehn.", "Ich auch."]
    # Quoting any other message of the chat starts no thread either.
    assert said(cleo, chat, "Liegt im Flur.", other, thread=False)["thread"] is None
    assert set(threads(anna, chat)) == {question["seq"]}


def test_only_a_group_has_threads_and_only_for_answers_to_words(people):
    anna, ben, _ = people
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    one = said(anna, direct, "Kommst du?")
    assert said(ben, direct, "Ja.", one)["thread"] is None and threads(anna, direct) == {}
    chat = group(anna, ben)
    # Two people have no threads, also if a sender asks for one.
    assert said(anna, direct, "Gut.", one, thread=True)["thread"] is None
    # The note of an ended meeting is no message: what answers it (its minutes) starts no thread.
    with connection() as db:
        note = db.execute("INSERT INTO chat_messages(chat_id,sender_id,note,body) VALUES(%s,%s,'meeting','') "
                          "RETURNING id::text AS id,seq", (chat, anna.id)).fetchone()
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body,reply_to,lumen,thread) "
                   "VALUES(%s,%s,'Protokoll',%s,true,0)", (chat, anna.id, note["id"]))
    minutes = show(ben, chat)["messages"][-1]
    assert minutes["text"] == "Protokoll" and minutes["thread"] is None
    # An answer to the minutes can.
    assert said(ben, chat, "Stimmt.", minutes)["thread"] == minutes["seq"]
    # Nobody states a thread and nobody moves a message into one.
    assert ben.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="x", key=str(uuid.uuid4()), thread=minutes["seq"])).status_code == 422
    import psycopg
    with connection(ben.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("UPDATE chat_messages SET thread=1 WHERE chat_id=%s", (chat,))


def test_a_thread_is_read_alone_page_by_page_and_only_as_far_as_the_chat_reaches(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    question = said(anna, chat, "Wer streicht?")
    early = said(ben, chat, "Ich.", question)
    said(anna, chat, "Ganz etwas anderes")
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    late = said(ben, chat, "Bring Farbe mit.", early, thread=False)
    n = question["seq"]
    assert lines(anna, chat, thread=n) == ["Wer streicht?", "Ich.", "Bring Farbe mit."]
    assert lines(anna, chat, thread=n, before=late["seq"]) == ["Wer streicht?", "Ich."]
    assert lines(anna, chat, thread=n, after=early["seq"]) == ["Bring Farbe mit."]
    assert lines(anna, chat, thread=n, at=early["seq"]) == ["Wer streicht?", "Ich.", "Bring Farbe mit."]
    assert lines(anna, chat, thread=n, around=early["id"]) == ["Wer streicht?", "Ich.", "Bring Farbe mit."]
    # A stretch from the middle: only newer messages of this thread count as newer.
    said(anna, chat, "Und noch etwas")
    assert show(anna, chat, thread=n, after=late["seq"], to=late["seq"])["more"] is False
    assert show(anna, chat, after=late["seq"], to=late["seq"])["more"] is True
    # Who joined later reads the answers from then on, and nothing of the first message.
    assert lines(cleo, chat, thread=n) == ["Bring Farbe mit."]
    summary = threads(cleo, chat)[n]
    assert summary["first"] is None and summary["count"] == 1
    assert "Wer streicht?" not in str(show(cleo, chat)) and "Wer streicht?" not in str(show(cleo, chat, thread=n))
    # She writes into it, answering what she can read.
    assert said(cleo, chat, "Mache ich.", late)["thread"] == n
    assert send(cleo, chat, "Zitat", reply_to=question["id"]).status_code == 400
    stranger = person("Dora")
    assert stranger.client.get(f"{CHATS}/{chat}", params=dict(thread=n)).status_code == 404


def test_a_long_thread_pages_like_the_chat(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Zählt mal")
    with connection() as db:
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body,reply_to,thread) "
                   "SELECT %s,%s,'Zahl '||n,%s,0 FROM generate_series(1,60) n", (chat, ben.id, question["id"]))
    page = show(anna, chat, thread=question["seq"])
    assert len(page["messages"]) == 50 and page["older"] is True
    older = show(anna, chat, thread=question["seq"], before=page["messages"][0]["seq"])
    assert older["messages"][0]["text"] == "Zählt mal" and older["older"] is False
    assert threads(anna, chat)[question["seq"]]["count"] == 60


def test_a_withdrawn_answer_stays_in_its_thread_and_is_not_counted(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Wer hat den Schlüssel?")
    first = said(ben, chat, "Ich.", question)
    second = said(ben, chat, "Nein, Anna.", question)
    ok(withdraw(ben, chat, second["id"]))
    row = show(anna, chat)["messages"][-1]
    assert row["withdrawn"] and row["thread"] == question["seq"] and row["reply"] is None
    assert threads(anna, chat)[question["seq"]]["count"] == 1
    ok(withdraw(ben, chat, first["id"]))
    assert threads(anna, chat)[question["seq"]]["count"] == 0


def test_messages_from_before_threads_stay_as_they_were(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Alt")
    said(ben, chat, "Auch alt", question)
    with connection() as db:  # as if written before the migration
        db.execute("UPDATE chat_messages SET thread=NULL WHERE chat_id=%s", (chat,))
    assert [row["thread"] for row in show(anna, chat)["messages"] if not row["note"]] == [None, None]
    assert threads(anna, chat) == {}
    # Answering such an answer today starts its thread there.
    old = show(anna, chat)["messages"][-1]
    assert said(anna, chat, "Neu", old)["thread"] == old["seq"]


def test_a_guest_sees_the_answer_as_in_the_chat(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    guest = invite(anna, chat)
    question = said(anna, chat, "Passt Freitag?")
    said(ben, chat, "Ja.", question)
    ok(say(guest["key"], "Mir auch."))
    seen = ok(look(guest["key"]))["messages"]
    assert [row["text"] for row in seen] == ["Passt Freitag?", "Ja.", "Mir auch."]
    assert show(anna, chat)["messages"][-1]["thread"] is None


def asked_in_thread(who, chat, words, to):
    ok(post(who, chat, words, to, lumen=words + "\n\n(Gefragt im Chat.)"))
    return claimed(turns(who)[-1]["id"])


def heard(task, **arguments):
    return [row.get("text") for row in tool_dispatch.invoke(task, "lumen_chat_read", arguments)["messages"]]


def test_lumen_reads_a_thread_by_its_number_however_much_came_after_it(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Welche Farbe?")
    answer = said(ben, chat, "Blau.", question)
    with connection() as db:
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body) SELECT %s,%s,'Rauschen' FROM generate_series(1,55)",
                   (chat, ben.id))
    task = asked_in_thread(anna, chat, "@Lumen was wurde entschieden?", answer)
    mine = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"][-1]
    assert mine["thread"] == question["seq"]
    # Any number of the thread names it, without `item`.
    for number in (question["seq"], answer["seq"]):
        assert heard(task, chat=chat, number=number) == ["Welche Farbe?", "Blau.", "@Lumen was wurde entschieden?"]
    assert heard(task, chat=chat, number=question["seq"], before=answer["seq"]) == ["Welche Farbe?"]
    # A message outside any thread is read alone; an unknown number names none.
    alone = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"][-2]
    assert heard(task, chat=chat, number=alone["number"]) == ["Rauschen"]
    assert "gibt es nicht" in refused(task, "lumen_chat_read", dict(chat=chat, number=10**9))
    # Where others read along, no other chat.
    private = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    assert "nur der Chat" in refused(task, "lumen_chat_read", dict(chat=private, number=1))


def sent(who, chat, task, **more):
    """One message of the run, allowed: the card she saw and what then stands in the chat."""
    assert tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Also Blau.", **more))["sent"] is False
    parked(task)
    card, = waiting(who, task)
    ok(decide(who, task, card["id"], True))
    row = show(who, chat)["messages"][-1]
    assert row["text"] == "Also Blau." and row["lumen"]
    return [(line["label"], line["text"]) for line in card["lines"]], row


def test_what_lumen_sends_goes_where_she_was_asked_unless_it_says_otherwise(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Welche Farbe?")
    answer = said(ben, chat, "Blau.", question)
    other = said(ben, chat, "Grün?")
    n, color = question["seq"], "Anna: Welche Farbe?"

    def asked(words="@Lumen fass zusammen", to=question):
        return asked_in_thread(anna, chat, words, to)

    # Asked in a thread and nothing said about it: there, answering the question. The card says so.
    notices = mitteilungen(anna)
    task = asked()
    mine = show(anna, chat)["messages"][-1]
    card, row = sent(anna, chat, task)
    assert card == [("Im Faden zu", color), ("Antwort auf", "Anna: @Lumen fass zusammen")]
    assert (row["reply"], row["thread"]) == (mine["id"], n)
    assert listed(anna)[chat]["unread"] == 2 and mitteilungen(anna) == notices
    ok(anna.client.post(f"{CHATS}/{chat}/read", json=dict(seq=row["seq"])))
    # Also when it names the first message of that thread.
    card, row = sent(anna, chat, asked(), answers_number=n)
    assert card == [("Im Faden zu", color), ("Antwort auf", color)] and (row["reply"], row["thread"]) == (question["id"], n)
    assert next(m["read"] for m in listed(anna)[chat]["members"] if m["id"] == anna.id) == row["seq"]
    # Another message of the chat is quoted in the chat, unless its thread is asked for.
    card, row = sent(anna, chat, asked(), answers_number=other["seq"])
    assert card == [("Wohin", "In den Chat"), ("Antwort auf", "Ben: Grün?")]
    assert (row["reply"], row["thread"]) == (other["id"], None)
    card, row = sent(anna, chat, asked(), answers_number=other["seq"], in_thread=True)
    assert card == [("Im Faden zu", "Ben: Grün?"), ("Antwort auf", "Ben: Grün?")] and row["thread"] == other["seq"]
    # Into the chat from a thread: plain, or quoting its first message there.
    card, row = sent(anna, chat, asked(), in_thread=False)
    assert card == [("Wohin", "In den Chat")] and (row["reply"], row["thread"]) == (None, None)
    card, row = sent(anna, chat, asked(), answers_number=n, in_thread=False)
    assert card == [("Wohin", "In den Chat"), ("Antwort auf", color)] and (row["reply"], row["thread"]) == (question["id"], None)
    # What answers a message of a thread stays there: that is said, not done otherwise.
    task = asked()
    assert "steht in einem Faden" in refused(task, "lumen_chat_write",
                                             dict(chat=chat, text="x", answers_number=answer["seq"], in_thread=False))
    # A thread needs a message to hang it on, in a group.
    by_hand = running_task(anna.account, tools_enabled=True)
    assert "Kein Faden" in refused(by_hand, "lumen_chat_write", dict(chat=chat, text="x", in_thread=True))
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    hello = said(ben, direct, "Hallo")
    assert "Kein Faden" in refused(by_hand, "lumen_chat_write",
                                   dict(chat=direct, text="x", answers_number=hello["seq"], in_thread=True))
    assert "genau eines" in refused(by_hand, "lumen_chat_write",
                                    dict(chat=chat, mark=dict(label="Farbe", numbers=[n]), in_thread=True))


def test_a_question_in_the_chat_is_answered_as_before(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    # No quote and no line about the place.
    card, row = sent(anna, chat, asked_in_thread(anna, chat, "@Lumen sag es allen", None))
    assert card == [] and (row["reply"], row["thread"]) == (None, None)
    card, row = sent(anna, chat, running_task(anna.account, tools_enabled=True))
    assert card == [] and row["thread"] is None
    # Asked for, its thread begins at her question.
    task = asked_in_thread(anna, chat, "@Lumen antworte im Faden", None)
    mine = show(anna, chat)["messages"][-1]
    card, row = sent(anna, chat, task, in_thread=True)
    assert card == [("Im Faden zu", "Anna: @Lumen antworte im Faden"), ("Antwort auf", "Anna: @Lumen antworte im Faden")]
    assert (row["reply"], row["thread"]) == (mine["id"], mine["seq"])


def test_the_place_stands_on_the_card_also_when_it_is_asked_again(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Welche Farbe?")
    said(ben, chat, "Blau.", question)
    task = asked_in_thread(anna, chat, "@Lumen fass zusammen", question)
    assert tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Also Blau."))["sent"] is False
    parked(task)
    card, = waiting(anna, task)
    invite(anna, chat)
    assert decide(anna, task, card["id"], True).status_code == 409
    again, = waiting(anna, task)
    assert [line["label"] for line in again["lines"]] == ["Im Faden zu", "Antwort auf", "Ohne Konto liest mit"]
    ok(anna.client.post(f"/api/tasks/{task['id']}/approvals/tool/{again['id']}",
                        json=dict(allow=True, renewed=again["renewed"])))
    assert show(ben, chat)["messages"][-1]["thread"] == question["seq"]


def test_the_card_says_the_chat_also_for_nur_ich_asked_in_a_thread(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    question = said(anna, chat, "Welche Farbe?")
    said(ben, chat, "Blau.", question)
    # „Nur ich“ puts no message into the chat; the page names the message of the thread the question is about.
    ok(anna.client.post(f"{CHATS}/{chat}/lumen",
                        json=dict(key=str(uuid.uuid4()), prompt="Fass zusammen.", about=question["seq"])))
    card, row = sent(anna, chat, claimed(turns(anna)[-1]["id"]))
    assert card == [("Wohin", "In den Chat")] and (row["reply"], row["thread"]) == (None, None)
