"""Every message of a group is told like one of a chat of two (answers in a thread too), a muted group only by name.

Where it goes is the one rule for chat messages (`Delivery::for_her`): at once unless the person chose otherwise for her
account. The push itself is the background path every notice takes.
"""
from database import connection
from test_chat import CHATS, group, listed, mitteilungen, mute, ok, person, send, show

AT_ONCE, QUIET = (True, "immediate"), (False, "inbox")


def told(who, chat):
    """Her notices of this chat: by „was she named“ whether they go to the phone, and how."""
    with connection() as db:
        return {row["source_key"].endswith(":mention"): (row["push_pending"], row["push_mode"]) for row in db.execute(
            "SELECT source_key,push_pending,push_mode FROM notifications WHERE user_id=%s AND origin->>'id'=%s",
            (who.id, chat)).fetchall()}


def test_every_message_of_a_group_goes_to_the_phone_also_one_in_a_thread():
    anna, ben, cleo = person("Anna"), person("Ben"), person("Cleo")
    chat = group(anna, ben, cleo)
    ok(send(anna, chat, "Wer kommt Samstag?"))
    assert told(ben, chat) == told(cleo, chat) == {False: AT_ONCE} and told(anna, chat) == {}
    question = show(ben, chat)["messages"][-1]
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=question["seq"])))
    assert told(ben, chat) == {False: (False, "immediate")}, "read: nothing left to say"
    ok(cleo.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Ich.", reply_to=question["id"], in_thread=True, key="70000000-0000-4000-8000-0000000000f1")))
    answer = show(ben, chat)["messages"][-1]
    assert answer["thread"] == question["seq"] and told(ben, chat) == {False: AT_ONCE}
    # The notice names the answer: tapping it opens the thread there.
    with connection() as db:
        origin = db.execute("SELECT origin FROM notifications WHERE user_id=%s AND origin->>'id'=%s",
                            (ben.id, chat)).fetchone()["origin"]
    assert (origin["item_ref"], origin["item_id"]) == (str(answer["seq"]), answer["id"])


def test_a_muted_group_tells_only_her_name_and_her_own_choice_holds():
    anna, ben, cleo = person("Anna"), person("Ben"), person("Cleo")
    chat = group(anna, ben, cleo)
    ok(mute(ben, chat))
    value = ok(cleo.client.get("/api/notifications/delivery"))
    value["modes"] = dict(message="inbox")
    ok(cleo.client.put("/api/notifications/delivery", json=value))
    ok(send(anna, chat, "An alle"))
    assert told(ben, chat) == {} and told(cleo, chat) == {False: QUIET}
    ok(send(anna, chat, "@Ben und @Cleo bitte"))
    assert told(ben, chat) == {True: AT_ONCE} and told(cleo, chat) == {False: QUIET, True: QUIET}
    # Saving something else puts what waits on its way again: a group's message keeps going at once.
    ok(mute(ben, chat, False))
    ok(send(anna, chat, "Noch was"))
    value = ok(ben.client.get("/api/notifications/delivery"))
    value["modes"] = dict(reminder="immediate")
    ok(ben.client.put("/api/notifications/delivery", json=value))
    assert told(ben, chat) == {False: AT_ONCE, True: AT_ONCE}


def test_news_with_unread_messages_before_it_opens_at_the_new_line_a_name_at_its_message():
    """`origin.new`: the browser and the app open the chat at „Neu ab hier“ instead of at the newest message."""
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)

    def origins():
        with connection() as db:
            return {row["source_key"].endswith(":mention"): row["origin"] for row in db.execute(
                "SELECT source_key,origin FROM notifications WHERE user_id=%s AND origin->>'id'=%s", (ben.id, chat))}

    ok(send(anna, chat, "Erstens"))
    assert "new" not in origins()[False], "nothing unread before it: at the message"
    ok(send(ben, chat, "Meine Antwort"))
    ok(send(ben, chat, "Noch eine"))
    ok(send(anna, chat, "Zweitens"))
    last = show(ben, chat)["messages"][-1]
    assert origins()[False] == dict(kind="chat", id=chat, item_ref=str(last["seq"]), item_id=last["id"], new=True)
    ok(send(anna, chat, "@Ben drittens"))
    assert "new" not in origins()[True], "a name leads to its message"
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    ok(send(anna, chat, "Viertens"))
    assert "new" not in origins()[False]


def test_who_joined_after_she_stopped_reading_and_writes_first_still_opens_at_the_new_line():
    """The writer sees nothing from before they joined; what waits for the recipient counts all the same."""
    anna, ben, cleo = person("Anna"), person("Ben"), person("Cleo")
    chat = group(anna, ben)

    def origin():
        with connection() as db:
            return db.execute("SELECT origin FROM notifications WHERE user_id=%s AND source_key=%s",
                              (ben.id, f"chat:{chat}")).fetchone()["origin"]

    read = lambda: ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    add = lambda: ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    ok(send(anna, chat, "Erstens"))
    add()
    ok(send(cleo, chat, "Hallo"))
    assert origin()["new"] is True
    read()
    ok(send(cleo, chat, "Noch was"))
    assert "new" not in origin(), "nothing unread before it: at the message"
    # Removed and added again: what was written in between is as hidden from the writer as before a first join.
    read()
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    ok(send(anna, chat, "Ohne Cleo"))
    add()
    ok(send(cleo, chat, "Wieder da"))
    assert origin()["new"] is True


def test_reading_part_of_a_chat_keeps_what_still_waits():
    """A chat that opens at „Neu ab hier“ is read piece by piece: the notices stay for what lies further down."""
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    for text in ("Erstens", "@Ben zweitens", "Drittens"):
        ok(send(anna, chat, text))
    first, named, last = [message["seq"] for message in show(ben, chat)["messages"] if message["sender"] == anna.id][-3:]
    read = lambda seq: ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=seq)))
    read(first)
    assert told(ben, chat) == {False: AT_ONCE, True: AT_ONCE}, "the message that names him still waits"
    read(named)
    assert told(ben, chat) == {False: AT_ONCE, True: (False, "immediate")}
    read(last)
    assert told(ben, chat) == {False: (False, "immediate"), True: (False, "immediate")}


def test_replying_in_a_thread_and_from_the_phone_preserves_unread_words_elsewhere():
    anna, ben = person("Anna"), person("Ben")
    chat = group(anna, ben)
    root = ok(send(anna, chat, "Samstag?"))["seq"]
    question = show(ben, chat)["messages"][-1]
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=root)))
    ok(send(anna, chat, "Noch offen"))
    ok(send(anna, chat, "@Ben bitte"))
    notices = mitteilungen(ben)
    assert len(notices) == 2
    for n, extra in enumerate((dict(reply_to=question["id"], in_thread=True), dict(ask_alone=True)), 1):
        ok(ben.client.post(f"{CHATS}/{chat}/messages", json=dict(
            text="Bin dabei", key=f"70000000-0000-4000-8000-0000000000a{n}", **extra)))
        row = listed(ben)[chat]
        assert next(m["read"] for m in row["members"] if m["id"] == ben.id) == root
        assert row["unread"] == 2 and row["mentioned"] and row["call"]["text"] == "@Ben bitte"
        assert mitteilungen(ben) == notices
