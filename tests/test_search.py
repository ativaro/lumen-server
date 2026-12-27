"""One search for all apps (`rust/src/search.rs`, migration 294) and the stretch of a chat a hit opens.

Nobody finds what they could not read: membership, the time of joining, words changed or taken back, foreign accounts.
"""
import uuid
from datetime import datetime, timedelta, timezone

from database import connection
from test_chat import CHATS, attach, drive, edit, group, ok, people as people, person, react, send, show, withdraw
from test_chat_links import lend, note, post, ref

FIND = "lumen_chat_find(text[],uuid,timestamptz,timestamptz,boolean,uuid,bigint,integer)"
SPOKEN = "lumen_meeting_find(text[],uuid,timestamptz,timestamptz,uuid,bigint,integer)"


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


def test_one_sign_is_searched_for_one_letter_is_not(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    for text in ("Kommst du?", "Ja 👍", "Bis dann"):
        written(anna, chat, text)
    assert said(ben, q="?") == ["Kommst du?"] and said(ben, q="👍") == ["Ja 👍"]
    for letter in ("B", "ü", "7"):
        assert ben.client.get("/api/search", params=dict(q=letter)).status_code == 422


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



def meeting(chat, who, title=""):
    """A meeting of the chat that is over."""
    with connection() as db:
        return str(db.execute("INSERT INTO chat_meetings(id,chat_id,created_by,title,ended) "
                              "VALUES(gen_random_uuid(),%s,%s,%s,now()) RETURNING id", (chat, who.id, title)).fetchone()["id"])


def line(talk, chat, who, words, speaker=None, age="0 seconds"):
    """A line of its transcript, as the server writes it (migration 350): its number."""
    with connection() as db:
        return db.execute("INSERT INTO meeting_lines(chat_id,meeting_id,user_id,speaker,said,words) "
                          "VALUES(%s,%s,%s,%s,now()-%s::interval,%s) RETURNING seq",
                          (chat, talk, who.id if who else None, speaker or who.name, age, words)).fetchone()["seq"]


def test_what_was_said_in_a_meeting_is_found_with_who_when_and_where(people):
    anna, ben, _ = people
    chat = group(anna, ben, name="Garten")
    talk = meeting(chat, anna, "Angebot")
    written(anna, chat, "Der Preis steht noch aus")
    first = line(talk, chat, ben, "Zum Preis sage ich vierzig Euro")
    written(ben, chat, "Preis folgt")
    line(talk, chat, None, "Der Preis ist zu hoch", speaker="Udo (Gast)")

    found = hits(anna, q="preis")
    assert [row["text"] for row in found] == ["Der Preis ist zu hoch", "Preis folgt", "Zum Preis sage ich vierzig Euro",
                                              "Der Preis steht noch aus"], "said and written in one order, the newest first"
    hit = found[2]
    assert (hit["id"], hit["seq"], hit["chat"], hit["name"], hit["group"], hit["sender"], hit["said"]) == (
        str(first), first, chat, "Garten", True, ben.id, {"from": "Ben", "meeting": "Angebot"})
    assert hit["created"] and found[0]["sender"] is None and found[0]["said"]["from"] == "Udo (Gast)"
    assert "said" not in found[1]
    assert said(anna, q="euro preis") == ["Zum Preis sage ich vierzig Euro"], "every word has to be there"
    written(anna, chat, "Über die Maße")
    line(talk, chat, ben, "Über den Ärger reden wir noch")
    assert said(anna, q="ÜBER") == ["Über den Ärger reden wir noch", "Über die Maße"], "capitals of every letter"
    assert search(anna, q="vierzig")["names"][ben.id] == "Ben"

    # The number of the line is a place of the chat: asked there, the chat names the meeting to open.
    assert show(anna, chat, at=first)["spoken"] == {"meeting": talk, "line": first}
    assert "spoken" not in show(anna, chat, at=found[1]["seq"]) and "spoken" not in show(anna, chat)
    assert "spoken" not in show(anna, group(anna, ben, name="Anderswo"), at=first), "a line of another chat"


def test_what_was_said_before_one_joined_or_after_one_left_is_not_found(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    talk = meeting(chat, anna)
    before = line(talk, chat, anna, "Geheimwort vorher")
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    line(talk, chat, anna, "Geheimwort nachher")
    assert said(cleo, q="geheimwort") == said(cleo, q="geheimwort", chat=chat) == ["Geheimwort nachher"]
    assert said(ben, q="geheimwort") == ["Geheimwort nachher", "Geheimwort vorher"]
    assert "spoken" not in show(cleo, chat, at=before) and show(ben, chat, at=before)["spoken"]["line"] == before
    asked = "SELECT lumen_meeting_find(ARRAY['%%geheimwort%%'],NULL,NULL,NULL,%s,NULL,20) AS seq"
    stranger = person("Dora")
    assert said(stranger, q="geheimwort") == said(stranger, q="geheimwort", chat=chat) == []

    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    assert said(cleo, q="geheimwort") == said(cleo, q="geheimwort", chat=chat) == []

    # The database function asks for membership itself, and nobody but the application may call it.
    for who, count in ((ben, 2), (cleo, 0), (stranger, 0)):
        with connection(who.id) as db:
            assert len(db.execute(asked, (chat,)).fetchall()) == count, who.name
    with connection() as db:
        for role, may in (("public", False), ("lumen_guest", False), ("lumen_app", True)):
            assert db.execute("SELECT has_function_privilege(%s,%s,'execute') AS may", (role, SPOKEN)).fetchone()["may"] is may, role


def test_who_chat_and_time_narrow_what_was_said_too(people):
    anna, ben, _ = people
    chat, other = group(anna, ben), group(anna, ben, name="Anderswo")
    here, there = meeting(chat, anna), meeting(other, anna)
    line(here, chat, ben, "Zaun alt", age="10 days")
    line(here, chat, anna, "Zaun von Anna")
    line(there, other, ben, "Zaun anderswo")
    line(here, chat, ben, "[Hier fehlt etwas]")
    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    assert said(anna, q="zaun", person=ben.id) == ["Zaun anderswo", "Zaun alt"]
    assert said(anna, q="zaun", chat=chat) == ["Zaun von Anna", "Zaun alt"]
    assert said(anna, q="zaun", **{"from": week}) == ["Zaun anderswo", "Zaun von Anna"]
    assert said(anna, q="zaun", to=week) == ["Zaun alt"]
    assert said(anna, q="zaun", attachment="true") == [], "a line carries no file"
    assert said(anna, q="fehlt") == [], "the note of a gap is not something anybody said"
    assert said(anna, chat=chat) == [], "only words find a line: a filter alone lists the messages"


def test_pages_go_on_through_what_was_said_and_written(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    talk = meeting(chat, anna)
    for number in range(23):
        if number % 2:
            line(talk, chat, anna, f"Zahl {number:02}")
        else:
            ok(send(anna, chat, f"Zahl {number:02}"))
    every = [f"Zahl {number:02}" for number in reversed(range(23))]
    assert said(ben, q="zahl") == every[:5]
    shown = search(ben, q="zahl", app="chat")["groups"][0]
    seen = [row["text"] for row in shown["hits"]]
    while shown["next"] is not None:
        shown = search(ben, q="zahl", app="chat", before=shown["next"])["groups"][0]
        assert len(shown["hits"]) <= 20
        seen += [row["text"] for row in shown["hits"]]
    assert seen == every


def test_a_hit_inside_a_thing_older_than_a_full_page_comes_on_the_next(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(post(anna, chat, lend("note", note(anna, "Wacholder im Garten"))))
    for number in range(25):
        ok(send(anna, chat, f"Wacholder {number:02}"))
    first = search(ben, q="wacholder", app="chat")["groups"][0]
    assert [row["text"] for row in first["hits"]] == [f"Wacholder {number:02}" for number in reversed(range(5, 25))]
    second = search(ben, q="wacholder", app="chat", before=first["next"])["groups"][0]
    assert [row["text"] for row in second["hits"]] == [f"Wacholder {number:02}" for number in reversed(range(5))] + [""]
    assert second["hits"][-1]["found"]["title"] == "Wacholder im Garten" and second["next"] is None
