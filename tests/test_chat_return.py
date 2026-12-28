"""Whoever is brought back into a group reads again what she could read before (migration 473, `lumen_chat_spans`).

What was written while she was away stays hidden everywhere: history, search, quotes, threads, files, pins, what was
said in meetings, what Lumen reads for her, and the database itself. So does what was put on an older message
meanwhile: reactions, pins, marks, what was made from it and letting what it carries be read.
"""
import time
import uuid

import psycopg
import pytest

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import (CHATS, attach, changed, cursor, drive, edit, group, last, listed, ok, pin, react, reads, send,
                       sees_nothing, show, texts, withdraw)
from test_chat_links import end, folder, lend, links, note, post, read, ref
from test_chat_lumen import asked, asks_alone, claimed, heard, people as people, refused
from test_rust_api import rust_server as rust_server
from test_search import hits, said, written


def leave(who, chat, member):
    ok(who.client.delete(f"{CHATS}/{chat}/members/{member.id}"))


def back(who, chat, member):
    ok(who.client.post(f"{CHATS}/{chat}/members", json=dict(people=[member.id])))


def every(who, chat):
    """All messages the pages hold, paging back from the newest."""
    found, before = [], None
    while True:
        page = show(who, chat, **(dict(before=before) if before else {}))
        found = page["messages"] + found
        if not page["older"]:
            return found
        before = found[0]["seq"]


def words(who, chat):
    return [row["text"] for row in every(who, chat) if not row["note"]]


def counted(who, chat):
    with connection(who.id) as db:
        return db.execute("SELECT count(*) AS n FROM chat_messages WHERE chat_id=%s AND note IS NULL",
                          (chat,)).fetchone()["n"]


def test_who_comes_back_reads_what_she_had_and_nothing_written_meanwhile(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    question = written(anna, chat, "Butter vorher")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Faden vorher", reply_to=question["id"], key=str(uuid.uuid4()), in_thread=True)))
    ok(send(ben, chat, "Von Ben vorher"))
    own = last(ben, chat)["id"]
    plan = drive(anna, "plan.txt", b"Inhalt")
    ok(attach(anna, chat, plan["id"]))
    carried = last(ben, chat)["id"]
    ok(pin(anna, chat, question["id"]))

    leave(anna, chat, ben)
    hidden = written(anna, chat, "Butter dazwischen")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Faden dazwischen", reply_to=question["id"], key=str(uuid.uuid4()), in_thread=True)))
    ok(attach(anna, chat, drive(anna, "geheim.txt", b"Inhalt geheim")["id"]))
    unseen = last(anna, chat)["id"]
    ok(pin(anna, chat, hidden["id"]))
    sees_nothing(ben, chat, "Butter")
    assert counted(ben, chat) == 0 and hits(ben, q="butter") == []

    before = cursor(ben)
    back(anna, chat, ben)
    assert changed(ben, before) == [chat]
    ok(send(cleo, chat, "Butter danach"))
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Antwort darauf", reply_to=hidden["id"], key=str(uuid.uuid4()))))

    assert words(ben, chat) == ["Butter vorher", "Faden vorher", "Von Ben vorher", "", "Butter danach", "Antwort darauf"]
    page = show(ben, chat)
    assert not reads(page, "dazwischen") and not reads(page, "geheim.txt")
    assert [row["text"] for row in page["messages"] if not row["note"]][-1] == "Antwort darauf"
    assert last(ben, chat)["quote"] is None, "no preview of what was written meanwhile"
    assert [pinned["text"] for pinned in page["pins"]] == ["Butter vorher"]
    assert [(t["count"], t["first"]["text"]) for t in page["threads"]] == [(1, "Butter vorher")]
    assert [row["text"] for row in show(ben, chat, thread=question["seq"])["messages"]] == ["Butter vorher", "Faden vorher"]
    assert [row["text"] for row in show(ben, chat, at=hidden["seq"])["messages"] if not row["note"]][-1] == "Antwort darauf"
    assert ben.client.get(f"{CHATS}/{chat}", params=dict(around=hidden["id"])).status_code == 404
    # What she had read stays read: only what came since she is back counts.
    assert listed(ben)[chat]["unread"] == 2

    assert said(ben, q="butter") == ["Butter danach", "Butter vorher"]
    assert said(ben, q="butter", chat=chat) == ["Butter danach", "Butter vorher"]
    # The name and the words of a file she could read before are found again, those of the other are not.
    assert [hit["file"]["name"] for hit in hits(ben, q="plan", chat=chat) if hit.get("file")] == ["plan.txt"]
    assert hits(ben, q="geheim", chat=chat) == []

    assert ben.client.get(f"{CHATS}/{chat}/messages/{carried}/file").content == b"Inhalt"
    assert ben.client.get(f"{CHATS}/{chat}/messages/{unseen}/file").status_code == 404
    shared = ok(ben.client.get(f"{CHATS}/{chat}/shared"))["messages"]
    assert [row["id"] for row in shared] == [carried]

    assert react(ben, chat, question["id"]).status_code == 200
    assert react(ben, chat, hidden["id"]).status_code == 404 and pin(ben, chat, hidden["id"]).status_code == 404
    # Reading comes back, changing does not: as before, what came before she was added again is not hers to change.
    assert edit(ben, chat, own, "Von Ben geändert").status_code == 404 and withdraw(ben, chat, own).status_code == 404

    # Past the API: the rules of the tables say the same.
    assert counted(ben, chat) == 6
    with connection(ben.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_messages WHERE id=%s", (hidden["id"],)).fetchone()["n"] == 0
        assert db.execute("SELECT count(*) AS n FROM chat_pins").fetchone()["n"] == 1
    for statement in ("SELECT * FROM chat_past", "DELETE FROM chat_past", "SELECT * FROM lumen_chat_spans("
                      f"'{chat}','{ben.id}')"):
        with connection(ben.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(statement)

    # A second time away: both earlier stretches are hers again, both gaps stay closed.
    leave(ben, chat, ben)
    ok(send(anna, chat, "Zweite Lücke"))
    sees_nothing(ben, chat, "Butter")
    back(anna, chat, ben)
    assert words(ben, chat) == ["Butter vorher", "Faden vorher", "Von Ben vorher", "", "Butter danach",
                                "Antwort darauf"]
    assert counted(ben, chat) == 6 and said(ben, q="lücke") == [] and said(ben, q="butter") == [
        "Butter danach", "Butter vorher"]
    # Who joins for the first time reads from then on, as before.
    newcomer = group(anna, ben)
    ok(send(anna, newcomer, "Vor Cleo"))
    back(anna, newcomer, cleo)
    assert texts(cleo, newcomer) == [] and said(cleo, q="vor cleo") == []


def test_pages_go_back_across_a_gap_longer_than_a_page(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Alt"))
    leave(anna, chat, ben)
    with connection() as db:
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body) SELECT %s,%s,'Lücke '||g "
                   "FROM generate_series(1,120) AS g", (chat, anna.id))
    back(anna, chat, ben)
    with connection() as db:
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body) SELECT %s,%s,'Neu '||g "
                   "FROM generate_series(1,50) AS g", (chat, anna.id))
    newest = show(ben, chat)
    assert newest["older"] and newest["messages"][0]["text"] == "Neu 1"
    older = show(ben, chat, before=newest["messages"][0]["seq"])
    assert [row["text"] for row in older["messages"] if not row["note"]] == ["Alt"] and not older["older"]
    first = older["messages"][0]["seq"]  # the line that the group was made
    ahead = show(ben, chat, after=first)["messages"]
    assert [row["text"] for row in ahead if not row["note"]][:3] == ["Alt", "Neu 1", "Neu 2"]
    around = show(ben, chat, at=first)
    assert not reads(around, "Lücke")
    assert [row["text"] for row in around["messages"] if not row["note"]][:2] == ["Alt", "Neu 1"]


def test_what_was_said_in_a_meeting_meanwhile_stays_hidden(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Los"))

    def spoke(line):
        with connection() as db:
            meeting = db.execute("INSERT INTO chat_meetings(id,chat_id,created_by) VALUES(%s,%s,%s) RETURNING id",
                                 (uuid.uuid4(), chat, anna.id)).fetchone()["id"]
            db.execute("UPDATE chat_meetings SET ended=clock_timestamp() WHERE id=%s", (meeting,))
            db.execute("INSERT INTO meeting_lines(chat_id,meeting_id,speaker,said,words) "
                       "VALUES(%s,%s,'Anna',clock_timestamp(),%s)", (chat, meeting, line))

    spoke("Quitte vorher")
    leave(anna, chat, ben)
    spoke("Quitte dazwischen")
    back(anna, chat, ben)
    spoke("Quitte danach")
    assert said(ben, q="quitte") == ["Quitte danach", "Quitte vorher"]
    with connection(ben.id) as db:
        assert [row["words"] for row in db.execute("SELECT words FROM meeting_lines ORDER BY seq").fetchall()] == [
            "Quitte vorher", "Quitte danach"]
    task = claimed(ok(asks_alone(ben, chat, "Was wurde gesagt?"))["task"])
    found = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"]
    assert [row["text"] for row in found if row.get("spoken")] == ["Quitte vorher", "Quitte danach"]
    assert "dazwischen" not in str(found)


def test_who_comes_back_is_named_again_on_an_old_message(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    old = written(anna, chat, "Ben, denk an den Kuchen")["id"]
    leave(anna, chat, ben)
    ok(send(anna, chat, "Ohne Ben"))
    back(anna, chat, ben)
    ok(edit(anna, chat, old, "@Ben denk an den Kuchen"))
    assert listed(ben)[chat]["mentioned"] is False, "read already: the list does not count it anew"
    with connection() as db:
        keys = [row["source_key"] for row in db.execute(
            "SELECT source_key FROM notifications WHERE user_id=%s AND origin->>'id'=%s", (ben.id, chat)).fetchall()]
    assert f"chat:{chat}:mention" in keys


def test_a_chat_and_an_account_can_go_with_what_is_remembered(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(send(anna, chat, "Hallo"))
    leave(anna, chat, ben)
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM chat_past WHERE chat_id=%s", (chat,)).fetchone()["n"] == 1
        db.execute("DELETE FROM chats WHERE id=%s", (chat,))
        assert db.execute("SELECT count(*) AS n FROM chat_past WHERE chat_id=%s", (chat,)).fetchone()["n"] == 0


def test_lumen_in_the_chat_reads_what_everybody_there_can_read(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Butter vorher"))
    leave(anna, chat, ben)
    ok(send(anna, chat, "Butter dazwischen"))
    back(anna, chat, ben)
    ok(send(anna, chat, "Butter danach"))

    def found(who):
        task = asked(who, chat, "@Lumen, wo ist die Butter?")
        hits = tool_dispatch.invoke(task, "lumen_chat_read", dict(query="Butter "))["hits"]
        return ([text for text in heard(task) if text.startswith("Butter")],
                [row["text"] for row in hits if row["text"].startswith("Butter")])

    # What was before is everybody's again; what she missed stays out of the answer all of them read, also his.
    assert found(ben) == (["Butter vorher", "Butter danach"], ["Butter danach", "Butter vorher"])
    assert found(anna) == (["Butter vorher", "Butter danach"], ["Butter danach", "Butter vorher"])
    # Whoever is new reads nothing from before, so there Lumen does not either.
    back(anna, chat, cleo)
    assert found(ben) == ([], [])


def test_a_text_changed_while_she_was_away_stays_hidden(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(send(anna, chat, "Bleibt so"))
    ok(send(anna, chat, "Zuerst harmlos"))
    changed_one = last(anna, chat)["id"]
    leave(anna, chat, ben)
    ok(edit(anna, chat, changed_one, "Geheim jetzt"))
    back(anna, chat, ben)
    assert words(ben, chat) == ["Bleibt so"] and counted(ben, chat) == 1
    assert said(ben, q="geheim") == [] and said(anna, q="geheim") == ["Geheim jetzt"]
    task = asked(cleo, chat, "@Lumen, was steht hier?")
    assert "Bleibt so" in heard(task) and "Geheim jetzt" not in heard(task)
    # Changed again now that she is back: written for her too.
    ok(edit(anna, chat, changed_one, "Für alle"))
    assert words(ben, chat)[:2] == ["Bleibt so", "Für alle"]


def test_only_readers_of_the_current_message_get_the_folder(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    plans = folder(anna, "Pläne")
    ok(post(anna, chat, ref("folder", plans), text="Entwurf"))
    message = last(ben, chat)["id"]
    leave(anna, chat, ben)
    ok(edit(anna, chat, message, "Neue Pläne"))
    back(anna, chat, ben)
    assert words(ben, chat) == []
    blind = links(anna, chat, message)[0]["blind"]
    shared = ok(anna.client.post(f"{CHATS}/{chat}/messages/{message}/access", json=dict(ref("folder", plans), people=blind)))
    members = ok(anna.client.get(f"/api/drive/shares/folder/{plans['id']}"))["members"]
    assert set(blind) == set(shared["people"]) == {m["recipient"]["id"] for m in members} == {cleo.id}


def mark(who, chat, label, message):
    """As `chat_marks::set` stores it after her yes."""
    with connection() as db:
        db.execute("INSERT INTO chat_marks(message_id,chat_id,label,added_by) VALUES(%s,%s,%s,%s)",
                   (message["id"], chat, label, who.id))


def made(who, chat, message, name):
    tile = ok(who.client.post("/api/bookmarks", json=dict(tiles=[dict(url="https://example.org", name=name)])))["tiles"][0]
    ok(who.client.post(f"{CHATS}/{chat}/messages/{message['id']}/made", json=dict(kind="bookmark", id=tile["id"])))


def put_on(who, chat):
    """What of the reactions, pins, marks and records of things made from a message her page and the database hold."""
    page = show(who, chat)
    with connection(who.id) as db:
        stored = [db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
                  for table in ("chat_reactions", "chat_pins", "chat_marks", "chat_links WHERE how='made'")]
    found = (sorted(row["sign"] for row in page["reactions"]), sorted(row["text"] for row in page["pins"]),
             sorted(row["label"] for row in page["marks"]), sum(row["how"] == "made" for row in page["links"]))
    assert stored == [len(found[0]), len(found[1]), len(found[2]), found[3]], (stored, found)
    return found


def test_what_was_put_on_an_old_message_while_she_was_away_stays_hidden(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    cake = written(anna, chat, "Kuchen am Samstag")
    table = written(anna, chat, "Tisch am Sonntag")
    ok(react(anna, chat, cake["id"]))
    ok(pin(anna, chat, table["id"]))
    mark(anna, chat, "Feier", table)
    made(anna, chat, table, "Tischplan")

    leave(anna, chat, ben)
    ok(react(anna, chat, cake["id"], "❤️"))
    ok(pin(anna, chat, cake["id"]))
    mark(anna, chat, "Ben rauswerfen Montag", cake)
    made(anna, chat, cake, "Ersatz suchen")
    back(anna, chat, ben)
    ok(react(cleo, chat, cake["id"], "😄"))

    everything = (sorted(["👍", "❤️", "😄"]), ["Kuchen am Samstag", "Tisch am Sonntag"],
                  ["Ben rauswerfen Montag", "Feier"], 2)
    assert put_on(anna, chat) == everything == put_on(cleo, chat)
    assert put_on(ben, chat) == (sorted(["👍", "😄"]), ["Tisch am Sonntag"], ["Feier"], 1)

    def marked(task, query):
        return [(row["text"], row.get("mark")) for row in
                tool_dispatch.invoke(task, "lumen_chat_read", dict(query=query))["hits"]]

    alone = running_task(ben.account, tools_enabled=True)
    assert marked(alone, "rauswerfen") == [] and marked(alone, "Feier") == [("Tisch am Sonntag", "Feier")]
    # Asked openly, by one who never left: he reads the answer, so his time away bounds it.
    open_one = asked(cleo, chat, "@Lumen, was ist markiert?")
    assert marked(open_one, "rauswerfen") == [] and marked(open_one, "Feier") == [("Tisch am Sonntag", "Feier")]
    rows = tool_dispatch.invoke(open_one, "lumen_chat_read", dict(chat=chat))["messages"]
    assert {row["text"]: row.get("mark") for row in rows if row.get("text", "").endswith(("Samstag", "Sonntag"))} == {
        "Kuchen am Samstag": None, "Tisch am Sonntag": "Feier"}
    # Alone, whoever never left reads all of them.
    assert marked(running_task(cleo.account, tools_enabled=True), "rauswerfen") == [
        ("Kuchen am Samstag", "Ben rauswerfen Montag")]
    # The pin he does not see does not keep him from pinning.
    ok(pin(ben, chat, cake["id"]))
    assert put_on(ben, chat)[1] == ["Kuchen am Samstag", "Tisch am Sonntag"] == put_on(anna, chat)[1]


def test_permission_for_an_attachment_given_during_absence_is_not_for_her_lumen(people):
    from test_chat_lumen import access, attached, files_of
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    sent = attached(anna, chat, drive(anna, "Plan.txt", b"Hausgarten"), read=False)
    leave(anna, chat, ben)
    ok(access(anna, chat, sent["id"]))
    back(anna, chat, ben)
    # A retry must not move the original permission to a time when Ben was back.
    ok(access(anna, chat, sent["id"]))
    assert ben.client.get(f"{CHATS}/{chat}/messages/{sent['id']}/file").content == b"Hausgarten"
    query = dict(chat=chat, number=sent["seq"], item=11)
    private = claimed(ok(asks_alone(ben, chat, "Was steht in der Datei?"))["task"])
    public = asked(anna, chat, "@Lumen, was steht in der Datei?")
    for task in (private, public):
        assert sent["seq"] not in files_of(task, chat)
        refused(task, "lumen_chat_read", query)
        assert not tool_dispatch.invoke(task, "lumen_chat_read", dict(query="Hausgarten"))["hits"]
    there = claimed(ok(asks_alone(cleo, chat, "Was steht in der Datei?"))["task"])
    assert tool_dispatch.invoke(there, "lumen_chat_read", query)["text"] == "Hausgarten"
    ok(access(anna, chat, sent["id"], "DELETE"))
    ok(access(anna, chat, sent["id"]))
    assert tool_dispatch.invoke(private, "lumen_chat_read", query)["text"] == "Hausgarten"


def test_a_folder_share_needs_the_recipients_shown_before_the_click(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    plans = folder(anna, "Pläne")
    item = ref("folder", plans)
    ok(post(anna, chat, item))
    message = last(anna, chat)["id"]
    path = f"{CHATS}/{chat}/messages/{message}/access"
    leave(anna, chat, ben)
    shown = links(anna, chat, message)[0]["blind"]
    assert shown == [cleo.id]
    back(anna, chat, ben)
    # A client showing no recipients sends an empty list. Older clients omit the field.
    assert anna.client.post(path, json=dict(item, people=[])).status_code == 409
    assert anna.client.post(path, json=dict(item, people=shown)).status_code == 409
    assert not ok(anna.client.get(f"/api/drive/shares/folder/{plans['id']}"))["members"]
    current = links(anna, chat, message)[0]["blind"]
    assert sorted(current) == sorted([ben.id, cleo.id])
    assert sorted(ok(anna.client.post(path, json=dict(item, people=current)))["people"]) == sorted(current)


def test_what_is_let_be_read_while_she_was_away_is_not_hers(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    sent = {}
    for name, thing in (("open", note(anna, "Offen vorher")), ("later", note(anna, "Später freigegeben"))):
        ok(post(anna, chat, (lend if name == "open" else ref)("note", thing)))
        message = last(ben, chat)
        sent[name] = thing, message["id"], message["seq"]
    (before, first, _), (later, second, number) = sent["open"], sent["later"]
    assert read(ben, chat, second, later).status_code == 404

    leave(anna, chat, ben)
    ok(anna.client.patch(f"/api/documents/{later['id']}", json=dict(revision=1, title="Ohne Ben", body="Geheimplan")))
    ok(anna.client.post(f"{CHATS}/{chat}/messages/{second}/access", json=ref("note", later)))
    back(anna, chat, ben)

    assert ok(read(ben, chat, first, before))["text"] == "Inhalt", "let be read before: still"
    assert read(ben, chat, second, later).status_code == 404
    assert links(ben, chat, second) == [dict(locked=True, message=second, how="shared")]
    assert "Ohne Ben" not in str(show(ben, chat)) + str(ok(ben.client.get(CHATS)))
    assert hits(ben, q="geheimplan") == []
    assert ok(read(cleo, chat, second, later))["text"] == "Geheimplan"
    # Lumen asked openly reads it for nobody, since he reads the answer.
    task = asked(cleo, chat, "@Lumen, was steht in den Notizen?")
    rows = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"]
    named = [thing["title"] for row in rows for thing in row.get("readable", [])]
    assert named == ["Offen vorher"]
    refused(task, "lumen_chat_read", dict(chat=chat, number=number, item=1))
    assert tool_dispatch.invoke(task, "lumen_chat_read", dict(query="Geheimplan"))["hits"] == []
    # The control: asked alone, from this chat (the note is closed to Lumen elsewhere), she gets it from Lumen too.
    alone = claimed(ok(asks_alone(cleo, chat, "Was steht in den Notizen?"))["task"])
    assert tool_dispatch.invoke(alone, "lumen_chat_read", dict(chat=chat, number=number, item=1))["text"] == "Geheimplan"
    assert [hit["number"] for hit in tool_dispatch.invoke(alone, "lumen_chat_read", dict(query="Geheimplan"))["hits"]] == [
        number]
    # Ended and let be read anew now that he is back: his too.
    ok(end(anna, chat, second, later))
    ok(anna.client.post(f"{CHATS}/{chat}/messages/{second}/access", json=ref("note", later)))
    assert ok(read(ben, chat, second, later))["text"] == "Geheimplan"


def test_a_note_opened_for_writing_while_away_stays_hidden_on_return(rust_server, people):
    from test_chat_note import path, read as open_note, save

    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    thing = note(anna, "Liste")
    ok(post(anna, chat, lend("note", thing)))
    message = last(ben, chat)["id"]
    assert ok(read(ben, chat, message, thing))["text"] == "Inhalt"
    leave(anna, chat, ben)
    ok(anna.client.post(f"{CHATS}/{chat}/messages/{message}/access", json=dict(ref("note", thing), write=True)))
    back(anna, chat, ben)
    assert links(cleo, chat, message)[0]["write"]
    assert links(ben, chat, message) == [dict(locked=True, message=message, how="shared")]
    assert read(ben, chat, message, thing).status_code == 404
    at = path(chat, message, thing)
    assert open_note(rust_server, ben, at).status_code == 404
    assert save(rust_server, ben, at, thing, "Neu").status_code == 404
    task = claimed(ok(asks_alone(ben, chat, "Ergänze die Liste."))["task"])
    refused(task, "lumen_notes_propose_edit", dict(id=thing["id"], revision=1, append="Neu", reason="Liste"))


def test_her_old_release_ends_with_the_removal_also_beside_the_thing(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    mine = note(ben, "Bens Zettel")
    ok(post(ben, chat, lend("note", mine)))
    message = last(ben, chat)["id"]

    def said_readable():
        places = ok(ben.client.get(f"{CHATS}/linked", params=ref("note", mine)))["places"]
        return [(place["message"], place.get("readable", False)) for place in places]

    assert said_readable() == [(message, True)]
    leave(anna, chat, ben)
    back(anna, chat, ben)
    assert read(anna, chat, message, mine).status_code == 404
    assert said_readable() == [(message, False)]
    path = f"{CHATS}/{chat}/messages/{message}/access"
    assert ben.client.post(path, json=ref("note", mine)).status_code == 404


def test_a_long_time_away_costs_who_came_back_nothing(people):
    """Every page and refresh of who came back stays at what she reads, however much stays hidden."""
    anna, ben, _ = people
    chat = group(anna, ben)
    question = written(anna, chat, "Faden")
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Antwort im Faden", reply_to=question["id"], key=str(uuid.uuid4()), in_thread=True)))
    leave(anna, chat, ben)
    with connection() as db:
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body) SELECT %s,%s,'Lücke '||g "
                   "FROM generate_series(1,100000) AS g", (chat, anna.id))
        db.execute("ANALYZE chat_messages")
    back(anna, chat, ben)
    ok(send(anna, chat, "Danach"))
    page = show(ben, chat)["messages"]
    first, newest = page[0]["seq"], page[-1]["seq"]
    before_gap = [row for row in page if row["text"] == "Antwort im Faden"][0]["seq"]

    def best(who, **span):
        times = []
        for _ in range(5):
            start = time.monotonic()
            show(who, chat, **span)
            times.append(time.monotonic() - start)
        return min(times)

    # Against an ordinary page of who was never away: the same numbers would hand her the whole gap to read.
    ordinary = best(anna)
    for span in (dict(), {"after": newest, "from": first}, {"after": before_gap, "from": first, "to": before_gap}):
        hers = best(ben, **span)
        assert hers < ordinary + 0.15, (span, hers, ordinary)
