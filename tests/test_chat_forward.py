"""„Weiterleiten“ (`rust/src/chat_forward.rs`, migration 310): a message of one chat becomes a new message of the forwarder
in another one, with a note whose words they are.

No new right: reading the source is being in its chat, writing the new message is being in the other, as for any
message. The server copies the words and the file; the page sends neither. Always over the API, as people would.
"""
import json
import uuid

import pytest

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import CHATS, attach, changed, cursor, drive, edit, group, last, listed, mitteilungen, ok, send, show, texts, withdraw
from test_chat_lumen import person
from test_chat_links import links, note, post, ref, share


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def forward(who, chat, message, to, key=None):
    return who.client.post(f"{CHATS}/{chat}/messages/{message}/forward", json=dict(to=to, key=key or str(uuid.uuid4())))


def drive_names(who):
    return sorted(row["name"] for row in ok(who.client.get("/api/files")))


def test_a_forwarded_message_is_a_new_one_of_the_forwarder_and_says_whose_words_they_are(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    ok(send(anna, planning, "Bring Brot mit, @Cleo, und Butter"))
    source = last(ben, planning)
    start = cursor(anna)

    key = str(uuid.uuid4())
    seq = ok(forward(ben, planning, source["id"], kitchen, key))["seq"]
    row = last(cleo, kitchen)
    # His message, her words: the text is the server's copy, and it says whose it is.
    assert (row["seq"], row["sender"], row["text"], row["lumen"]) == (seq, ben.id, "Bring Brot mit, @Cleo, und Butter", False)
    assert row["forwarded"] == dict(sender=anna.id, chat=planning, lumen=False)
    assert show(cleo, kitchen)["names"][anna.id] == "Anna"
    assert row["reply"] is None and row["edited"] is False
    # The name in the words names nobody here: nobody is told they were called, only that there is something new.
    assert row["mentions"] == []
    assert [(n["title"], n["body"]) for n in mitteilungen(cleo)] == [("Neue Nachricht in „Küche“", "Von Ben")]
    assert listed(cleo)[kitchen]["last"]["text"] == "Bring Brot mit, @Cleo, und Butter"
    # It is in the search like any other message, and each finds only what is in their own chats.
    def found(who):
        groups = ok(who.client.get("/api/search", params=dict(q="Butter")))["groups"]
        return {(row["chat"], row["sender"]) for row in next(g["hits"] for g in groups if g["app"] == "chat")}
    assert found(cleo) == {(kitchen, ben.id)} and found(anna) == {(planning, anna.id)}
    # Where it came from is untouched, and nobody there is told anything.
    assert texts(anna, planning) == ["Bring Brot mit, @Cleo, und Butter"]
    assert [m["forwarded"] for m in show(anna, planning)["messages"]] == [None, None]
    assert changed(anna, start) == []
    # Ben's own page sees it as his, so that it can recognise the one it sent.
    assert last(ben, kitchen)["key"] == key
    # The same key again answers the same message and writes nothing twice.
    assert ok(forward(ben, planning, source["id"], kitchen, key))["seq"] == seq
    assert texts(cleo, kitchen).count("Bring Brot mit, @Cleo, und Butter") == 1
    # One may also forward into the chat it is in, and one's own message.
    ok(forward(ben, planning, source["id"], planning))
    assert last(anna, planning)["forwarded"]["sender"] == anna.id and last(anna, planning)["sender"] == ben.id
    own = ok(send(ben, planning, "Von mir")) and last(ben, planning)
    ok(forward(ben, planning, own["id"], kitchen))
    assert last(cleo, kitchen)["forwarded"] == dict(sender=ben.id, chat=planning, lumen=False)


def test_forwarding_is_reading_the_message_and_writing_in_the_other_chat_and_nothing_more(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    ok(send(anna, planning, "Alt"))
    old = last(ben, planning)["id"]
    ok(anna.client.post(f"{CHATS}/{planning}/members", json=dict(people=[cleo.id])))
    ok(send(anna, planning, "Neu"))
    new = last(cleo, planning)["id"]
    ok(send(ben, planning, "Zurück"))
    taken = last(ben, planning)["id"]
    ok(withdraw(ben, planning, taken))
    created = show(anna, planning)["messages"][0]
    assert created["note"] == "created"
    before = texts(cleo, kitchen)

    absent = [
        # Not in the chat to write in.
        forward(anna, planning, new, kitchen), forward(anna, planning, new, str(uuid.uuid4())),
        # Not in the chat it is read in, or the message is from before one joined, or it is taken back, or none.
        forward(cleo, kitchen, old, planning), forward(cleo, planning, old, kitchen),
        forward(ben, planning, taken, kitchen), forward(ben, planning, str(uuid.uuid4()), kitchen),
        # Something that happened to the group says nothing to forward.
        forward(ben, planning, created["id"], kitchen),
    ]
    assert [r.status_code for r in absent] == [404] * 7
    # The page names nothing but the chat and a key.
    for body in (dict(to=kitchen, key=str(uuid.uuid4()), text="Mehr"), dict(to=kitchen), dict(key=str(uuid.uuid4()))):
        assert ben.client.post(f"{CHATS}/{planning}/messages/{old}/forward", json=body).status_code in (400, 422), body
    assert texts(cleo, kitchen) == before
    # Without the page's token nothing is written.
    token = ben.client.headers.pop("X-Lumen-CSRF")
    assert forward(ben, planning, new, kitchen).status_code == 403
    ben.client.headers["X-Lumen-CSRF"] = token
    # Removed from the chat it was read in: no more.
    ok(anna.client.delete(f"{CHATS}/{planning}/members/{ben.id}"))
    assert forward(ben, planning, new, kitchen).status_code == 404
    assert texts(cleo, kitchen) == before


def test_a_forwarded_message_cannot_be_reworded_and_taken_back_it_names_nobody(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    ok(send(anna, planning, "Immer donnerstags"))
    ok(forward(ben, planning, last(ben, planning)["id"], kitchen))
    row = last(cleo, kitchen)
    assert edit(ben, kitchen, row["id"], "Immer freitags").status_code == 409
    assert last(cleo, kitchen)["text"] == "Immer donnerstags"
    # Sending its key again with other words does not reword it either.
    again = ben.client.post(f"{CHATS}/{kitchen}/messages", json=dict(text="Immer freitags", reply_to=None, key=last(ben, kitchen)["key"], changed=True))
    assert again.status_code == 409 and last(cleo, kitchen)["text"] == "Immer donnerstags"
    # Taken back, nothing of it stays, and it no longer says whose words they were.
    ok(withdraw(ben, kitchen, row["id"]))
    gone = last(cleo, kitchen)
    assert gone["withdrawn"] and gone["text"] == "" and gone["forwarded"] is None
    assert forward(cleo, kitchen, row["id"], kitchen).status_code == 404
    # The first words are not touched.
    assert texts(anna, planning) == ["Immer donnerstags"]


def test_a_file_goes_as_a_copy_of_the_forwarder_that_opens_with_her_rights(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    plan = drive(anna, "plan.txt", b"Der Plan")
    ok(attach(anna, planning, plan["id"], text="Hier"))
    source = last(ben, planning)
    assert drive_names(ben) == []

    seq = ok(forward(ben, planning, source["id"], kitchen))["seq"]
    row = last(cleo, kitchen)
    assert (row["seq"], row["text"], row["file"]) == (seq, "Hier", dict(name="plan.txt", mime="text/plain", size=8))
    assert row["sender"] == ben.id and row["forwarded"]["sender"] == anna.id
    got = cleo.client.get(f"{CHATS}/{kitchen}/messages/{row['id']}/file")
    assert got.status_code == 200 and got.content == b"Der Plan", got.text
    assert got.headers["cache-control"] == "no-store"
    # It is Ben's own file now, in his Drive, and says where it was copied from; Anna's is where it was.
    assert drive_names(ben) == ["plan.txt"] and drive_names(anna) == ["plan.txt"]
    with connection() as db:
        copy = db.execute("SELECT f.author_id::text AS author,f.saved_from::text AS src,f.purpose,f.folder_id FROM files f "
                          "WHERE f.data_owner=ROW(%s::uuid,NULL)::lumen_data_owner", (ben.id,)).fetchone()
    assert (copy["author"], copy["src"], copy["purpose"], copy["folder_id"]) == (ben.id, plan["id"], "user", None)
    # Anna takes hers back to the trash: her chat no longer opens it, the copy in the other still does.
    ok(anna.client.patch(f"/api/files/{plan['id']}", json=dict(name="plan.txt", revision=plan["revision"], trashed=True)))
    assert ben.client.get(f"{CHATS}/{planning}/messages/{source['id']}/file").status_code == 404
    assert cleo.client.get(f"{CHATS}/{kitchen}/messages/{row['id']}/file").content == b"Der Plan"
    # And with Anna's file gone there is nothing left to forward.
    names = drive_names(ben)
    assert forward(ben, planning, source["id"], kitchen).status_code == 404
    assert drive_names(ben) == names and len(texts(cleo, kitchen)) == 1
    # Ben takes his copy away from his Drive: the message in the kitchen has no file any more, as any such message.
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE data_owner=ROW(%s::uuid,NULL)::lumen_data_owner", (ben.id,))
    assert cleo.client.get(f"{CHATS}/{kitchen}/messages/{row['id']}/file").status_code == 404


def test_a_file_that_is_there_twice_keeps_its_name_with_a_mark_and_a_voice_message_stays_one(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    ok(attach(anna, planning, drive(anna, "plan.txt", b"Der Plan")["id"]))
    first = last(ben, planning)["id"]
    ok(forward(ben, planning, first, kitchen))
    ok(forward(ben, planning, first, planning))
    names = drive_names(ben)
    assert names == ["plan (2).txt", "plan.txt"], names
    assert [cleo.client.get(f"{CHATS}/{kitchen}/messages/{m['id']}/file").content
            for m in show(cleo, kitchen)["messages"] if m["file"]] == [b"Der Plan"]

    take = drive(anna, "Sprachnachricht.wav", b"RIFF0000WAVEfmt ", "audio/wav")
    ok(attach(anna, planning, take["id"], voice=14))
    ok(forward(ben, planning, last(ben, planning)["id"], kitchen))
    row = last(cleo, kitchen)
    assert row["voice"] == 14 and row["file"]["mime"] == "audio/wav"
    played = cleo.client.get(f"{CHATS}/{kitchen}/messages/{row['id']}/file", params=dict(preview=1), headers=dict(range="bytes=0-3"))
    assert (played.status_code, played.content, played.headers["content-type"]) == (206, b"RIFF", "audio/wav")
    small = drive(anna, "Sprachnachricht.m4a", b"\0\0\0\x18ftypM4A ", "audio/mp4")
    ok(attach(anna, planning, small["id"], voice=9))
    ok(forward(ben, planning, last(ben, planning)["id"], kitchen))
    row = last(cleo, kitchen)
    assert (row["voice"], row["file"]["mime"]) == (9, "audio/mp4")


def test_her_own_file_goes_on_as_it_is_without_a_second_copy(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(anna, cleo, name="Küche")
    plan = drive(anna, "plan.txt", b"Der Plan")
    ok(attach(anna, planning, plan["id"]))
    source = last(anna, planning)
    ok(forward(anna, planning, source["id"], kitchen))
    assert drive_names(anna) == ["plan.txt"]
    row = last(cleo, kitchen)
    def read(who, chat, message):
        return who.client.get(f"{CHATS}/{chat}/messages/{message}/file")
    assert (row["file"]["name"], read(cleo, kitchen, row["id"]).content) == ("plan.txt", b"Der Plan")
    # What a newly sent file is: a later version does not change what stands in the chat, and Cleo has nothing in Drive.
    ok(anna.client.post("/api/files", data={"replaces": plan["id"]}, files={"file": ("plan.txt", b"Neu", "text/plain")}))
    assert read(cleo, kitchen, row["id"]).content == b"Der Plan" and drive_names(cleo) == []
    assert cleo.client.get("/api/files/" + plan["id"]).status_code == 404
    # An older version goes on the same way, and taking one message back leaves the other and the file.
    ok(forward(anna, planning, source["id"], planning))
    assert drive_names(anna) == ["plan.txt"]
    ok(withdraw(anna, kitchen, row["id"]))
    assert read(ben, planning, source["id"]).content == b"Der Plan"


def test_references_go_on_as_far_as_the_forwarder_sees_them_and_give_nobody_a_right(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    offer = drive(anna, "Angebot.txt", b"Dach: 12000")
    share(anna, offer, ben)
    private = note(anna, "Materialliste geheim")
    ok(post(anna, planning, ref("file", offer), ref("note", private), text="Dazu"))
    ok(post(anna, planning, ref("note", private)))
    mixed, bare = [m["id"] for m in show(ben, planning)["messages"][-2:]]

    ok(forward(ben, planning, mixed, kitchen))
    message = last(cleo, kitchen)
    # Of the two, Ben sees one; Cleo, who has no right to it, sees that there is one and nothing of it.
    assert message["text"] == "Dazu" and [(row["kind"], row["title"]) for row in links(ben, kitchen)] == [("file", "Angebot.txt")]
    assert links(cleo, kitchen) == [dict(locked=True, message=message["id"], how="shared")]
    assert cleo.client.get(f"/api/files/{offer['id']}/content").status_code in (403, 404)
    assert "Materialliste" not in json.dumps([show(cleo, kitchen), listed(cleo)])
    # Nothing Ben can see of it: nothing to forward.
    assert forward(ben, planning, bare, kitchen).status_code == 409
    assert len(show(cleo, kitchen)["messages"]) == 2


def test_forwarded_words_keep_their_first_origin_and_are_taken_for_the_first_senders_words(people):
    anna, ben, cleo = people
    planning, kitchen, garden = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche"), group(cleo, anna, name="Garten")
    ok(send(anna, planning, "Der Schlüssel liegt unter dem Topf"))
    ok(forward(ben, planning, last(ben, planning)["id"], kitchen))
    ok(forward(cleo, kitchen, last(cleo, kitchen)["id"], garden))
    row = last(anna, garden)
    assert row["sender"] == cleo.id and row["forwarded"] == dict(sender=anna.id, chat=planning, lumen=False)

    # Whoever makes a note of such a message holds Anna's words, although the message is her own.
    mine = ok(send(ben, planning, "Meine Worte")) and last(ben, planning)["id"]
    ok(forward(ben, planning, mine, kitchen))
    theirs = ok(ben.client.post("/api/documents", json=dict(kind="note", title="Fremd", body="Meine Worte",
                                                            operation_id=str(uuid.uuid4()), from_message=last(ben, kitchen)["id"])))
    own = ok(ben.client.post("/api/documents", json=dict(kind="note", title="Eigen", body="Meine Worte",
                                                         operation_id=str(uuid.uuid4()), from_message=mine)))
    with connection(ben.id) as db:
        taken = [db.execute("SELECT lumen_chat_taken(%s) AS yes", (thing["id"],)).fetchone()["yes"] for thing in (theirs, own)]
    assert taken == [True, False]


def test_lumen_reads_whose_words_a_forwarded_message_holds(people):
    anna, ben, cleo = people
    planning, kitchen = group(anna, ben, name="Planung"), group(ben, cleo, name="Küche")
    ok(send(anna, planning, "Der Termin steht"))
    ok(forward(ben, planning, last(ben, planning)["id"], kitchen))
    heard = tool_dispatch.invoke(running_task(cleo.account, tools_enabled=True), "lumen_chat_read", dict(chat=kitchen))["messages"]
    forwarded = [row for row in heard if row.get("text") == "Der Termin steht"]
    assert [(row["from"], row["forwarded_from"]) for row in forwarded] == [("Ben", "Anna")]


def selection(who, chat, messages, *, to=None, person=None, key=None):
    body = dict(messages=messages, key=key or str(uuid.uuid4()))
    if to is not None:
        body['to'] = to
    if person is not None:
        body['person'] = person
    return who.client.post(f"{CHATS}/{chat}/forward", json=body)


def test_selection_keeps_source_order_origins_and_retries_without_duplicates(people):
    anna, ben, cleo = people
    source, target = group(anna, ben), group(ben, cleo)
    originals = []
    for who, text in ((anna, 'Erstens'), (ben, 'Zweitens'), (anna, 'Drittens')):
        ok(send(who, source, text))
        originals.append(last(ben, source)['id'])
    key = str(uuid.uuid4())
    result = ok(selection(ben, source, originals[::-1], to=target, key=key))
    assert result['to'] == target
    rows = [row for row in show(cleo, target)['messages'] if not row['note']]
    assert [row['text'] for row in rows] == ['Erstens', 'Zweitens', 'Drittens']
    assert [row['seq'] for row in rows] == result['seqs']
    assert [row['forwarded']['sender'] for row in rows] == [anna.id, ben.id, anna.id]
    assert all(row['sender'] == ben.id and row['mentions'] == [] for row in rows)
    assert ok(selection(ben, source, originals, to=target, key=key)) == result
    assert len(texts(cleo, target)) == 3
    assert anna.client.get(f'{CHATS}/{target}').status_code == 404
    assert cleo.client.get(f'{CHATS}/{source}').status_code == 404


def test_selection_opens_one_direct_chat_and_returns_it_for_navigation(people):
    anna, ben, cleo = people
    source = group(anna, ben)
    ok(send(anna, source, 'Hallo Cleo'))
    original = last(ben, source)['id']
    before = set(listed(ben))
    key = str(uuid.uuid4())
    result = ok(selection(ben, source, [original], person=cleo.id, key=key))
    target = result['to']
    assert set(listed(ben)) - before == {target}
    assert listed(ben)[target]['kind'] == 'direct'
    assert texts(cleo, target) == ['Hallo Cleo']
    assert ok(selection(ben, source, [original], person=cleo.id, key=key)) == result
    # The existing conversation creation returns this very same chat, from either side.
    assert ok(cleo.client.post(CHATS, json=dict(person=ben.id)))['id'] == target
    assert ok(ben.client.post(CHATS, json=dict(person=cleo.id)))['id'] == target
    assert len(texts(cleo, target)) == 1
    assert anna.client.get(f'{CHATS}/{target}').status_code == 404


def test_denied_selection_never_publishes_a_partial_result_or_an_empty_direct_chat(people):
    anna, ben, cleo = people
    source, target = group(anna, ben), group(ben, cleo)
    ok(send(anna, source, 'Vor dem Beitritt'))
    old = last(ben, source)['id']
    ok(anna.client.post(f'{CHATS}/{source}/members', json=dict(people=[cleo.id])))
    ok(send(ben, source, 'Sichtbar'))
    visible = last(cleo, source)['id']
    ok(send(ben, source, 'Zurückgenommen'))
    withdrawn = last(cleo, source)['id']
    ok(withdraw(ben, source, withdrawn))
    created = show(anna, source)['messages'][0]['id']
    before = texts(ben, target)
    for hidden in (old, withdrawn, created, str(uuid.uuid4())):
        assert selection(cleo, source, [visible, hidden], to=target).status_code == 404
        assert texts(ben, target) == before
        chats_before = set(listed(cleo))
        assert selection(cleo, source, [visible, hidden], person=anna.id).status_code == 404
        assert set(listed(cleo)) == chats_before
    assert selection(anna, source, [visible], to=target).status_code == 404
    token = ben.client.headers.pop('X-Lumen-CSRF')
    assert selection(ben, source, [visible], to=target).status_code == 403
    ben.client.headers['X-Lumen-CSRF'] = token
    ok(anna.client.delete(f'{CHATS}/{source}/members/{ben.id}'))
    assert selection(ben, source, [visible], to=target).status_code == 404
    assert texts(cleo, target) == before


def test_selection_rejects_invalid_targets_and_never_trusts_supplied_words(people):
    anna, ben, cleo = people
    source = group(anna, ben)
    ok(send(anna, source, 'Original'))
    message = last(ben, source)['id']
    before = set(listed(ben))
    for ids, target in (([], dict(to=source)), ([message, message], dict(to=source)),
                        ([message], {}), ([message], dict(to=source, person=cleo.id)),
                        ([message], dict(person=ben.id)), ([message], dict(person=str(uuid.uuid4())))):
        assert selection(ben, source, ids, **target).status_code in (400, 422)
    forged = dict(messages=[message], to=source, key=str(uuid.uuid4()), text='Forged')
    assert ben.client.post(f'{CHATS}/{source}/forward', json=forged).status_code == 422
    with connection() as db:
        db.execute('UPDATE users SET active=false WHERE id=%s', (cleo.id,))
    assert selection(ben, source, [message], person=cleo.id).status_code == 400
    assert set(listed(ben)) == before and texts(anna, source) == ['Original']


def test_selection_copies_files_and_keeps_reference_rights_and_rolls_back_on_failure(people):
    anna, ben, cleo = people
    source, target = group(anna, ben), group(ben, cleo)
    file = drive(anna, 'selection.txt', b'Synthetic selection')
    ok(attach(anna, source, file['id'], text='Datei'))
    attachment = last(ben, source)['id']
    private = note(anna, 'Geheime Notiz')
    ok(post(anna, source, ref('note', private)))
    hidden = last(ben, source)['id']
    # Where nothing of the selection can go along, it is refused, and no new conversation stays behind.
    before = set(listed(ben))
    assert selection(ben, source, [hidden], person=cleo.id).status_code == 409
    assert set(listed(ben)) == before and drive_names(ben) == []
    shared = drive(anna, 'reference.txt', b'Private reference')
    share(anna, shared, ben)
    ok(post(anna, source, ref('file', shared), text='Verweis'))
    reference = last(ben, source)['id']
    names_before = drive_names(ben)
    key = str(uuid.uuid4())
    result = ok(selection(ben, source, [reference, attachment], to=target, key=key))
    rows = [row for row in show(cleo, target)['messages'] if not row['note']]
    assert [row['text'] for row in rows] == ['Datei', 'Verweis']
    assert cleo.client.get(f"{CHATS}/{target}/messages/{rows[0]['id']}/file").content == b'Synthetic selection'
    assert links(cleo, target) == [dict(locked=True, message=rows[1]['id'], how='shared')]
    assert cleo.client.get(f"/api/files/{shared['id']}/content").status_code in (403, 404)
    assert ok(selection(ben, source, [attachment, reference], to=target, key=key)) == result
    assert drive_names(ben) == sorted([*names_before, 'selection.txt']) and len(texts(cleo, target)) == 2


def test_a_selection_leaves_out_what_cannot_go_along_and_fails_whole_for_a_right_or_a_copy(people):
    anna, ben, cleo = people
    source, target = group(anna, ben), group(ben, cleo)
    ok(attach(anna, source, drive(anna, 'first.txt', b'First')['id'], text='Datei'))
    first = last(ben, source)['id']
    ok(post(anna, source, ref('note', note(anna, 'Geheime Notiz'))))
    hidden = last(ben, source)['id']
    ok(attach(anna, source, drive(anna, 'second.txt', b'Second')['id'], text='Noch eins'))
    broken = last(ben, source)['id']
    ok(selection(ben, source, [first, hidden], to=target))
    assert texts(cleo, target) == ['Datei'] and links(cleo, target) == []
    before = drive_names(ben)
    # A message one may not read stops everything.
    assert selection(ben, source, [first, str(uuid.uuid4())], to=target).status_code == 404
    # So does a copy that fails, also after an earlier one was written.
    with connection() as db:
        db.execute("UPDATE files SET sha256=%s WHERE name='second.txt'", ('f' * 64,))
    assert selection(ben, source, [first, hidden, broken], to=target).status_code == 409
    assert drive_names(ben) == before and texts(cleo, target) == ['Datei']


def test_what_is_ones_own_is_read_in_the_other_chat_too_only_where_the_page_showed_the_sentence(people):
    anna, ben, cleo = people
    planning, kitchen, garden = group(anna, ben, name="Planung"), group(anna, cleo, name="Küche"), group(anna, cleo, name="Garten")
    plan = note(anna, "Dachplan")
    ok(post(anna, planning, ref("note", plan), text="Dazu"))
    message = last(anna, planning)["id"]
    ok(forward(anna, planning, message, kitchen))
    assert links(cleo, kitchen)[0]["locked"]
    ok(anna.client.post(f"{CHATS}/{planning}/messages/{message}/forward",
                        json=dict(to=kitchen, key=str(uuid.uuid4()), read=True)))
    assert links(cleo, kitchen)[0]["read"] is True
    ok(anna.client.post(f"{CHATS}/{planning}/forward",
                        json=dict(messages=[message], to=garden, key=str(uuid.uuid4()), read=True)))
    assert links(cleo, garden)[0]["read"] is True
