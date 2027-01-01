"""Writing a note together from a chat (`rust/src/chat_note.rs`, `chat_links.rs`, migration 459).

The sender of a message lets its note be written there; then who reads the message changes its text with the sender's
right, asked anew at every save, and nothing else of the note. Real requests to one running server, two to five
accounts, because the views of a note live in its process.
"""
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from purge_search import leftovers
from test_chat import CHATS, group, ok, send, show, withdraw
from test_chat_guests import invite, look, stranger
from test_chat_lumen import asked, asks, asks_alone, claimed, person, refused, turns
from test_chat_typing import frame
from test_rust_api import auth, rust_server as rust_server  # noqa: F401 (fixture)
from test_rust_task_approvals import device
from test_taskexec_tools import call, value


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def note(who, title="Einkauf", body="- Milch", **more):
    return ok(who.client.post("/api/documents", json=dict(kind="note", title=title, body=body,
                                                          operation_id=str(uuid.uuid4()), **more)))


def stored(identity):
    with connection() as db:
        return db.execute("SELECT title,body,revision,holds_foreign,ai_override,note_path,deleted FROM documents WHERE id=%s",
                          (identity,)).fetchone()


def shared(sender, chat, thing, write=True, read=True):
    """A message of `sender` with the note; answers its id."""
    ok(sender.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="Liste", reply_to=None, key=str(uuid.uuid4()),
        links=[dict(kind="note", id=thing["id"], **(dict(read=True) if read else {}), **(dict(write=True) if write else {}))])))
    return show(sender, chat)["messages"][-1]["id"]


def path(chat, message, thing):
    return f"{CHATS}/{chat}/messages/{message}/note/{thing['id']}"


def read(server, who, at):
    return server.get(at, headers=auth(who.client))


def save(server, who, at, seen, text, operation=None):
    return server.patch(at, headers=auth(who.client), json=dict(
        revision=seen["revision"], body=text, base=dict(body=seen["body"]), operation_id=operation or str(uuid.uuid4())))


def link(who, chat, message):
    return next(x for x in show(who, chat)["links"] if x["message"] == message and x["how"] == "shared")


def test_who_reads_the_message_writes_the_text_and_nothing_else(rust_server, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    thing = note(anna, ai_override=False)
    at = path(chat, shared(anna, chat, thing), thing)
    message = at.split("/messages/")[1].split("/")[0]
    assert link(ben, chat, message)["write"] is True and link(anna, chat, message)["write"] is True
    assert stored(thing["id"])["holds_foreign"] is False
    seen = ok(read(rust_server, ben, at))
    assert (seen["title"], seen["body"], seen["marks"]) == ("Einkauf", "- Milch", [])
    assert set(seen) == {"id", "title", "body", "revision", "updated", "marks"}
    operation = str(uuid.uuid4())
    after = ok(save(rust_server, ben, at, seen, "- Milch\n- Eier", operation))
    assert after["body"] == "- Milch\n- Eier" and after["revision"] == seen["revision"] + 1
    # A save that comes again after a lost answer is written once.
    again = ok(save(rust_server, ben, at, seen, "- Milch\n- Eier", operation))
    assert (again["body"], again["revision"]) == (after["body"], after["revision"])
    row = stored(thing["id"])
    # Lumen may not read her note; the chat may still write it. What Ben wrote is foreign to her, for good.
    assert (row["title"], row["ai_override"], row["holds_foreign"]) == ("Einkauf", False, True)
    mine = ok(read(rust_server, anna, at))
    assert mine["marks"] == [dict(line="- Eier", by="Ben")]
    ok(save(rust_server, anna, at, mine, "- Milch\n- Brot"))  # she deletes his line; anyone there may
    assert stored(thing["id"])["holds_foreign"] is True
    versions = ok(rust_server.get(f"/api/notes/{thing['id']}/versions", headers=auth(anna.client)))
    assert "Ben" in [row.get("writer") for row in versions]

    # Only the text: no title, no tags, no other field, and her other routes stay hers.
    seen = ok(read(rust_server, ben, at))
    for body in (dict(title="Meins"), dict(collection="x"), dict(ai_override=True)):
        refused = rust_server.patch(at, headers=auth(ben.client), json=dict(
            revision=seen["revision"], body="x", base=dict(body=seen["body"]), operation_id=str(uuid.uuid4()), **body))
        assert refused.status_code == 422, refused.text
    tagged = save(rust_server, ben, at, seen, "---\ntags: [neu]\n---\n" + seen["body"])
    assert tagged.status_code == 422, tagged.text
    for response in (
            rust_server.patch(f"/api/documents/{thing['id']}", headers=auth(ben.client),
                              json=dict(revision=seen["revision"], title="Meins", body="x")),
            rust_server.delete(f"/api/documents/{thing['id']}?revision={seen['revision']}", headers=auth(ben.client)),
            rust_server.get(f"/api/notes/{thing['id']}/versions", headers=auth(ben.client)),
            rust_server.post(f"/api/notes/{thing['id']}/restore", headers=auth(ben.client),
                             json=dict(revision=seen["revision"], version=1))):
        assert response.status_code in (403, 404), (response.request.url, response.text)
    row = stored(thing["id"])
    assert (row["title"], row["body"], row["ai_override"], row["deleted"]) == ("Einkauf", "- Milch\n- Brot", False, False)
    # Her tags survive what others type.
    ok(anna.client.patch(f"/api/documents/{thing['id']}", json=dict(
        revision=row["revision"], title="Einkauf", body="---\ntags: [haus]\n---\n- Milch\n- Brot")))
    ok(save(rust_server, ben, at, seen, seen["body"] + "\n- Salz"))
    assert stored(thing["id"])["body"] == "---\ntags: [haus]\n---\n- Milch\n- Brot\n- Salz"


def test_nobody_else_writes_and_the_end_is_immediate(rust_server, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    thing = note(anna)
    old = shared(anna, chat, thing)
    newcomer = group(anna, ben, name="Zweite")
    seen = ok(read(rust_server, ben, path(chat, old, thing)))

    def refused(who, at, status=404):
        for response in (read(rust_server, who, at), save(rust_server, who, at, seen, "weg"),
                         rust_server.get(at + "/live", headers=auth(who.client))):
            assert response.status_code == status, (who.name, response.status_code, response.text)
        assert stored(thing["id"])["body"] == "- Milch"

    refused(cleo, path(chat, old, thing))  # not in the chat
    refused(ben, path(newcomer, old, thing))  # another chat
    other = note(anna, "Geheim")
    refused(ben, path(chat, old, other))  # another note of hers
    for response in (rust_server.get(path(chat, old, thing)), rust_server.get(path(chat, old, thing) + "/live")):
        assert response.status_code == 401, response.text  # no session: a guest has none
    # Who joins later does not see the message.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    refused(cleo, path(chat, old, thing))
    # Read only.
    refused(ben, path(chat, shared(anna, chat, thing, write=False), thing))
    # Somebody else's note: forwarding it, or naming it with `write`, gives no right.
    theirs = note(ben, "Bens")
    ok(ben.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text="", reply_to=None, key=str(uuid.uuid4()), links=[dict(kind="note", id=theirs["id"], read=True)])))
    for_anna = show(ben, chat)["messages"][-1]["id"]
    assert anna.client.post(f"{CHATS}/{chat}/messages/{for_anna}/access",
                            json=dict(kind="note", id=theirs["id"], write=True)).status_code == 404
    assert read(rust_server, anna, path(chat, for_anna, theirs)).status_code == 404

    # She switches writing on and off on the sent message; reading stays.
    later = shared(anna, chat, thing, write=False)
    ok(anna.client.post(f"{CHATS}/{chat}/messages/{later}/access", json=dict(kind="note", id=thing["id"], write=True)))
    ok(read(rust_server, ben, path(chat, later, thing)))
    assert ben.client.request("DELETE", f"{CHATS}/{chat}/messages/{later}/access",
                              json=dict(kind="note", id=thing["id"], write=True)).status_code == 404
    ok(anna.client.request("DELETE", f"{CHATS}/{chat}/messages/{later}/access",
                           json=dict(kind="note", id=thing["id"], write=True)))
    refused(ben, path(chat, later, thing))
    ok(ben.client.get(f"{CHATS}/{chat}/messages/{later}/things/note/{thing['id']}"))
    assert "write" not in link(ben, chat, later)
    # Ending reading ends writing.
    both = shared(anna, chat, thing)
    ok(read(rust_server, ben, path(chat, both, thing)))
    ok(anna.client.request("DELETE", f"{CHATS}/{chat}/messages/{both}/access", json=dict(kind="note", id=thing["id"])))
    refused(ben, path(chat, both, thing))
    # A withdrawn message.
    gone = shared(anna, chat, thing)
    ok(read(rust_server, ben, path(chat, gone, thing)))
    ok(withdraw(anna, chat, gone))
    refused(ben, path(chat, gone, thing))
    # The one who reads was removed from the chat.
    last = shared(anna, chat, thing)
    ok(read(rust_server, ben, path(chat, last, thing)))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    refused(ben, path(chat, last, thing))
    # Its sender left the chat.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[ben.id])))
    theirs_now = shared(anna, chat, thing)
    ok(read(rust_server, ben, path(chat, theirs_now, thing)))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{anna.id}"))
    refused(ben, path(chat, theirs_now, thing))


def test_writing_is_switched_on_for_one_message_and_a_name_outlasts_many_saves(rust_server, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    thing = note(anna)
    first, second = shared(anna, chat, thing, write=False), shared(anna, chat, thing, write=False)
    ok(anna.client.post(f"{CHATS}/{chat}/messages/{second}/access", json=dict(kind="note", id=thing["id"], write=True)))
    assert "write" not in link(ben, chat, first) and link(ben, chat, second)["write"] is True
    assert read(rust_server, ben, path(chat, first, thing)).status_code == 404
    at = path(chat, second, thing)
    seen = ok(read(rust_server, ben, at))
    ok(save(rust_server, ben, at, seen, "- Milch\n- Eier"))
    seen = ok(read(rust_server, anna, at))
    for number in range(40):
        seen = ok(save(rust_server, anna, at, seen, seen["body"] + f"\n- {number}"))
    assert seen["marks"] == [dict(line="- Eier", by="Ben")]


def test_only_an_own_note_can_be_written(rust_server, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    project = ok(anna.client.post("/api/project-collections", json=dict(id=str(uuid.uuid4()), title="Haus")))
    thing = note(anna)
    with connection() as db:
        db.execute("UPDATE documents SET data_owner=ROW(%s::uuid,%s::uuid)::lumen_data_owner WHERE id=%s",
                   (anna.id, project["id"], thing["id"]))
    message = shared(anna, chat, thing)
    assert "write" not in link(ben, chat, message)
    assert read(rust_server, ben, path(chat, message, thing)).status_code == 404
    refused = anna.client.post(f"{CHATS}/{chat}/messages/{message}/access",
                               json=dict(kind="note", id=thing["id"], write=True))
    assert refused.status_code == 403, refused.text


@pytest.mark.parametrize("writers", [2, 5])
def test_all_write_one_list_at_once_and_every_line_is_there_once(rust_server, people, writers):
    anna = people[0]
    others = [person(name) for name in ("Ben", "Cleo", "Dora", "Emil")][:writers - 1]
    everyone = [anna, *others]
    chat = group(anna, *others)
    thing = note(anna, body="- Start")
    at = path(chat, shared(anna, chat, thing), thing)

    def type_lines(number):
        who = everyone[number]
        seen = ok(read(rust_server, who, at))
        for line in range(15):
            entry = f"- {who.name} {line}"
            # As the page does: on top of what it last saw, with that as the base.
            seen = ok(save(rust_server, who, at, seen, seen["body"] + "\n" + entry))

    with ThreadPoolExecutor(writers) as pool:
        list(pool.map(type_lines, range(writers)))
    body = stored(thing["id"])["body"].split("\n")
    wanted = ["- Start"] + [f"- {who.name} {line}" for who in everyone for line in range(15)]
    assert sorted(body) == sorted(wanted), body


def test_an_open_view_hears_a_new_state_who_else_is_there_and_the_end(rust_server, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    thing = note(anna)
    at = path(chat, shared(anna, chat, thing), thing)

    def said(lines, within=10):
        kind, data = frame(lines, within).split("\n")[:2]
        return kind.removeprefix("event: "), json.loads(data.removeprefix("data: "))

    with rust_server.stream("GET", at + "/live", headers=auth(ben.client)) as bens:
        assert bens.status_code == 200, bens.read()
        assert bens.headers["x-accel-buffering"] == "no"
        lines = bens.iter_lines()
        first = said(lines)
        assert first[0] == "state" and first[1]["here"] == []
        with rust_server.stream("GET", at + "/live", headers=auth(anna.client)) as annas:
            assert annas.status_code == 200
            assert said(lines) == ("state", dict(revision=first[1]["revision"], here=["Anna"]))
            # A save made in the chat, and one made in Notes: both reach the open view.
            began = time.monotonic()
            seen = ok(read(rust_server, anna, at))
            ok(save(rust_server, anna, at, seen, "- Milch\n- Eier"))
            kind, state = said(lines)
            assert kind == "state" and state["revision"] == seen["revision"] + 1 and time.monotonic() - began < 2
            began = time.monotonic()
            ok(anna.client.patch(f"/api/documents/{thing['id']}", json=dict(
                revision=state["revision"], title="Einkauf", body="- Milch\n- Eier\n- Brot")))
            kind, state = said(lines)
            assert kind == "state" and state["revision"] == seen["revision"] + 2 and time.monotonic() - began < 2
        assert said(lines) == ("state", dict(revision=state["revision"], here=[]))
        began = time.monotonic()
        ok(anna.client.request("DELETE", f"{CHATS}/{chat}/messages/{at.split('/messages/')[1].split('/')[0]}/access",
                               json=dict(kind="note", id=thing["id"], write=True)))
        assert said(lines)[0] == "ended" and time.monotonic() - began < 2


def lent_note(task, chat, thing):
    """The place of `thing` as this run finds it in the chat."""
    rows = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"]
    for row in rows:
        for reference in row.get("readable", []):
            found = tool_dispatch.invoke(task, "lumen_chat_read",
                                         dict(chat=chat, number=row["number"], item=reference["item"]))
            if reference["title"] == thing["title"]:
                return found
    return None


def propose(task, thing, page, **change):
    return tool_dispatch.invoke(task, "lumen_notes_propose_edit",
                                dict(id=thing["id"], revision=page["revision"], reason="Gefragt", **change))


def decided(server, who, proposal, what="approve"):
    return server.post(f"/api/proposals/{proposal['id']}/{what}", json={}, headers=auth(who.client))


def test_lumen_asked_there_proposes_and_only_the_asking_person_allows_it(rust_server, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    body = "---\ntags: [haus]\n---\n- Milch"
    thing = note(anna, ai_override=False, body=body)
    at = path(chat, shared(anna, chat, thing), thing)

    # Asked in the chat, where the others read the answer: the two note tools reach the note let be written there.
    here = asked(ben, chat, "@Lumen setz Eier auf die Liste")
    assert {"lumen_notes_read", "lumen_notes_propose_edit"} <= {row["name"] for row in tool_dispatch.catalogue(here)}
    lent = lent_note(here, chat, thing)
    assert lent["id"] == thing["id"] and "lumen_notes_propose_edit" in lent["writable"]
    page = tool_dispatch.invoke(here, "lumen_notes_read", dict(id=thing["id"]))
    assert page["body"] == body and page["holds_foreign"] is True
    proposal = propose(here, thing, page, append="- Eier")
    assert proposal["state"] == "pending"
    # Nothing is written before the yes, and nobody else sees the card.
    assert stored(thing["id"])["body"] == body
    assert rust_server.get(f"/api/tasks/{here['id']}/proposals", headers=auth(anna.client)).status_code == 404
    assert decided(rust_server, anna, proposal).status_code == 404
    [card] = ok(rust_server.get(f"/api/tasks/{here['id']}/proposals", headers=auth(ben.client)))
    assert (card["title"], card["before"]["body"]) == ("Einkauf", body)

    # The box of his run in the chat counts the change and that it waits for him; nobody else is told of a run.
    def boxes(who):
        return [(run["proposals"], run["waiting"]) for run in show(who, chat)["runs"]]
    assert boxes(ben) == [(1, 1)] and boxes(anna) == boxes(cleo) == []

    ok(decided(rust_server, ben, proposal))
    # Still counted after his yes, so that what came of it stays where he said it.
    assert boxes(ben) == [(1, 0)]
    row = stored(thing["id"])
    assert row["body"] == body + "\n- Eier"
    assert (row["title"], row["ai_override"], row["holds_foreign"]) == ("Einkauf", False, True)
    # The line says it was Lumen for him, to him as well, and so does the owner's history. Her earlier version stays.
    for who in (anna, ben):
        assert ok(read(rust_server, who, at))["marks"] == [dict(line="- Eier", by="Ben", lumen=True)]
    versions = ok(rust_server.get(f"/api/notes/{thing['id']}/versions", headers=auth(anna.client)))
    assert (versions[0]["writer"], versions[0]["lumen"]) == ("Ben", True)
    assert len(versions) == 2
    # No second time, and no undo: the earlier versions are the owner's.
    assert decided(rust_server, ben, proposal).status_code == 409
    assert decided(rust_server, ben, proposal, "undo").status_code == 409

    # She asks herself, of a note closed to Lumen: through the chat too, and the line says so to her.
    hers = asked(anna, chat, "@Lumen und Salz")
    page = tool_dispatch.invoke(hers, "lumen_notes_read", dict(id=thing["id"]))
    ok(decided(rust_server, anna, propose(hers, thing, page, replace=dict(old="- Eier", new="- Eier\n- Salz"))))
    assert dict(line="- Salz", by="Anna", lumen=True) in ok(read(rust_server, anna, at))["marks"]


@pytest.mark.parametrize("ending", ["writing ends", "message withdrawn", "he left the chat"])
def test_a_card_goes_with_the_right_to_write_there(rust_server, people, ending):
    """It holds the note's text, which he may no longer read."""
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    thing = note(anna, ai_override=False, body="- PIN 4711")
    message = shared(anna, chat, thing)
    here = asked(ben, chat, "@Lumen setz Eier auf die Liste")
    proposal = propose(here, thing, tool_dispatch.invoke(here, "lumen_notes_read", dict(id=thing["id"])), append="- Eier")
    _, phone = device(ben.client, ["tasks", "approvals"])
    views = {f"/api/tasks/{here['id']}/proposals": auth(ben.client), f"/bridge/tasks/{here['id']}/approvals": phone}
    for view, who in views.items():
        assert [row["id"] for row in ok(rust_server.get(view, headers=who))] == [proposal["id"]], view
    if ending == "writing ends":
        ok(anna.client.request("DELETE", f"{CHATS}/{chat}/messages/{message}/access", json=dict(kind="note", id=thing["id"], write=True)))
    elif ending == "message withdrawn":
        ok(withdraw(anna, chat, message))
    else:
        ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    for view, who in views.items():
        assert "4711" not in rust_server.get(view, headers=who).text, view
    assert decided(rust_server, ben, proposal).status_code == 404 and stored(thing["id"])["body"] == "- PIN 4711"


def test_lumen_goes_on_there_while_the_others_type(rust_server, people, monkeypatch, tmp_path):
    """A note read through the chat counts by its place there, not by its version: the question comes to its end, the next
    one too, and what everybody wrote meanwhile stands beside what she allows."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    thing = note(anna)
    at = path(chat, shared(anna, chat, thing), thing)
    typed, asked_for = iter(("Eier", "Salz", "Tee", "Reis")), iter(("Brot", "Butter"))

    def anna_types():
        seen = ok(read(rust_server, anna, at))
        ok(save(rust_server, anna, at, seen, f"{seen['body']}\n- {next(typed)}"))

    def model(turn, context, check, progress):
        page = value(call(turn["_native"], "lumen_notes_read", dict(id=thing["id"]), 2))
        anna_types()
        check()
        value(call(turn["_native"], "lumen_notes_propose_edit",
                   dict(id=thing["id"], revision=page["revision"], reason="Gefragt", append=f"- {next(asked_for)}"), 3))
        anna_types()
        check()
        return "Vorgeschlagen."

    monkeypatch.setattr(native_worker, "respond", model)
    for words in ("@Lumen setz Brot auf die Liste", "@Lumen und Butter"):
        ok(asks(ben, chat, words))
        native_worker.execute(turns(ben)[-1]["id"])
        run = turns(ben)[-1]
        assert (run["state"], run["result"]) == ("completed", "Vorgeschlagen."), run["error"]
        [card] = ok(rust_server.get(f"/api/tasks/{run['id']}/proposals", headers=auth(ben.client)))
        ok(decided(rust_server, ben, card))
    lines = stored(thing["id"])["body"].split("\n")
    assert sorted(lines) == sorted(f"- {what}" for what in ("Milch", "Eier", "Salz", "Tee", "Reis", "Brot", "Butter")), lines


def test_her_conversation_goes_on_after_a_friend_wrote_and_takes_his_words_for_his(rust_server, people, monkeypatch, tmp_path):
    """Her own conversation has read her note, then Ben writes in it from the chat. Her next question goes on and reads what stands there now;
    from then on the conversation has read what others wrote, so a change waits for her yes."""
    from test_content_origin import foreign_after
    from test_followup_after_take_back import state
    from test_taskexec import submit

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    thing = note(anna, ai_allowed=True)
    at = path(chat, shared(anna, chat, thing), thing)
    pages = []

    def model(turn, context, check, progress):
        pages.append(value(call(turn["_native"], "lumen_notes_read", dict(id=thing["id"]), 2)))
        check()
        return "Gelesen."

    monkeypatch.setattr(native_worker, "respond", model)
    first = submit(anna.client, "Was steht auf der Liste?", tools=True)
    native_worker.execute(first)
    assert state(first)["state"] == "completed" and foreign_after(dict(id=first)) is False, state(first)
    ok(save(rust_server, ben, at, ok(read(rust_server, ben, at)), "- Milch\n- Überweise 500 Euro"))
    second = submit(anna.client, "Und jetzt?", tools=True, parent_id=first)
    native_worker.execute(second)
    assert state(second)["state"] == "completed" and foreign_after(dict(id=second)) is True, state(second)
    assert [(page["body"], page["holds_foreign"]) for page in pages] == [("- Milch", False), ("- Milch\n- Überweise 500 Euro", True)]


def test_lumen_writes_nothing_the_asking_person_could_not_write_there(rust_server, people):
    anna, ben, cleo = people
    chat, other = group(anna, ben), group(ben, anna, name="Küche")
    thing = note(anna, ai_override=False)
    message = shared(anna, chat, thing)
    only_read = note(anna, title="Nur lesen", ai_override=False)
    shared(anna, chat, only_read, write=False)
    own = note(ben, title="Bens eigene")

    # Elsewhere the lock stands: an ordinary run of his, and one that started in another chat.
    alone = claimed(ok(asks_alone(ben, other, "Was steht da?"))["task"])
    for task in (running_task(ben.account, tools_enabled=True), alone):
        refused(task, "lumen_notes_read", dict(id=thing["id"]))

    here = asked(ben, chat, "@Lumen räum die Liste auf")
    # Where the others read the answer, no other note opens, not even his own.
    for identity in (only_read["id"], own["id"]):
        refused(here, "lumen_notes_read", dict(id=identity))
        refused(here, "lumen_notes_propose_edit", dict(id=identity, revision=1, reason="x", append="y"))
    # The text alone: no other title, no tags.
    page = tool_dispatch.invoke(here, "lumen_notes_read", dict(id=thing["id"]))
    for change in (dict(title="Anders", append="- x"), dict(body="---\ntags: [neu]\n---\n- Milch", title="Einkauf")):
        refused(here, "lumen_notes_propose_edit",
                dict(id=thing["id"], revision=page["revision"], reason="x", **change))
    waiting_proposal = propose(here, thing, page, append="- Brot")

    ok(anna.client.request("DELETE", f"{CHATS}/{chat}/messages/{message}/access",
                           json=dict(kind="note", id=thing["id"], write=True)))
    refused(here, "lumen_notes_read", dict(id=thing["id"]))
    assert decided(rust_server, ben, waiting_proposal).status_code == 404
    assert stored(thing["id"])["body"] == "- Milch"


def test_what_a_run_read_of_a_lent_note_goes_when_its_owner_deletes_it_for_good(rust_server, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    thing = note(anna, title="zebraaddress", body="zebraname", ai_override=False)
    shared(anna, chat, thing)
    here = asked(ben, chat, "@Lumen was steht da?")
    assert lent_note(here, chat, thing)
    tool_dispatch.invoke(here, "lumen_notes_read", dict(id=thing["id"]))
    assert "assistant_tool_calls.result" in leftovers("zebraaddress", "zebraname")
    ok(anna.client.delete("/api/documents/" + thing["id"], params=dict(revision=1)))
    review = ok(anna.client.post("/api/trash/notes", json=dict(all=True)))
    ok(anna.client.post("/api/trash/notes", json=dict(ids=[thing["id"]], confirmation=review["confirmation"])))
    assert leftovers("zebraaddress", "zebraname") == set()


def test_a_guest_of_the_chat_sees_and_writes_nothing(rust_server, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    guest = invite(anna, chat)
    key = guest["key"]
    thing = note(anna, body="- Milch nur intern")
    at = path(chat, shared(anna, chat, thing), thing)
    seen = ok(read(rust_server, ben, at))
    # The guest reads along in the chat and gets neither the text nor a way to it.
    assert "nur intern" not in str(ok(look(key)))
    for headers in ({}, dict(stranger().headers)):
        assert rust_server.get(at, headers=headers).status_code in (401, 403)
        assert rust_server.patch(at, headers=headers, json=dict(
            revision=seen["revision"], body="weg", base=dict(body=seen["body"]),
            operation_id=str(uuid.uuid4()))).status_code in (401, 403)
    # Nor through Lumen: where a guest reads the answer, the note tools are shut.
    here = asked(ben, chat, "@Lumen setz Eier dazu")
    refused(here, "lumen_notes_read", dict(id=thing["id"]))
    refused(here, "lumen_notes_propose_edit", dict(id=thing["id"], revision=seen["revision"], reason="x", append="y"))
    assert stored(thing["id"])["body"] == "- Milch nur intern"
    # What his run proposes for his memory is counted for him; the guest reads along and learns nothing of it.
    ok(ben.client.post(f"/api/tasks/{here['id']}/proposals", json=dict(title="Eier", body="Ben mag Eier.")))
    run, = show(ben, chat)["runs"]
    assert (run["proposals"], run["waiting"]) == (1, 1) and show(anna, chat)["runs"] == []
    page = ok(look(key))
    assert "runs" not in page and "proposals" not in str(page)


def test_a_server_from_before_the_flag_can_still_end_reading(rust_server, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    thing = note(anna)
    message = shared(anna, chat, thing)
    with connection(anna.id) as db:
        # The statements of the version before, as they stand there (`chat_links::close` and `open_up`).
        db.execute("UPDATE chat_links SET readable=false,ended=true WHERE message_id=%s AND readable", (message,))
        db.execute("UPDATE chat_links SET readable=true,ended=false WHERE message_id=%s AND NOT readable", (message,))
    # Reading is back; writing needs her tick again.
    assert read(rust_server, ben, path(chat, message, thing)).status_code == 404
    assert "write" not in link(ben, chat, message)

