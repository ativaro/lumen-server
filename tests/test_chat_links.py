"""Chat & Meet 1b: references to things of other apps (`rust/src/chat_links.rs`, migrations 284 and 305).

A reference gives nobody a right: every reader sees the thing with their own, and without one the server answers
neither its title nor its kind. Two and three accounts, always over the API.
"""
import json
import uuid

import psycopg
import pytest
from psycopg.types.json import Jsonb

from database import connection
from test_chat import CHATS, attach, drive, edit, group, last, listed, ok, people, send, show, withdraw  # noqa: F401 (fixture)
from test_inbox import allowed_target
from test_inbox_tasks import inbox_target  # noqa: F401 (fixture)

EVENT = dict(start="2026-12-15T18:00:00+01:00", end="2026-12-15T19:00:00+01:00", description="", location="")


def email(who):
    with connection() as db:
        return db.execute("SELECT email FROM users WHERE id=%s", (who.id,)).fetchone()["email"]


def share(owner, thing, recipient, kind="file"):
    ok(owner.client.post(f"/api/drive/shares/{kind}/{thing['id']}",
                         json=dict(email=email(recipient), revision=thing["revision"], role="reader")))


def note(who, title):
    return ok(who.client.post("/api/documents",
                              json=dict(kind="note", title=title, body="Inhalt", operation_id=str(uuid.uuid4()))))


def folder(who, name):
    return ok(who.client.post("/api/file-folders", json=dict(name=name, parent_id=None)))


def project(who, title):
    return ok(who.client.post("/api/project-collections", json=dict(id=str(uuid.uuid4()), title=title)))


def project_task(who, project, title):
    return ok(who.client.post(f"/api/project-collections/{project['id']}/tasks",
                              json=dict(id=str(uuid.uuid4()), title=title)))


def inbox_task(who, title):
    return ok(who.client.post("/api/inbox/tasks",
                              json=dict(operation_id=str(uuid.uuid4()), title=title, body="Inhalt", due="2026-12-20")))


def event(who, title, calendar="Haus"):
    made = ok(who.client.post("/api/calendar/local", json=dict(id=str(uuid.uuid4()), title=calendar)))
    saved = ok(who.client.post(f"/api/calendar/local/{made['id']}/events",
                               json=dict(EVENT, id=str(uuid.uuid4()), title=title)))
    return dict(saved, calendar_id=made["id"])


def stored(sql, *values):
    """What has no short way over the API here: stored as its app would leave it."""
    identity = str(uuid.uuid4())
    with connection() as db:
        db.execute(sql, (identity, *values))
    return dict(id=identity)


def mailbox(who):
    targets = [allowed_target(dict(host=uuid.uuid4().hex + ".mail.test", port=port, protocol=protocol)).json()["id"]
               for protocol, port in (("imap", 993), ("smtp", 465))]
    return stored("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target) "
                  "VALUES(%s,%s,ROW(%s::uuid,NULL::uuid)::lumen_data_owner,'Post','anna@example.test','',%s,%s)",
                  who.id, who.id, *targets)


def mail(who, subject):
    post_box = mailbox(who)
    return stored("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata) "
                  "VALUES(%s,%s,%s,'INBOX',1,1,%s)", who.id, post_box["id"],
                  Jsonb(dict(subject=subject, sender="amt@example.test")))


def recording(who, title):
    payload = drive(who, "payload.json", b"{}")
    return stored("INSERT INTO audio_records(id,user_id,title,mode,payload_revision,payload_id,creation_hash) "
                  "VALUES(%s,%s,%s,'meeting',1,%s,%s)", who.id, title, payload["id"], "0" * 64)


def system(who, name):
    return stored("INSERT INTO infrastructure_systems(id,user_id,ssh,name,kind) VALUES(%s,%s,%s,%s,'server')",
                  who.id, Jsonb(dict(hostname="haus")), name)


def incident(who, title, on):
    return stored("INSERT INTO infrastructure_incidents(id,user_id,title,systems,urgency) "
                  "VALUES(%s,%s,%s,ARRAY[%s::uuid],'notice')", who.id, title, on["id"])


def bookmark(who, name):
    ok(who.client.post("/api/bookmarks", json=dict(tiles=[dict(url="https://amt.example/dach", name=name)])))
    return next(row for row in ok(who.client.get("/api/bookmarks"))["tiles"] if row["name"] == name)


def household(who, title):
    identity = str(uuid.uuid4())
    ok(who.client.put(f"/api/household/{identity}", json=dict(id=identity, kind="contract", title=title)))
    return dict(id=identity)


def ref(kind, thing):
    return dict(kind=kind, id=thing["id"])


def post(who, chat, *links, text=""):
    return who.client.post(f"{CHATS}/{chat}/messages",
                           json=dict(text=text, reply_to=None, key=str(uuid.uuid4()), links=list(links)))


def links(who, chat, message=None):
    page = show(who, chat)
    message = message or page["messages"][-1]["id"]
    return [row for row in page["links"] if row["message"] == message]


def find(who, query=""):
    return {(row["kind"], row["title"]) for row in ok(who.client.get(f"{CHATS}/things", params=dict(query=query)))["items"]}


def test_a_card_for_who_may_see_it_and_nothing_but_a_lock_for_the_rest(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    offer = drive(anna, "Angebot Zimmerei.txt", b"Dach: 12000")
    share(anna, offer, ben)
    private = note(anna, "Materialliste geheim")

    # Words are optional: a message may be only what it points at.
    ok(post(anna, chat, ref("file", offer), ref("note", private), ref("file", offer)))
    message = last(ben, chat)
    assert message["text"] == "" and message["file"] is None
    card, locked = links(ben, chat)
    assert card == dict(kind="file", id=offer["id"], title="Angebot Zimmerei.txt", mime="text/plain", size=11,
                        message=message["id"], how="shared")
    assert ben.client.get(f"/api/files/{card['id']}/content").content == b"Dach: 12000"
    # Of the note Ben gets neither title nor kind nor id, anywhere in what the server answers him.
    assert locked == dict(locked=True, message=message["id"], how="shared")
    everything = json.dumps([show(ben, chat), ok(ben.client.get(CHATS)), ok(ben.client.get("/api/notifications"))])
    assert "Materialliste" not in everything and private["id"] not in everything
    assert [row["kind"] for row in links(anna, chat)] == ["file", "note"]
    assert listed(ben)[chat]["last"]["link"]["title"] == "Angebot Zimmerei.txt"

    ok(post(anna, chat, ref("note", private), text=""))
    assert listed(ben)[chat]["last"]["link"] == dict(locked=True)
    assert listed(anna)[chat]["last"]["link"]["title"] == "Materialliste geheim"
    # Pinned, such a message is named the same way, each with their own rights.
    ok(ben.client.post(f"{CHATS}/{chat}/messages/{last(ben, chat)['id']}/pin", json=dict(on=True)))
    assert show(ben, chat)["pins"][0]["link"] == dict(locked=True)
    assert show(anna, chat)["pins"][0]["link"]["title"] == "Materialliste geheim"
    assert "Materialliste" not in json.dumps(show(ben, chat))

    # Only what the sender sees, only known kinds, at most ten, and never an empty message.
    assert post(ben, chat, ref("note", private)).status_code == 404
    assert post(anna, chat, dict(kind="file", id=str(uuid.uuid4()))).status_code == 404
    assert post(anna, chat, dict(kind="vault", id=offer["id"])).status_code == 422
    many = [ref("note", note(anna, f"Zettel {n}")) for n in range(11)]
    assert post(anna, chat, *many).status_code == 422 and post(anna, chat).status_code == 422
    assert len(show(anna, chat)["messages"]) == 3, "nothing of the refused ones is stored"

    # A newcomer does not get the references of what was written before, not even past the API.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert show(cleo, chat)["links"] == []
    with connection(cleo.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_links").fetchone()["n"] == 0
    # Nobody attaches to someone else's message, not even past the API.
    with connection(ben.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) "
                   "VALUES(%s,%s,'shared','note',%s,%s)", (chat, message["id"], str(uuid.uuid4()), ben.id))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert ben.client.get(f"{CHATS}/{chat}").status_code == 404
    with connection(ben.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_links").fetchone()["n"] == 0


def test_every_kind_is_found_attached_and_shown(inbox_target, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    house = project(anna, "Gartenhaus Projekt")
    things = [("note", note(anna, "Gartenhaus Notiz")),
              ("file", drive(anna, "Gartenhaus Plan.txt", b"Plan")),
              ("folder", folder(anna, "Gartenhaus Ordner")),
              ("project", house),
              ("project_task", project_task(anna, house, "Gartenhaus Genehmigung")),
              ("inbox_task", inbox_task(anna, "Gartenhaus anrufen")),
              ("event", event(anna, "Gartenhaus Termin"))]
    titles = {(kind, "Gartenhaus " + title) for kind, title in [
        ("note", "Notiz"), ("file", "Plan.txt"), ("folder", "Ordner"), ("project", "Projekt"),
        ("project_task", "Genehmigung"), ("inbox_task", "anrufen"), ("event", "Termin")]}
    assert find(anna, "gartenhaus") == titles and find(ben, "gartenhaus") == set()
    assert find(anna, "genehmigung") == {("project_task", "Gartenhaus Genehmigung")}

    ok(post(anna, chat, *[ref(kind, thing) for kind, thing in things], text="Alles dazu"))
    cards = {row["kind"]: row for row in links(anna, chat)}
    assert {(kind, row["title"]) for kind, row in cards.items()} == titles
    assert cards["project_task"]["project_id"] == house["id"] and cards["project_task"]["done"] is False
    assert cards["inbox_task"]["due"] == "2026-12-20"
    assert (cards["event"]["calendar"], cards["event"]["calendar_id"]) == ("Haus", things[-1][1]["calendar_id"])
    assert cards["event"]["start"].startswith("2026-12-15T18:00")
    assert links(ben, chat) == [dict(locked=True, message=last(ben, chat)["id"], how="shared")] * 7
    assert "Gartenhaus " not in json.dumps(show(ben, chat))

    # A project does not take as material what only Chat links to.
    for kind in ("project", "inbox_task", "event", "mail", "recording", "code", "system", "incident", "bookmark",
                 "household", "memory"):
        response = anna.client.get("/api/project-collections/resources/search", params=dict(kind=kind))
        assert response.status_code == 422, response.text


def places(who, kind, thing):
    response = who.client.get(f"{CHATS}/linked", params=dict(kind=kind, id=thing["id"]))
    if response.status_code == 404:
        return None
    return [(row["chat"], row["message"], row["how"]) for row in ok(response)["places"]]


def test_the_way_back_leads_to_the_message_and_only_for_who_sees_both(inbox_target, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    house = project(anna, "Haus")
    things = [("note", note(anna, "Notiz")), ("file", drive(anna, "Plan.txt", b"Plan")),
              ("folder", folder(anna, "Ordner")), ("project", house),
              ("project_task", project_task(anna, house, "Genehmigung")),
              ("inbox_task", inbox_task(anna, "Anrufen")), ("event", event(anna, "Termin"))]
    for kind, thing in things:
        ok(post(anna, chat, ref(kind, thing), text=kind))
        message = last(anna, chat)["id"]
        assert places(anna, kind, thing) == [(chat, message, "shared")], kind
        # Whoever may not see the thing gets no place of it, in the chat or not.
        assert places(ben, kind, thing) is None and places(cleo, kind, thing) is None, kind

    plan = things[1][1]
    share(anna, plan, ben)
    share(anna, plan, cleo)
    page = ok(ben.client.get(f"{CHATS}/linked", params=dict(kind="file", id=plan["id"])))
    assert [row["text"] for row in page["places"]] == ["file"] and [row["id"] for row in page["chats"]] == [chat]
    # Cleo sees the file but is in no chat: nothing of the place, not even the chat's name.
    assert ok(cleo.client.get(f"{CHATS}/linked", params=dict(kind="file", id=plan["id"]))) == dict(places=[], chats=[], names={})

    # A new version keeps the places, also under its new id, and a file sent from the device is one too.
    newer = ok(anna.client.post("/api/files", data=dict(replaces=plan["id"]), files={"file": ("Plan.txt", b"Plan 2", "text/plain")}))
    ok(attach(anna, chat, newer["id"], text="vom Gerät"))
    sent = last(anna, chat)["id"]
    first = places(anna, "file", plan)
    assert first == places(anna, "file", newer) and len(first) == 2 and first[0] == (chat, sent, "shared")

    # Someone who joins later learns nothing of the places from before.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert places(cleo, "file", plan) == []
    assert anna.client.get(f"{CHATS}/linked", params=dict(kind="vault", id=plan["id"])).status_code == 422


def test_only_the_sender_learns_who_cannot_see_it_and_may_let_them_read_a_file(people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    offer, plans = drive(anna, "Angebot.txt", b"Dach"), folder(anna, "Pläne")
    private = note(anna, "Liste")
    share(anna, offer, ben)
    ok(post(anna, chat, ref("file", offer), ref("folder", plans), ref("note", private)))
    message = last(anna, chat)["id"]

    def mine(who=anna, sent=message):
        return {row["kind"]: row for row in links(who, chat, sent)}

    cards, both = mine(), sorted([ben.id, cleo.id])
    assert cards["file"]["blind"] == [cleo.id] and cards["file"]["share"] is True
    assert sorted(cards["folder"]["blind"]) == both and cards["folder"]["share"] is True
    assert sorted(cards["note"]["blind"]) == both and "share" not in cards["note"]
    for who in (ben, cleo):
        assert not [row for row in links(who, chat, message) if "blind" in row or "share" in row]

    def let_read(who, kind, thing, sent=message):
        return who.client.post(f"{CHATS}/{chat}/messages/{sent}/access", json=ref(kind, thing))

    assert let_read(ben, "file", offer).status_code == 404, "not his message"
    assert let_read(anna, "file", drive(anna, "Anderes.txt", b"x")).status_code == 404, "not in the message"
    assert let_read(anna, "note", private).status_code == 422, "a note has no button"
    assert ok(let_read(anna, "file", offer)) == dict(people=[cleo.id])
    assert ok(let_read(anna, "folder", plans))["people"] and ok(let_read(anna, "folder", plans)) == dict(people=[])
    # The hint goes, they can read, and in Drive it is an ordinary share for reading.
    cards = mine()
    assert "blind" not in cards["file"] and "blind" not in cards["folder"] and cards["note"]["blind"]
    assert cleo.client.get(f"/api/files/{offer['id']}/content").content == b"Dach"
    shared = ok(anna.client.get(f"/api/drive/shares/folder/{plans['id']}"))
    assert [row["role"] for row in shared["members"]] == ["reader", "reader"]
    # No address of anyone appears in what Chat answers.
    answers = json.dumps([show(anna, chat), ok(anna.client.get(CHATS)),
                          ok(anna.client.get(f"{CHATS}/linked", params=ref("file", offer)))])
    assert not [who for who in (anna, ben, cleo) if email(who) in answers]

    # Who got a file only to read can send it on, but not open it up.
    other = drive(anna, "Nur Ben.txt", b"y")
    share(anna, other, ben)
    ok(post(ben, chat, ref("file", other)))
    sent = last(ben, chat)["id"]
    card = mine(ben, sent)["file"]
    assert card["blind"] == [cleo.id] and card["share"] is False
    assert let_read(ben, "file", other, sent).status_code == 403
    assert cleo.client.get(f"/api/files/{other['id']}/content").status_code == 404

    # Whoever joins later does not read the message, so nobody is told they cannot see it.
    later = group(anna, ben)
    ok(post(anna, later, ref("note", private)))
    ok(anna.client.post(f"{CHATS}/{later}/members", json=dict(people=[cleo.id])))
    assert [row["blind"] for row in show(anna, later)["links"]] == [[ben.id]]


def test_a_file_with_a_newer_version_since_it_was_sent_can_still_be_opened_up(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    plan = drive(anna, "Plan.txt", b"Plan 1")
    ok(post(anna, chat, ref("file", plan)))
    sent = last(anna, chat)["id"]
    newer = ok(anna.client.post("/api/files", data=dict(replaces=plan["id"]), files={"file": ("Plan.txt", b"Plan 2", "text/plain")}))
    card = links(anna, chat, sent)[0]
    assert card["id"] == newer["id"] and card["blind"] == [ben.id] and card["share"] is True
    # The page sends back what its card names: the newest version, not the one the message was sent with.
    assert ok(anna.client.post(f"{CHATS}/{chat}/messages/{sent}/access", json=ref("file", card))) == dict(people=[ben.id])
    assert "blind" not in links(anna, chat, sent)[0]
    theirs = links(ben, chat, sent)[0]
    assert (theirs["id"], theirs["title"]) == (newer["id"], "Plan.txt")
    assert ben.client.get(f"/api/files/{theirs['id']}/content").content == b"Plan 2"


def test_who_manages_links_a_project_to_the_group_and_nobody_gets_a_right(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    house, bens = project(anna, "Gartenhaus"), project(ben, "Bens Projekt")

    def bind(who, value, to=chat):
        return who.client.put(f"{CHATS}/{to}/project", json=dict(id=value and value["id"]))

    assert show(anna, chat)["project"] is None
    assert bind(ben, bens).status_code == 403 and bind(ben, None).status_code == 403
    assert bind(anna, bens).status_code == 404, "only a project the manager sees"
    ok(bind(anna, house))
    assert show(anna, chat)["project"] == dict(kind="project", id=house["id"], title="Gartenhaus")
    assert show(ben, chat)["project"] == dict(locked=True)
    assert "Gartenhaus" not in json.dumps(show(ben, chat)["project"]) and house["id"] not in json.dumps(show(ben, chat))
    assert ben.client.get(f"/api/project-collections/{house['id']}").status_code == 404
    assert places(anna, "project", house) == [(chat, None, "group")] and places(ben, "project", house) is None
    # Not past the API either.
    with connection(ben.id) as db:
        assert db.execute("DELETE FROM chat_links WHERE chat_id=%s", (chat,)).rowcount == 0
    with connection(ben.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("INSERT INTO chat_links(chat_id,how,kind,resource_id,added_by) VALUES(%s,'group','project',%s,%s)",
                   (chat, bens["id"], ben.id))
    ok(bind(anna, None))
    assert show(anna, chat)["project"] is None and places(anna, "project", house) == []
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    assert bind(anna, house, direct).status_code == 409


def test_what_is_made_from_a_message_is_recorded_once_and_leads_back(inbox_target, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Wer klärt die Genehmigung?"))
    message = last(anna, chat)["id"]
    house = project(anna, "Gartenhaus")
    things = [("project_task", project_task(anna, house, "Genehmigung klären")),
              ("inbox_task", inbox_task(anna, "Amt anrufen")),
              ("note", note(anna, "Genehmigung")),
              ("event", event(anna, "Termin beim Amt"))]

    def made(who, kind, thing, sent=message):
        return who.client.post(f"{CHATS}/{chat}/messages/{sent}/made", json=ref(kind, thing))

    # Anyone who reads the message may record what they made from it, and the same once.
    for kind, thing in things:
        ok(made(anna, kind, thing))
        ok(made(anna, kind, thing))
    assert [(row["how"], row["kind"]) for row in links(anna, chat, message)] == [("made", kind) for kind, _ in things]
    assert links(ben, chat, message) == [dict(locked=True, message=message, how="made")] * 4
    assert "blind" not in json.dumps(show(anna, chat)), "only what one sends tells who cannot see it"
    for kind, thing in things:
        assert places(anna, kind, thing) == [(chat, message, "made")] and places(ben, kind, thing) is None, kind

    memo = things[2][1]
    assert made(ben, "note", memo).status_code == 404, "only what one sees"
    assert made(cleo, "note", note(cleo, "Cleos")).status_code == 404, "only who reads the message"
    system = next(row["id"] for row in show(anna, chat)["messages"] if row["note"])
    assert made(anna, "note", memo, system).status_code == 404
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert made(cleo, "note", note(cleo, "Später"), message).status_code == 404, "not from before one joined"


def test_taking_a_message_back_takes_its_references_and_keeps_what_was_made_from_it(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    offer = drive(anna, "Angebot.txt", b"Dach")
    private = note(anna, "Materialliste")
    ok(post(anna, chat, ref("file", offer), ref("note", private), text="Schau mal"))
    message = last(ben, chat)["id"]
    own = note(ben, "Rückfrage zum Dach")
    ok(ben.client.post(f"{CHATS}/{chat}/messages/{message}/made", json=ref("note", own)))
    # A reference of a message that stays is nobody's to remove, not even past the API.
    with connection(anna.id) as db:
        assert db.execute("DELETE FROM chat_links WHERE message_id=%s", (message,)).rowcount == 0

    ok(withdraw(anna, chat, message))
    assert [(row["how"], row.get("title")) for row in links(ben, chat, message)] == [("made", "Rückfrage zum Dach")]
    assert listed(ben)[chat]["last"].get("link") is None and listed(ben)[chat]["last"]["links"] == 0
    for thing, kind in ((offer, "file"), (private, "note")):
        assert ok(anna.client.get(f"{CHATS}/linked", params=ref(kind, thing)))["places"] == []
    # What was made stays, and still leads back to the place, without the words.
    [place] = ok(ben.client.get(f"{CHATS}/linked", params=ref("note", own)))["places"]
    assert (place["how"], place["message"], place["text"]) == ("made", message, "")
    assert anna.client.post(f"{CHATS}/{chat}/messages/{message}/access", json=ref("file", offer)).status_code == 404
    assert ok(anna.client.get(f"/api/documents/{private['id']}"))["title"] == "Materialliste"


def test_taking_back_leaves_what_tells_that_something_was_made_from_these_words(people):
    """Migration 285 asks the message, its sender and its references whether a thing holds another's words
    (`lumen_chat_taken`): changing and taking back leave its answers as they were."""
    anna, ben, _ = people
    chat = group(anna, ben)
    plan, offer = drive(anna, "Dachplan.txt", b"Plan"), note(anna, "Angebot")
    ok(post(anna, chat, ref("file", plan), ref("note", offer), text="Bitte bis Freitag"))
    message = last(ben, chat)["id"]
    made = f"{CHATS}/{chat}/messages/{message}/made"
    taken, hung = note(ben, "Bis Freitag"), note(ben, "Schon da")
    # One that hung on the message already and went into something else was not made from it.
    with connection() as db:
        db.execute("INSERT INTO chat_links(chat_id,message_id,how,kind,resource_id,added_by) "
                   "VALUES(%s,%s,'shared','note',%s,%s)", (chat, message, hung["id"], anna.id))
    share(anna, plan, ben)
    for kind, thing in (("note", taken), ("note", hung), ("file", plan)):
        ok(ben.client.post(made, json=ref(kind, thing)))

    def marked(*things):
        with connection(ben.id) as db:
            return [db.execute("SELECT lumen_chat_taken(%s) AS yes", (thing["id"],)).fetchone()["yes"] for thing in things]

    def stored():
        with connection() as db:
            rows = db.execute("SELECT how,resource_id::text AS id FROM chat_links WHERE message_id=%s", (message,)).fetchall()
            [row] = db.execute("SELECT sender_id::text AS sender FROM chat_messages WHERE id=%s", (message,)).fetchall()
        return row["sender"], {(row["how"], row["id"]) for row in rows}

    # What was made stays, and so does a reference somebody made something of.
    kept = {("made", taken["id"]), ("made", hung["id"]), ("made", plan["id"]), ("shared", hung["id"]), ("shared", plan["id"])}
    assert stored() == (anna.id, kept | {("shared", offer["id"])}) and marked(taken, hung) == [True, False]
    ok(edit(anna, chat, message, "Doch erst Montag"))
    assert stored() == (anna.id, kept | {("shared", offer["id"])}) and marked(taken, hung) == [True, False]
    ok(withdraw(anna, chat, message))
    assert stored() == (anna.id, kept) and marked(taken, hung) == [True, False]
    # What stayed for that record is no reference of the message any more.
    assert [row["how"] for row in links(anna, chat, message)] == ["made", "made", "made"]
    assert {(row["how"], row["id"]) for row in links(ben, chat, message)} == {
        ("made", taken["id"]), ("made", hung["id"]), ("made", plan["id"])}
    for who in (anna, ben):
        places = ok(who.client.get(f"{CHATS}/linked", params=ref("file", plan)))["places"]
        assert "shared" not in [row["how"] for row in places]
    assert anna.client.post(f"{CHATS}/{chat}/messages/{message}/access", json=ref("file", plan)).status_code == 404
    # A page that had not heard yet still makes something of the words: it is marked all the same.
    late = ok(ben.client.post("/api/documents", json=dict(kind="note", title="Spät", body="Bis Freitag",
                                                          operation_id=str(uuid.uuid4()), from_message=message)))
    assert marked(late) == [True]
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert marked(taken, hung, late) == [True, False, True]


def test_the_other_apps_attach_show_and_lead_back(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    server = system(anna, "Gartenhaus Server")
    things = [("mail", mail(anna, "Gartenhaus Angebot")),
              ("recording", recording(anna, "Gartenhaus Aufnahme")),
              ("code", ok(anna.client.post("/api/code-library", json=dict(kind="code", title="Gartenhaus App")))),
              ("system", server),
              ("incident", incident(anna, "Gartenhaus Ausfall", server)),
              ("bookmark", bookmark(anna, "Gartenhaus Amt")),
              ("household", household(anna, "Gartenhaus Vertrag"))]
    titles = {(kind, "Gartenhaus " + title) for kind, title in [
        ("mail", "Angebot"), ("recording", "Aufnahme"), ("code", "App"), ("system", "Server"),
        ("incident", "Ausfall"), ("bookmark", "Amt"), ("household", "Vertrag")]}
    assert find(anna, "gartenhaus") == titles and find(ben, "gartenhaus") == set()

    ok(post(anna, chat, *[ref(kind, thing) for kind, thing in things]))
    message = last(ben, chat)["id"]
    cards = {row["kind"]: row for row in links(anna, chat)}
    assert {(kind, row["title"]) for kind, row in cards.items()} == titles
    assert cards["mail"]["sender"] == "amt@example.test" and cards["code"]["type"] == "code"
    assert cards["household"]["type"] == "contract" and cards["incident"]["done"] is False
    assert cards["bookmark"]["url"] == "https://amt.example/dach"
    assert links(ben, chat) == [dict(locked=True, message=message, how="shared")] * len(things)
    everything = json.dumps([show(ben, chat), ok(ben.client.get(CHATS)), ok(ben.client.get("/api/notifications"))])
    assert not any(title in everything for _, title in titles)
    assert "amt@example" not in everything and "amt.example" not in everything
    for kind, thing in things:
        assert places(anna, kind, thing) == [(chat, message, "shared")], kind
        assert places(ben, kind, thing) is None, kind
        assert post(ben, chat, ref(kind, thing)).status_code == 404, kind


def test_a_conversation_with_lumen_leads_back_to_the_chat_it_was_asked_from(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(anna.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="@Lumen wann kommt der Dachdecker?", reply_to=None, key=str(uuid.uuid4()), lumen="Wann kommt er?")))
    question = last(ben, chat)["id"]
    with connection() as db:
        talk = dict(id=str(db.execute("SELECT t.conversation_id FROM tasks t JOIN chat_runs r ON r.task_id=t.id "
                                      "WHERE r.user_id=%s", (anna.id,)).fetchone()["conversation_id"]))
    assert places(anna, "conversation", talk) == [(chat, question, "asked")]
    assert places(ben, "conversation", talk) is None

    ok(post(anna, chat, ref("conversation", talk), text="Siehe"))
    sent = last(ben, chat)["id"]
    card = links(anna, chat)[0]
    assert (card["kind"], card["id"], card["task"]) == ("conversation", talk["id"], talk["id"])
    assert links(ben, chat) == [dict(locked=True, message=sent, how="shared")]
    assert places(anna, "conversation", talk) == [(chat, sent, "shared"), (chat, question, "asked")]
    # Asked "Nur ich", nothing stands in the chat, and her conversation still names where it came from.
    ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=dict(key=str(uuid.uuid4()), prompt="Nur für mich")))
    with connection() as db:
        alone = dict(id=str(db.execute("SELECT t.conversation_id FROM tasks t JOIN chat_runs r ON r.task_id=t.id "
                                       "WHERE r.user_id=%s AND r.message_id IS NULL", (anna.id,)).fetchone()["conversation_id"]))
    if alone != talk:
        assert places(anna, "conversation", alone) == [(chat, None, "asked")]


def test_a_memory_or_entry_made_from_anothers_message_leads_back_and_stays_theirs(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Der Wartungsvertrag läuft im Mai aus"))
    message = last(anna, chat)["id"]
    memory = ok(anna.client.post("/api/documents", json=dict(
        kind="memory", title="Wartung", body="Mai", confirmed=False, memory_kind="fact",
        operation_id=str(uuid.uuid4()), from_message=message)))
    entry = household(anna, "Wartungsvertrag")
    ok(anna.client.post(f"{CHATS}/{chat}/messages/{message}/made", json=ref("household", entry)))
    for kind, thing in (("memory", memory), ("household", entry)):
        assert places(anna, kind, thing) == [(chat, message, "made")], kind
        assert places(ben, kind, thing) is None, kind
        with connection(anna.id) as db:
            assert db.execute("SELECT lumen_chat_taken(%s) AS taken", (thing["id"],)).fetchone()["taken"], kind
    # "Aus Lumen" offers no memory: nobody else could read it.
    assert not {kind for kind, _ in find(anna, "wartung")} & {"memory"}
    # A project made this way would hold nothing of the message: only the note and the memory take it along.
    assert anna.client.post("/api/documents", json=dict(
        kind="project", title="x", body="x", operation_id=str(uuid.uuid4()), from_message=message)).status_code == 422


@pytest.mark.parametrize("forwarded", [False, True])
def test_contact_draft_and_code_keep_the_source_with_the_new_entry(people, forwarded):
    from test_chat_forward import forward

    anna, ben, cleo = people
    chat = group(anna, ben)
    text = "Angaben aus dem Gespräch"
    ok(send(ben, chat, text))
    message = last(anna, chat)["id"]
    other = ben
    if forwarded:
        destination = group(anna, cleo)
        ok(forward(anna, chat, message, destination))
        chat, other = destination, cleo
        copied = last(anna, chat)
        assert copied["sender"] == anna.id and copied["forwarded"]["sender"] == ben.id
        message = copied["id"]
    account = mailbox(anna)["id"]
    entries = [
        ("contact", "/api/inbox/contacts", dict(id=str(uuid.uuid4()), name="Mia", note=text)),
        ("mail_draft", "/api/inbox/drafts", dict(id=str(uuid.uuid4()), account_id=account, subject="Frage", body=text)),
        ("code", "/api/code-library?operation_id=" + str(uuid.uuid4()),
         dict(kind="code", title="Auswertung", definition=dict(prompt=text))),
    ]
    for kind, path, body in entries:
        # A missing source rolls back the ordinary create. The same identity can then be used.
        table = {"contact": "inbox_contacts", "mail_draft": "mail_drafts", "code": "code_library"}[kind]
        with connection(anna.id) as db:
            before = db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
        assert anna.client.post(path, json=dict(body, from_message=str(uuid.uuid4()))).status_code == 404
        with connection(anna.id) as db:
            assert db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == before
        body_with_source = dict(body, from_message=message)
        result = ok(anna.client.post(path, json=body_with_source))
        assert ok(anna.client.post(path, json=body_with_source))["id"] == result["id"]
        assert places(anna, kind, result) == [(chat, message, "made")]
        assert places(other, kind, result) is None
        with connection(anna.id) as db:
            assert db.execute(f"SELECT count(*) AS n FROM {table} WHERE id=%s", (result["id"],)).fetchone()["n"] == 1
            assert db.execute("SELECT lumen_chat_taken(%s) AS yes", (result["id"],)).fetchone()["yes"]
        if kind == "mail_draft":
            assert (result["state"], result["recipients"], result["body"]) == ("pending", [], text)
        elif kind == "contact":
            assert result["note"] == text
        else:
            assert result["definition"]["prompt"] == text and result["last_task"] is None
    assert [row["kind"] for row in links(anna, chat, message)] == [kind for kind, _, _ in entries]
    assert links(other, chat, message) == [dict(locked=True, message=message, how="made")] * len(entries)


def test_chat_link_constraint_preserves_every_existing_kind(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Verweise"))
    message = last(anna, chat)["id"]
    previous = {"note", "file", "folder", "project", "project_task", "inbox_task", "event",
                "mail", "conversation", "recording", "code", "system", "incident", "bookmark", "household", "memory"}
    insert = """INSERT INTO chat_links(chat_id,message_id,added_by,how,kind,resource_id)
                VALUES(%s,%s,%s,%s,%s,gen_random_uuid())"""
    with connection(anna.id) as db:
        for how in ("made", "shared"):
            for kind in previous:
                db.execute(insert, (chat, message, anna.id, how, kind))
        for kind in ("contact", "mail_draft", "vault_entry"):
            db.execute(insert, (chat, message, anna.id, "made", kind))
            with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
                db.execute(insert, (chat, message, anna.id, "shared", kind))


def test_vault_origin_is_personal_and_committed_with_the_current_ciphertext(vault_storage, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Nachricht für den Tresor"))
    message = last(anna, chat)["id"]
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"opaque-fixture"
    first, branch, entry = (str(uuid.uuid4()) for _ in range(3))
    route = "/api/vault/personal/versions/"
    params = dict(from_message=message, entry=entry)
    assert cleo.client.post(route + first, params=params, content=blob).status_code == 404
    assert ok(cleo.client.get(route.rstrip("/"))) == []
    for _ in range(2):
        assert ok(anna.client.post(route + first, params=params, content=blob))["applied"]
    assert not ok(anna.client.post(route + branch, params=dict(params, entry=str(uuid.uuid4())), content=blob))["applied"]
    assert links(anna, chat, message) == [dict(id=entry, kind="vault_entry", how="made", message=message)]
    assert links(ben, chat, message) == [dict(locked=True, how="made", message=message)]
    assert places(anna, "vault_entry", dict(id=entry)) == [(chat, message, "made")]
    assert places(ben, "vault_entry", dict(id=entry)) is None
    assert post(anna, chat, ref("vault_entry", dict(id=entry))).status_code == 422


def test_chat_alarm_validates_chat_and_manage_rights_and_uses_the_normal_incident(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    system_id = system(cleo, "Testsystem")["id"]
    path = f"/api/infrastructure/systems/{system_id}/report?owner={cleo.id}"
    text = "Ein Dienst meldet Verzögerung."
    ok(send(ben, chat, text))
    message = last(anna, chat)["id"]

    def report(who, source=message):
        return who.client.post(path, json=dict(from_message=source))

    assert report(cleo).status_code == 404
    assert report(anna).status_code == 404
    with connection() as db:
        db.execute("INSERT INTO infrastructure_shares(owner_id,user_id,role) VALUES(%s,%s,'change')", (cleo.id, anna.id))
    assert report(anna).status_code == 403
    assert system_id not in str(ok(anna.client.get("/api/infrastructure/report-systems")))
    with connection() as db:
        db.execute("UPDATE infrastructure_shares SET role='manage' WHERE owner_id=%s AND user_id=%s", (cleo.id, anna.id))
    assert system_id in str(ok(anna.client.get("/api/infrastructure/report-systems")))
    result = ok(report(anna))
    assert ok(report(anna)) == result
    ok(send(ben, chat, "Weitere Meldung"))
    second = last(anna, chat)["id"]
    assert ok(report(anna, second)) == result
    iid = result["id"]
    detail = ok(anna.client.get(f"/api/infrastructure/incidents/{iid}?owner={cleo.id}"))
    events = [e["text"] for e in detail["entries"] if e["kind"] == "event"]
    assert len(events) == 2 and text in events[0] and "Weitere Meldung" in events[1]
    assert links(anna, chat, message)[0]["owner"] == cleo.id
    assert links(ben, chat, message) == [dict(locked=True, how="made", message=message)]
    assert set(places(anna, "incident", result)) == {(chat, m, "made") for m in (message, second)}
    # An ordinary event from that system joins this same incident and keeps its own replay key.
    key = ok(cleo.client.post(f"/api/infrastructure/systems/{system_id}/event-key", json={}))["token"]
    for duplicate in (False, True):
        answer = cleo.client.post(f"/api/infrastructure-events/{system_id}", headers={"Authorization": "Bearer " + key},
                                  json=dict(id="queue", event="Warteschlange", data={}))
        assert answer.status_code == 202 and answer.json()["duplicate"] is duplicate
    detail = ok(anna.client.get(f"/api/infrastructure/incidents/{iid}?owner={cleo.id}"))
    assert len([e for e in detail["entries"] if e["kind"] == "event"]) == 3
    with connection() as db:
        row = db.execute("SELECT tasks FROM infrastructure_incidents WHERE id=%s", (iid,)).fetchone()
        assert len(row["tasks"]) == 1
        prompt = db.execute("SELECT prompt FROM tasks WHERE id=%s", (row["tasks"][0],)).fetchone()["prompt"]
        assert text not in prompt and iid in prompt
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s AND source_key=%s",
                          (cleo.id, "infrastructure-incident:" + iid)).fetchone()["n"] == 1
        db.execute("DELETE FROM infrastructure_shares WHERE owner_id=%s AND user_id=%s", (cleo.id, anna.id))
    assert places(anna, "incident", result) is None and report(anna).status_code == 404
