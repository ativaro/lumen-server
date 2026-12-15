"""One search for all apps (`rust/src/search.rs`, migration 294) and the stretch of a chat a hit opens.

Nobody finds what they could not read: membership, the time of joining, words changed or taken back, foreign accounts.
"""
import uuid

from database import connection
from test_chat import CHATS, attach, drive, edit, group, ok, people as people, person, react, send, show, withdraw
from test_chat_links import note, post, ref

FIND = "lumen_chat_find(text[],uuid,timestamptz,timestamptz,boolean,uuid,bigint,integer)"


def search(who, **asked):
    return ok(who.client.get("/api/search", params=asked))


def hits(who, **asked):
    """The chat messages an answer holds."""
    return next((g["hits"] for g in search(who, **asked)["groups"] if g["app"] == "chat"), [])


def said(who, **asked):
    return [row["text"] for row in hits(who, **asked)]


def written(who, chat, text):
    ok(send(who, chat, text))
    return show(who, chat)["messages"][-1]


def entry(who, kind, title, body):
    extra = dict(confirmed=True) if kind == "memory" else {}
    return ok(who.client.post("/api/documents", json=dict(kind=kind, title=title, body=body, **extra)))


def test_one_word_finds_the_direct_chat_the_group_the_note_the_memory_and_the_file(people):
    anna, ben, cleo = people
    direct = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    garden = group(anna, ben, name="Garten")
    written(ben, direct, "Der Preis gilt bis Freitag")
    written(anna, garden, "Die Zaunpreise sind da")
    memo = entry(anna, "note", "Angebote", "Preis je Meter")
    memory = entry(anna, "memory", "Preisgrenze", "höchstens 40 Euro")
    file = drive(anna, "Preisliste.txt", b"x")
    entry(cleo, "note", "Preis fremd", "Preis")
    drive(cleo, "Preis fremd.txt", b"y")

    found = search(anna, q="preis")
    assert [g["app"] for g in found["groups"]] == ["chat", "note", "memory", "file", "mail", "event", "project", "task"]
    chat, notes, memories, files = (g["hits"] for g in found["groups"][:4])
    assert [(row["chat"], row["group"], row["text"]) for row in chat] == [
        (garden, True, "Die Zaunpreise sind da"), (direct, False, "Der Preis gilt bis Freitag")], "the newest first"
    assert chat[0]["name"] == "Garten" and chat[1]["peer"] == ben.id and found["names"][ben.id] == "Ben"
    assert [row["id"] for row in notes] == [memo["id"]]
    assert [row["id"] for row in memories] == [memory["id"]]
    assert [(row["id"], row["title"]) for row in files] == [(file["id"], "Preisliste.txt")]
    assert all(g["next"] is None for g in found["groups"])
    # Every word has to be there, wherever it stands.
    assert said(anna, q="freitag PREIS") == ["Der Preis gilt bis Freitag"]
    assert said(anna, q="preis montag") == []
    assert [g["app"] for g in search(anna, q="preis", app="note,file")["groups"]] == ["note", "file"]
    # A time reaches every app: nothing here is from before today, everything is from before tomorrow.
    with connection() as db:
        times = db.execute("SELECT now()-interval '1 day' AS gone, now()+interval '1 day' AS ahead").fetchone()
    for asked, count in (({"to": times["gone"].isoformat()}, [0, 0, 0, 0]), ({"to": times["ahead"].isoformat()}, [2, 1, 1, 1]),
                         ({"from": times["ahead"].isoformat()}, [0, 0, 0, 0]), ({"from": times["gone"].isoformat()}, [2, 1, 1, 1])):
        assert [len(g["hits"]) for g in search(anna, q="preis", **asked)["groups"]] == count + [0, 0, 0, 0], asked


def test_person_time_and_attachment_find_without_a_word_and_a_file_name_counts(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    old = drive(ben, "alt.txt", b"alt")
    ok(attach(ben, chat, old["id"], text="von damals"))
    fresh = drive(ben, "Lageplan.pdf", b"neu", "application/pdf")
    ok(attach(ben, chat, fresh["id"], text="schau mal"))
    ok(attach(anna, chat, drive(anna, "meins.txt", b"meins")["id"], text="meins"))
    written(ben, chat, "ohne Anhang")
    entry(ben, "note", "Lageplan", "auch eine Notiz")
    with connection() as db:
        db.execute("UPDATE chat_messages SET created=now()-interval '10 days' WHERE chat_id=%s AND body='von damals'", (chat,))
        week = db.execute("SELECT now()-interval '7 days' AS at").fetchone()["at"].isoformat()

    found = search(anna, person=ben.id, attachment="true", **{"from": week})
    assert [g["app"] for g in found["groups"]] == ["chat"], "only a chat knows who and whether with a file"
    assert [row["text"] for row in found["groups"][0]["hits"]] == ["schau mal"]
    carried = found["groups"][0]["hits"][0]["file"]
    assert carried["name"] == "Lageplan.pdf" and set(carried) == {"name", "mime", "size"}, "nothing that opens the file"
    assert said(anna, to=week, app="chat") == ["von damals"]
    assert said(anna, q="lageplan") == ["schau mal"], "found by the name of its file"
    assert said(anna, chat=chat, person=anna.id) == ["meins"]


def test_nobody_finds_what_they_could_not_read(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    written(anna, chat, "Geheimwort vorher")
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    written(anna, chat, "Geheimwort nachher")
    assert said(cleo, q="geheimwort") == ["Geheimwort nachher"]
    assert said(ben, q="geheimwort") == ["Geheimwort nachher", "Geheimwort vorher"]
    asked = "SELECT lumen_chat_find(ARRAY['%%geheimwort%%'],NULL,NULL,NULL,false,%s,NULL,20) AS seq"
    with connection(cleo.id) as db:
        assert len(db.execute(asked, (chat,)).fetchall()) == 1, "the function itself stops at the joining"
    stranger = person("Dora")
    assert said(stranger, q="geheimwort") == said(stranger, q="geheimwort", chat=chat) == said(stranger, chat=chat) == []

    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    assert said(cleo, q="geheimwort") == said(cleo, q="geheimwort", chat=chat) == said(cleo, chat=chat) == []

    # The database function asks for membership itself, and nobody but the application may call it.
    for who, found in ((ben, 2), (cleo, 0), (stranger, 0)):
        with connection(who.id) as db:
            assert len(db.execute(asked, (chat,)).fetchall()) == found, who.name
    with connection() as db:
        assert db.execute("SELECT has_function_privilege('public',%s,'execute') AS may", (FIND,)).fetchone()["may"] is False
        assert db.execute("SELECT has_function_privilege('lumen_app',%s,'execute') AS may", (FIND,)).fetchone()["may"] is True


def test_words_that_were_changed_or_taken_back_are_not_found(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    message = written(anna, chat, "Erste Fassung")["id"]
    ok(edit(anna, chat, message, "Zweite Fassung"))
    assert said(ben, q="erste") == [] and said(ben, q="zweite") == ["Zweite Fassung"]
    ok(withdraw(anna, chat, message))
    assert said(ben, q="zweite") == said(ben, q="fassung") == said(ben, chat=chat) == []


def test_a_reference_stays_locked_and_signs_mean_themselves(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    private = note(anna, "Nur für Anna")
    ok(post(anna, chat, ref("note", private)))
    assert hits(ben, chat=chat)[0]["link"] == dict(locked=True)
    assert hits(anna, chat=chat)[0]["link"]["title"] == "Nur für Anna"
    assert said(ben, q="Nur für Anna") == [], "the title of a thing is not part of the message"

    for text in ("100% sicher", "100 Euro", "a_b", "axb", "c\\d"):
        written(anna, chat, text)
    assert said(ben, q="0%") == ["100% sicher"]
    assert said(ben, q="a_b") == ["a_b"]
    assert said(ben, q="c\\d") == ["c\\d"]


def test_a_group_shows_a_few_hits_and_then_pages_of_one_app(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    for number in range(23):
        ok(send(anna, chat, f"Zahl {number:02}"))
        entry(anna, "note", f"Zahl {number:02}", "x")

    first = search(anna, q="zahl")["groups"]
    assert [(g["app"], len(g["hits"])) for g in first][:2] == [("chat", 5), ("note", 5)]
    for app, key in (("chat", "text"), ("note", "title")):
        shown = next(g for g in first if g["app"] == app)
        seen = [row[key] for row in shown["hits"]]
        while shown["next"] is not None:
            shown = search(anna, q="zahl", app=app, before=shown["next"])["groups"][0]
            assert len(shown["hits"]) <= 20
            seen += [row[key] for row in shown["hits"]]
        assert seen == [f"Zahl {number:02}" for number in reversed(range(23))], app

    for refused in (dict(), dict(q="x"), dict(q="a" * 201), dict(q="zahl", app="unknown"), dict(q="zahl", before=3),
                    dict(q="zahl", app="chat", before=-1), dict(q="zahl", person="Ben"), dict(q="zahl", **{"from": "gestern"}),
                    dict(q="zahl", limit=500)):
        response = anna.client.get("/api/search", params=refused)
        assert response.status_code == 422, (refused, response.text)


def test_a_hit_opens_the_stretch_around_it_and_leads_to_the_newest(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    for number in range(80):
        ok(send(anna, chat, f"Nr {number}"))
    page = show(ben, chat)
    all_messages = page["messages"]
    while page["older"]:
        page = show(ben, chat, before=all_messages[0]["seq"])
        all_messages = page["messages"] + all_messages
    wanted = next(row for row in all_messages if row["text"] == "Nr 30")
    late = next(row for row in all_messages if row["text"] == "Nr 70")
    ok(react(ben, chat, late["id"]))

    stretch = show(ben, chat, around=wanted["id"])
    texts = [row["text"] for row in stretch["messages"]]
    assert texts == [f"Nr {number}" for number in range(6, 56)], "25 up to the hit, 25 after it"
    assert stretch["older"] is True and stretch["more"] is True and stretch["reactions"] == []

    first, last = stretch["messages"][0]["seq"], stretch["messages"][-1]["seq"]
    ok(edit(anna, chat, wanted["id"], "Nr 30 neu"))
    same = show(ben, chat, after=last, to=last, **{"from": first})
    assert same["messages"] == [] and same["more"] is True and same["reactions"] == []
    assert [row["text"] for row in same["changed"]] == ["Nr 30 neu"]
    earlier = show(ben, chat, before=first, to=last)
    assert earlier["messages"][-1]["text"] == "Nr 5" and earlier["reactions"] == []

    rest = show(ben, chat, after=last, **{"from": first})
    assert [row["text"] for row in rest["messages"]] == [f"Nr {number}" for number in range(56, 80)]
    assert rest["more"] is False and [row["message"] for row in rest["reactions"]] == [late["id"]]
    assert "more" not in show(ben, chat) and "older" not in show(ben, chat, after=last)

    # A message one may not read is not a place to open: before joining, of another chat, or none at all.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    other = group(anna, ben, name="Anderswo")
    for who, where, message in ((cleo, chat, wanted["id"]), (anna, other, wanted["id"]), (ben, chat, str(uuid.uuid4()))):
        response = who.client.get(f"{CHATS}/{where}", params=dict(around=message))
        assert response.status_code == 404, response.text

