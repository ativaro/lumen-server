"""The chat search (`GET /api/search`, and `lumen_chat_read` with `query`) also finds what stands in the files and things
a message lets be read, and nothing else (`rust/src/chat_links.rs`, `found`): what could not be opened there gives
neither a hit nor a number nor a name."""
import uuid
from types import SimpleNamespace

import native_worker
import tool_dispatch
from test_chat import CHATS, drive, edit, group, ok, people as people, person, send, show, withdraw
from test_chat_links import bookmark, event, household, lend, post, project, project_task
from test_chat_lumen import access, asked, asks_alone, attached, claimed, receipt_of
from test_search import hits, search
from database import connection


def indexed(who, name, words):
    file = drive(who, name, words.encode())
    native_worker.document_prepare(file["id"])
    return file


def replaced(who, file, words):
    new = ok(who.client.post("/api/files", data=dict(replaces=file["id"]),
                             files={"file": (file["name"], words.encode(), "text/plain")}))
    native_worker.document_prepare(new["id"])
    return new


def found(who, q, **asked):
    """The hits that came from inside a thing, as (title, passage)."""
    return [(row["found"]["title"], row["found"].get("text", "")) for row in hits(who, q=q, **asked) if "found" in row]


def nothing(who, q, chat):
    """Neither a hit nor a next page, over all chats and in this one."""
    for asked in (dict(q=q, app="chat"), dict(q=q, app="chat", chat=chat)):
        assert search(who, **asked)["groups"] == [dict(app="chat", hits=[], next=None)], (who.name, asked)


def test_what_stands_in_a_shared_file_or_reference_is_found_in_one_chat_and_in_all(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    group(anna, cleo, name="Küche")
    plan = indexed(anna, "Plan.txt", "Die Quittengelee Lieferung kommt im Mai")
    message = attached(anna, chat, plan)
    for asked in (dict(), dict(chat=chat)):
        hit, = hits(ben, q="quittengelee", **asked)
        assert (hit["id"], hit["chat"], hit["seq"]) == (message["id"], chat, message["seq"])
        assert {k: hit["found"][k] for k in ("item", "kind", "title")} == dict(item=11, kind="file", title="Plan.txt")
        assert "Quittengelee" in hit["found"]["text"]
    assert found(anna, "quittengelee MAI") and not found(ben, "quittengelee September")
    assert hits(cleo, q="quittengelee") == []

    # A reference follows the file; what was attached stays the version that was sent.
    recipe = indexed(anna, "Rezept.txt", "Ein Glas Hagebuttenmus")
    ok(post(anna, chat, lend("file", recipe)))
    memo = ok(anna.client.post("/api/documents", json=dict(
        kind="note", title="Küchenzettel", body="Holunderblüten sammeln", operation_id=str(uuid.uuid4()))))
    ok(post(anna, chat, lend("note", memo)))
    assert [title for title, _ in found(ben, "hagebuttenmus")] == ["Rezept.txt"]
    (title, passage), = found(ben, "holunderblüten")
    assert title == "Küchenzettel" and "Holunderblüten" in passage
    replaced(anna, recipe, "Jetzt mit Sanddornsaft")
    assert [title for title, _ in found(ben, "sanddornsaft")] == ["Rezept.txt"] and found(ben, "hagebuttenmus") == []
    # The index holds current versions only, so the words of a sent version that was replaced since are not found.
    replaced(anna, plan, "Ganz andere Worte")
    assert found(ben, "quittengelee") == [] and found(ben, "worte") == []
    assert [title for title, _ in found(ben, "plan.txt")] == ["Plan.txt"]  # its name still finds it

    # The text of a message and the thing it carries are one hit.
    both = attached(anna, chat, indexed(anna, "Zettel.txt", "Quittengelee im Glas"))
    ok(edit(anna, chat, both["id"], "Quittengelee!"))
    assert [(row["id"], row["text"], "found" in row) for row in hits(ben, q="quittengelee")] == [
        (both["id"], "Quittengelee!", True)]


def test_the_other_things_a_message_refers_to_are_found_too(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    things = [("project_task", project_task(anna, project(anna, "Haus"), "Schlehenlikör ansetzen")),
              ("event", event(anna, "Schlehenlikör probieren")),
              ("bookmark", bookmark(anna, "Schlehenlikör Rezept")),
              ("household", household(anna, "Schlehenlikör Vertrag"))]
    for kind, thing in things:
        ok(post(anna, chat, lend(kind, thing)))
    for asked in (dict(), dict(chat=chat), dict(attachment=True)):
        rows = hits(ben, q="schlehenlikör", **asked)
        assert [(row["found"]["kind"], row["found"]["title"].split()[0]) for row in rows] == [
            (kind, "Schlehenlikör") for kind, _ in reversed(things)], asked


def test_a_content_hit_ends_with_the_right_to_read_and_nothing_gives_it_away(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    silent = indexed(anna, "Still.txt", "Nebelhorn im Keller")
    message = attached(anna, chat, silent, read=False)  # as an old message: not let be read
    nothing(ben, "nebelhorn", chat)
    ok(access(anna, chat, message["id"]))
    assert [title for title, _ in found(ben, "nebelhorn")] == ["Still.txt"]
    ok(access(anna, chat, message["id"], "DELETE"))
    nothing(ben, "nebelhorn", chat)
    ok(access(anna, chat, message["id"]))
    ok(anna.client.patch(f"/api/files/{silent['id']}",
                         json=dict(name="Still.txt", revision=silent["revision"], trashed=True)))
    nothing(ben, "nebelhorn", chat)  # a deleted file

    taken = attached(anna, chat, indexed(anna, "Weg.txt", "Kuckucksuhr an der Wand"))
    assert found(ben, "kuckucksuhr")
    ok(withdraw(anna, chat, taken["id"]))
    nothing(ben, "kuckucksuhr", chat)

    attached(anna, chat, indexed(anna, "Vorher.txt", "Leuchtturm vor der Zeit"))
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    nothing(cleo, "leuchtturm", chat)  # who joined later
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    nothing(cleo, "leuchtturm", chat)
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    nothing(ben, "leuchtturm", chat)  # who left

    # The sender is gone: what they let be read ends for the others.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[ben.id, cleo.id])))
    attached(ben, chat, indexed(ben, "Ben.txt", "Gartenzwerg hinter dem Haus"))
    assert found(anna, "gartenzwerg") and found(cleo, "gartenzwerg")
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    nothing(anna, "gartenzwerg", chat)
    nothing(cleo, "gartenzwerg", chat)

    # Vault entries are no thing a message can let be read.
    assert post(anna, chat, dict(kind="vault_entry", id=str(uuid.uuid4()), read=True)).status_code == 422


def test_pages_of_one_app_hold_text_hits_and_content_hits_in_one_order(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    wanted = []
    for number in range(12):
        ok(send(anna, chat, f"Zahl Zwetschge {number:02}"))
        wanted.append(show(anna, chat)["messages"][-1]["seq"])
        wanted.append(attached(anna, chat, indexed(anna, f"Liste {number:02}.txt", f"Zwetschge Nummer {number}"))["seq"])
    seen, asked = [], dict(q="zwetschge", app="chat")
    while True:
        group_ = search(ben, **asked)["groups"][0]
        assert len(group_["hits"]) <= 20
        seen += [row["seq"] for row in group_["hits"]]
        if group_["next"] is None:
            break
        asked["before"] = group_["next"]
    assert seen == sorted(wanted, reverse=True)


def test_lumen_searches_the_same_way_and_only_what_it_may_read(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    sent = attached(anna, chat, indexed(anna, "Plan.txt", "Quittengelee im Mai"))
    attached(anna, chat, indexed(anna, "Still.txt", "Quittengelee geheim"), read=False)
    locked = ok(anna.client.post("/api/documents", json=dict(
        kind="note", title="Gesperrt", body="Quittengelee Rezept", ai_allowed=False, operation_id=str(uuid.uuid4()))))
    ok(post(anna, chat, lend("note", locked)))

    def inside(run, **asked):
        rows = tool_dispatch.invoke(run, "lumen_chat_read", dict(query="quittengelee", **asked))["hits"]
        return [(row["kind"], row["title"], row["item"], row["number"]) for row in rows if "item" in row]

    # Asked in this chat: the locked note is open here, as for reading it.
    here = claimed(ok(asks_alone(ben, chat, "Wann kommt das Gelee?"))["task"])
    note_number = show(anna, chat)["messages"][-1]["seq"]
    assert inside(here) == [("note", "Gesperrt", 1, note_number), ("file", "Plan.txt", 11, sent["seq"])]
    assert inside(here, chat=chat) == inside(here)
    receipt = receipt_of(here, "lumen_chat_read")
    with connection() as db:
        kept = db.execute("SELECT source_revisions FROM assistant_tool_calls WHERE id=%s", (receipt,)).fetchone()
    assert {f"lent:{chat}:{sent['seq']}:11", f"lent:{chat}:{note_number}:1"} <= set(kept["source_revisions"])

    # A run from elsewhere: the lock stands.
    other = group(ben, anna, name="Küche")
    away = claimed(ok(asks_alone(ben, other, "Wann kommt das Gelee?"))["task"])
    assert [row[1] for row in inside(away, chat=chat)] == ["Plan.txt"]

    # Somebody without an account reads the answer along: no content. What she asks for herself stays hers.
    from test_chat_guests import invite  # these modules import this one
    invite(anna, chat)
    assert inside(asked(ben, chat, "@Lumen und jetzt?")) == []
    assert inside(claimed(ok(asks_alone(ben, chat, "Und für mich?"))["task"]))


def test_a_phone_and_a_chat_window_with_the_right_find_the_content_too():
    from test_chat_devices import app_client, desktop_of, phone_of
    phone, anna, _ = phone_of("Anna")
    _, user, device, native, carl = desktop_of("Carl", ["chat"])
    ben = person("Ben")
    chat = group(anna, ben, carl)
    attached(ben, chat, indexed(ben, "Plan.txt", "Quittengelee im Keller"))
    window = SimpleNamespace(client=app_client(native, user, device, "chat"))
    for who in (phone, window):
        assert [title for title, _ in found(who, "quittengelee")] == ["Plan.txt"]


def test_the_functions_that_look_past_row_security_give_only_the_callers_places_and_files(people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    sent = attached(anna, chat, indexed(anna, "Plan.txt", "x"))["seq"]
    ok(send(anna, chat, "ohne Anhang"))
    asked_for = "SELECT lumen_chat_carrying(NULL,NULL,NULL,%s,0,NULL,ARRAY['%%plan%%'],'plan') AS seq"
    for who, places in ((ben, [sent]), (cleo, [])):
        with connection(who.id) as db:
            assert [row["seq"] for row in db.execute(asked_for, (chat,))] == places, who.name
    mine = indexed(anna, "Mein.txt", "Schlehdorn")
    for who, held in ((anna, [mine]), (ben, [])):
        with connection(who.id) as db:
            rows = db.execute("SELECT lumen_documents_holding(%s::uuid[],'schlehdorn')::text AS id", ([mine["id"]],)).fetchall()
            assert [row["id"] for row in rows] == [file["id"] for file in held], who.name
    names = ("lumen_chat_carrying(uuid,timestamptz,timestamptz,uuid,bigint,bigint,text[],text)",
             "lumen_documents_holding(uuid[],text)")
    with connection() as db:
        for name in names:
            for role, may in (("public", False), ("lumen_app", True)):
                asked_for = db.execute("SELECT has_function_privilege(%s,%s,'execute') AS may", (role, name)).fetchone()
                assert asked_for["may"] is may, (role, name)


def test_more_hits_than_a_page_are_found_past_the_newest_messages(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    attached(anna, chat, indexed(anna, "Alt.txt", "Berberitze im Schuppen"))
    newer = indexed(anna, "Neu.txt", "Berberitze im Korb")
    with connection() as db:
        db.execute("SET session_replication_role=replica")
        db.execute("INSERT INTO chat_messages(chat_id,sender_id,body,file) SELECT %s,%s,'',jsonb_build_object('id',%s::text,"
                   "'name','Neu.txt','size',1,'mime','text/plain','read',true) FROM generate_series(1,230)", (chat, anna.id, newer["id"]))
        db.execute("SET session_replication_role=DEFAULT")
    # A deleted file holds the words too; it gives no hit, and the search goes on behind its 230 messages.
    ok(anna.client.patch(f"/api/files/{newer['id']}", json=dict(name="Neu.txt", revision=newer["revision"], trashed=True)))
    assert [title for title, _ in found(ben, "berberitze")] == ["Alt.txt"]
    assert [title for title, _ in found(ben, "berberitze", chat=chat)] == ["Alt.txt"]
