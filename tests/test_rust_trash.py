"""One tool puts away what has a bin and takes it out again (`lumen_trash`), `lumen_trash_list` says what lies there.
Each thing goes the way of its app; nothing is deleted for good."""
import json
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb
import pytest

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import ok
from test_chat_lumen import people  # noqa: F401
from code_plans import node, plan
from test_account_sync import share
from test_audio_note import record
from test_chat_links import mailbox
from test_code_runtime_v3 import entry
from test_code_triggers_v3 import clock_source, enable, test_saved
from test_desktop_audio import audio  # noqa: F401
from test_project_sync import paired
from test_drive_sharing import create as stored_file, grant
from test_held_changes import decide, ended, others_words_read, steps
from test_inbox_tasks import create as inbox_task, draft, inbox_target  # noqa: F401
from test_memory_guides import switched_on
from test_removed_tool_receipts import answered
from test_rust_audio import native_data  # noqa: F401
from test_tool_rights import autonomous, levels


def note(who, title):
    return ok(who.client.post("/api/documents", json=dict(title=title, body="Milch und Brot", ai_allowed=True)))


def folder(who, name):
    return ok(who.client.post("/api/file-folders", json=dict(name=name)))


def lies(table, column, identity):
    with connection() as db:
        return db.execute(f"SELECT {column} v FROM {table} WHERE id=%s", (str(identity),)).fetchone()["v"]


def item(kind, row, revision=None):
    return dict(kind=kind, id=str(row["id"]), revision=revision or row["revision"])


def later(who, task):
    """The next turn of the same conversation."""
    return running_task(who.account, tools_enabled=True, parent_id=task["id"], conversation_id=task["conversation_id"])


def refused(task, name, arguments):
    with pytest.raises(HTTPException) as error:
        tool_dispatch.invoke(task, name, arguments)
    return error.value.status_code, error.value.detail


def test_the_run_goes_on_after_it_put_away_what_it_read_and_the_next_turn_takes_it_back(inbox_target, people):
    anna = people[0]
    paper, held = note(anna, "Einkauf"), folder(anna, "Altes")
    file = stored_file(anna.account, "Angebot.txt")
    todo = inbox_task(anna.client, draft())
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_notes_search", dict(query="Einkauf"))
    tool_dispatch.invoke(task, "lumen_notes_read", dict(id=paper["id"]))
    # (A search of her Drive would make the run one that asks first; the versions of a file record it as a source too.)
    tool_dispatch.invoke(task, "lumen_files_versions", dict(id=str(file["id"])))
    tool_dispatch.invoke(task, "lumen_drive_folders", dict())

    things = [item("note", paper), item("file", file), item("folder", held), item("inbox_task", todo)]
    got = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=things))
    assert got.get("failed") == [] and [row["name"] for row in got["done"]] == ["Einkauf", "Angebot.txt", "Altes", todo["title"]], got
    assert lies("documents", "deleted", paper["id"]) and lies("files", "trashed", file["id"])
    assert lies("file_folders", "trashed", held["id"]) and lies("inbox_tasks", "trashed", todo["id"])
    # Watched and nothing of others read: done at once, no card.
    assert steps(anna, task) == []
    # What the run put away is no source that went missing: it goes on, and so does the next turn.
    tool_dispatch.invoke(task, "lumen_notes_search", dict(query="Brot"))
    ended(task)
    second = later(anna, task)
    back = tool_dispatch.invoke(second, "lumen_trash", dict(action="restore", items=[item(row["kind"], row) for row in got["done"]]))
    assert back["failed"] == [], back
    assert not lies("documents", "deleted", paper["id"]) and not lies("files", "trashed", file["id"])
    assert not lies("file_folders", "trashed", held["id"]) and not lies("inbox_tasks", "trashed", todo["id"])
    assert tool_dispatch.invoke(second, "lumen_notes_read", dict(id=paper["id"]))["body"] == "Milch und Brot"
    ended(second)
    third = later(anna, second)
    assert tool_dispatch.invoke(third, "lumen_notes_read", dict(id=paper["id"]))["title"] == "Einkauf"


def test_what_lies_in_a_bin_is_named_and_her_own_names_cost_no_card(inbox_target, people):
    anna, ben, _ = people
    paper, theirs = note(anna, "Einkauf"), note(ben, "Fremd")
    todo = inbox_task(anna.client, draft())
    own = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(own, "lumen_trash", dict(action="trash", items=[item("note", paper), item("inbox_task", todo)]))
    ok(ben.client.delete(f"/api/documents/{theirs['id']}", params=dict(revision=theirs["revision"])))
    ended(own)
    # A new conversation: only her own things are listed, and taking her own note out again asks nothing.
    fresh = running_task(anna.account, tools_enabled=True)
    [found] = tool_dispatch.invoke(fresh, "lumen_trash_list", dict(kind="note", search="einkauf"))["items"]
    assert (found["name"], found["revision"]) == ("Einkauf", 2), found
    back = tool_dispatch.invoke(fresh, "lumen_trash", dict(action="restore", items=[item("note", found)]))
    assert back["failed"] == [] and not lies("documents", "deleted", paper["id"]), back
    # A task may bring words of others (its title can be a mail's subject): after reading those, a change asks first.
    everything = tool_dispatch.invoke(fresh, "lumen_trash_list", dict())
    assert [row["kind"] for row in everything["items"]] == ["inbox_task"] and everything["more"] is False, everything
    held = tool_dispatch.invoke(fresh, "lumen_trash", dict(action="restore", items=[item("inbox_task", everything["items"][0])]))
    assert held["done"] is False and lies("inbox_tasks", "trashed", todo["id"]), held


@pytest.mark.parametrize("binned", [False, True], ids=["hers alone", "put away by Lumen before"])
def test_a_note_she_deleted_herself_still_ends_the_conversation_that_read_it(people, binned):
    anna = people[0]
    paper = note(anna, "Einkauf")
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_notes_read", dict(id=paper["id"]))
    if binned:
        [gone] = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("note", paper)]))["done"]
        tool_dispatch.invoke(task, "lumen_drive_folders", dict())
        ok(anna.client.post(f"/api/notes/{paper['id']}/restore", json=dict(revision=gone["revision"])))
        paper = ok(anna.client.get(f"/api/documents/{paper['id']}"))
        tool_dispatch.invoke(task, "lumen_drive_folders", dict())
    ok(anna.client.delete(f"/api/documents/{paper['id']}", params=dict(revision=paper["revision"])))
    assert refused(task, "lumen_drive_folders", dict())[0] >= 400


def tidied(who, *papers, binned):
    """Another conversation of hers: a run read these notes, put `binned` away itself and answered."""
    task = running_task(who.account, tools_enabled=True, prompt="Raeume die Marmeladenliste auf")
    tool_dispatch.invoke(task, "lumen_notes_read", dict(id=str(binned["id"])))
    [gone] = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("note", binned)]))["done"]
    # Read after the bin: after somebody else's note the trash would ask first.
    for paper in papers:
        tool_dispatch.invoke(task, "lumen_notes_read", dict(id=str(paper["id"])))
    ended(task)
    return task, gone


def looks_back(who, old):
    """A new conversation that finds the old one, and goes one step further after that."""
    task = running_task(who.account, tools_enabled=True)
    [found] = tool_dispatch.invoke(task, "lumen_conversation_read", dict(view="search", query="Marmeladenliste"))["items"]
    assert found["conversation"] == str(old["conversation_id"]), found
    return task


def step(task):
    return tool_dispatch.invoke(task, "lumen_drive_folders", dict())


@pytest.mark.parametrize("how", ["read", "handed along"])
def test_a_run_goes_on_after_it_found_a_conversation_that_put_away_what_it_read(people, how):
    anna = people[0]
    paper, kept = note(anna, "Einkauf"), note(anna, "Vorrat")
    old, _ = tidied(anna, kept, binned=paper)
    if how == "handed along":
        with connection() as db:
            db.execute("UPDATE tasks SET context_sources=%s WHERE id=%s",
                       (Jsonb([dict(id=paper["id"], revision=paper["revision"])]), old["id"]))
    task = looks_back(anna, old)
    step(task)
    ended(task)
    step(later(anna, task))


def test_a_run_goes_on_after_it_put_away_what_the_found_conversation_had_read(people):
    anna = people[0]
    paper, kept = note(anna, "Einkauf"), note(anna, "Vorrat")
    old, _ = tidied(anna, kept, binned=paper)
    task = looks_back(anna, old)
    [done] = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("note", kept)]))["done"]
    step(task)
    ended(task)
    step(later(anna, task))


def test_a_run_goes_on_after_it_forgot_a_memory_the_found_conversation_had_read(people):
    anna = people[0]
    paper = note(anna, "Einkauf")
    switched_on(anna.client)
    memory = ok(anna.client.post("/api/documents", json=dict(kind="memory", title="Marmelade", body="Mag Quitte.", confirmed=True)))
    old = running_task(anna.account, tools_enabled=True, prompt="Raeume die Marmeladenliste auf")
    tool_dispatch.invoke(old, "lumen_memory_read", dict(id=memory["id"]))
    ended(old)
    task = looks_back(anna, old)
    assert tool_dispatch.invoke(task, "lumen_memory_forget", dict(id=memory["id"], revision=1))["status"] == "vergessen"
    step(task)


@pytest.mark.parametrize("what", ["she deletes it", "she locks it", "she takes it out and deletes it", "access ends"])
def test_a_found_conversation_still_ends_the_run_when_its_source_is_taken_from_lumen(people, what):
    anna, ben, _ = people
    paper, kept = note(anna, "Einkauf"), note(ben if what == "access ends" else anna, "Vorrat")
    if what == "access ends":
        shared = share(ben.account, anna.account)
        with connection() as db:
            db.execute("UPDATE documents SET data_owner=%s WHERE id=%s", (shared, kept["id"]))
    old, gone = tidied(anna, kept, binned=paper)
    task = looks_back(anna, old)
    step(task)
    # After the search, so that the refusal below is the recheck of what was found, not the search leaving it out.
    if what == "she deletes it":
        ok(anna.client.delete(f"/api/documents/{kept['id']}", params=dict(revision=kept["revision"])))
    elif what == "she locks it":
        ok(anna.client.patch(f"/api/documents/{kept['id']}",
                             json=dict(revision=kept["revision"], title="Vorrat", body=kept["body"], ai_allowed=False)))
    elif what == "she takes it out and deletes it":
        ok(anna.client.post(f"/api/notes/{paper['id']}/restore", json=dict(revision=gone["revision"])))
        again = ok(anna.client.get(f"/api/documents/{paper['id']}"))
        ok(anna.client.delete(f"/api/documents/{paper['id']}", params=dict(revision=again["revision"])))
    else:
        with connection() as db:
            db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
                       (shared.project_id, anna.account["id"]))
    # The step before went through, so what ends the run now is what was taken (403 of the source check, told as ended).
    assert refused(task, "lumen_drive_folders", dict()) == (503, "Die Werkzeugverbindung ist beendet.")


@pytest.mark.parametrize("then", ["she leaves it there", "she takes it out and deletes it"])
def test_a_found_conversation_whose_note_she_took_back(people, then):
    anna = people[0]
    levels(anna.client, notes="unasked")
    autonomous(anna.client, True)
    # Only a run nobody watches leaves a step she can take back.
    old = running_task(anna.account, tools_enabled=True, watched=False, prompt="Raeume die Marmeladenliste auf")
    made = tool_dispatch.invoke(old, "lumen_notes_create", dict(title="Vorrat", body="Quitte"))
    paper = lies("acts", "undo->>'note'", made["act"])
    tool_dispatch.invoke(old, "lumen_notes_read", dict(id=paper))
    ok(anna.client.post(f"/api/acts/{made['act']}/undo", json={}))
    ended(old)
    if then == "she takes it out and deletes it":
        ok(anna.client.post(f"/api/notes/{paper}/restore", json=dict(revision=lies("documents", "revision", paper))))
        old = later(anna, old)
        tool_dispatch.invoke(old, "lumen_notes_read", dict(id=paper))
        ended(old)
    task = looks_back(anna, old)
    step(task)
    if then == "she leaves it there":
        ended(task)
        step(later(anna, task))
    else:
        ok(anna.client.delete(f"/api/documents/{paper}", params=dict(revision=lies("documents", "revision", paper))))
        # Out of the bin she holds it as her own: deleting it now is hers, whatever she took back before.
        assert refused(task, "lumen_drive_folders", dict()) == (503, "Die Werkzeugverbindung ist beendet.")


def test_what_does_not_work_is_said_per_thing_and_the_rest_is_done(people):
    anna, ben, _ = people
    paper, full, theirs = note(anna, "Einkauf"), folder(anna, "Voll"), note(ben, "Fremd")
    inside = stored_file(anna.account, "Drin.txt")
    with connection() as db:
        db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (full["id"], inside["id"]))
    memory = uuid4()
    with connection() as db:
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body,ai_allowed,confirmed) VALUES(%s,%s,%s,'memory','Wichtig','Geheimnis',true,true)",
                   (memory, anna.account["data_owner"], anna.id))
    task = running_task(anna.account, tools_enabled=True)
    got = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[
        item("folder", full), item("note", paper), item("note", theirs),
        dict(kind="note", id=str(memory), revision=1), dict(kind="note", id=paper["id"], revision=9)]))
    assert [row["name"] for row in got["done"]] == ["Einkauf"], got
    reasons = [row["reason"] for row in got["failed"]]
    assert len(reasons) == 4 and reasons[0].startswith("Ordner ist nicht leer"), got
    # A memory is no note here (deleting one forgets it for good), and another person's note is not hers to put away.
    assert lies("documents", "body", memory) == "Geheimnis" and not lies("documents", "deleted", memory)
    assert not lies("documents", "deleted", theirs["id"]) and not lies("file_folders", "trashed", full["id"])
    # Nothing works: the call is refused with the reason, so it can be made again once that is cleared.
    status, detail = refused(task, "lumen_trash", dict(action="restore", items=[item("folder", full)]))
    assert status == 409 and detail == "Liegt nicht im Papierkorb."
    with pytest.raises(HTTPException):
        tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[dict(kind="mail", id=str(uuid4()), revision=1)]))


def test_after_others_words_it_waits_on_a_card_that_names_the_things_and_is_taken_back(people):
    anna, ben, _ = people
    paper = note(anna, "Einkauf")
    file = stored_file(anna.account, "Angebot.txt")
    task = others_words_read(anna, ben)
    held = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("note", paper), item("file", file)]))
    assert held["done"] is False, held
    [card] = steps(anna, task)
    assert card["names"] == {paper["id"]: "Einkauf", str(file["id"]): "Angebot.txt"}, card
    assert card["step"]["back"] == "bin" and card["area"] == "notes" and card["label"] == "In den Papierkorb legen oder zurückholen"
    assert not lies("documents", "deleted", paper["id"]) and not lies("files", "trashed", file["id"])
    ended(task)
    assert decide(anna, card)["state"] == "done" and steps(anna, task)[0]["can_undo"]
    assert lies("documents", "deleted", paper["id"]) and lies("files", "trashed", file["id"])
    # The card still names them though they lie in the bins now.
    assert steps(anna, task)[0]["names"][paper["id"]] == "Einkauf"
    assert ok(anna.client.post(f"/api/acts/{card['id']}/undo", json={}))["state"] == "undone"
    assert not lies("documents", "deleted", paper["id"]) and not lies("files", "trashed", file["id"])


PARTLY = "Nur zum Teil erledigt. Was nicht gelungen ist, steht beim Schritt."


def test_what_stayed_after_her_yes_is_said_on_the_card_in_the_notice_and_to_lumen(mail_key, people):
    anna, ben, _ = people
    box = mailbox(anna)
    papers = [written(anna, box, subject) for subject in ("Angebot", "Freitag", "Montag", "Dienstag")]
    task = others_words_read(anna, ben)
    held = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("mail_draft", paper) for paper in papers]))
    assert held["done"] is False, held
    [card] = steps(anna, task)
    # Released for later while the card waits: it stays and will be sent.
    with connection() as db:
        db.execute("UPDATE mail_drafts SET state='scheduled',scheduled_at=now()+interval '1 day' WHERE id=%s", (papers[1]["id"],))
    ended(task)
    answered = decide(anna, card)
    stayed = "„Freitag“: Geplante und gesendete Nachrichten bleiben, wie sie sind."
    assert answered["state"] == "done" and answered["error"] == "Nicht gelungen:\n" + stayed, answered
    assert lies("mail_drafts", "state", papers[1]["id"]) == "scheduled"
    with connection() as db:
        notice = db.execute("SELECT kind,body FROM notifications WHERE source_key=%s", (f"act:{card['id']}",)).fetchone()
        prompt = db.execute("SELECT prompt FROM tasks WHERE parent_id=%s", (task["id"],)).fetchone()["prompt"]
    assert (notice["kind"], notice["body"]) == ("problem", PARTLY), notice
    assert "only partly done" in prompt and stayed in prompt, prompt
    # Nobody else calls it done whole: the run's tool list, „Was ist neu?“ and what a later turn reads of the call.
    listed = ok(anna.client.get(f"/api/tasks/{task['id']}/tools"))
    second = running_task(anna.account, tools_enabled=True)
    news = tool_dispatch.invoke(second, "lumen_news_since", dict(area="done", timezone="UTC"))["done"]["items"]
    calls = tool_dispatch.invoke(second, "lumen_conversation_read",
                                 dict(view="calls", conversation=str(task["conversation_id"])))["items"]
    said = ([row["step"] for row in listed if row["name"] == "lumen_trash"],
            [row.get("partly") for row in news if row["kind"] == "lumen"],
            [row["now"] for row in calls if row["name"] == "lumen_trash"])
    assert said == (["partly"], [True], ["carried out only in part; do not make the same call again."]), said
    # What did go is taken back, and nothing else.
    assert ok(anna.client.post(f"/api/acts/{card['id']}/undo", json={}))["state"] == "undone"
    assert [lies("mail_drafts", "state", paper["id"]) for paper in papers] == ["pending", "scheduled", "pending", "pending"]


def test_what_stayed_of_a_change_made_without_asking_counts_as_a_problem(mail_key, people):
    anna = people[0]
    box = mailbox(anna)
    paper, planned = (written(anna, box, subject) for subject in ("Angebot", "Freitag"))
    with connection() as db:
        db.execute("UPDATE mail_drafts SET state='scheduled',scheduled_at=now()+interval '1 day' WHERE id=%s", (planned["id"],))
    levels(anna.client, mail="unasked")
    autonomous(anna.client, True)
    task = running_task(anna.account, tools_enabled=True, watched=False)
    got = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("mail_draft", paper), item("mail_draft", planned)]))
    # The model has what did not work by id and reason; by name it is said to her, on the step.
    assert got["done"] is True and got["error"] == "" and [row["id"] for row in got["result"]["failed"]] == [planned["id"]], got
    [step] = steps(anna, task)
    assert "„Freitag“: " in step["error"], step
    with connection() as db:
        notice = db.execute("SELECT kind,body FROM notifications WHERE source_key=%s", (f"act:{step['id']}",)).fetchone()
    assert (notice["kind"], notice["body"]) == ("problem", PARTLY), notice


def test_a_run_nobody_watches_follows_the_strictest_area_of_its_things(people):
    anna = people[0]
    paper = note(anna, "Einkauf")
    file = stored_file(anna.account, "Angebot.txt")
    ok(anna.client.put("/api/acts/levels", json=dict(revision=0, levels=dict(notes="unasked", files="read"), autonomous=True)))
    task = running_task(anna.account, tools_enabled=True, watched=False)
    both = dict(action="trash", items=[item("note", paper), item("file", file)])
    status, _ = refused(task, "lumen_trash", both)
    assert status == 403 and not lies("documents", "deleted", paper["id"])
    # The note alone stands in an area that runs without asking: made at once, as a step with its way back.
    made = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("note", paper)]))
    assert made["done"] is True and lies("documents", "deleted", paper["id"]), made
    [step] = steps(anna, task)
    assert step["can_undo"]
    # With permission: it waits.
    ok(anna.client.put("/api/acts/levels", json=dict(revision=1, levels=dict(files="confirm"))))
    waits = tool_dispatch.invoke(task, "lumen_trash", both | dict(items=[item("file", file)]))
    assert waits["done"] is False and not lies("files", "trashed", file["id"]), waits


def test_a_note_attached_to_the_chat_can_be_put_away_and_the_conversation_goes_on(people, monkeypatch):
    anna = people[0]
    paper = note(anna, "Einkauf")
    task = running_task(anna.account, tools_enabled=True,
                        attachments='[{"id":"%s","kind":"note","mode":"reference","revision":%d}]' % (paper["id"], paper["revision"]))
    # A chat with something attached is one that has read what may be somebody else's: it asks first.
    held = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("note", paper)]))
    assert held["done"] is False, held
    ended(task)
    [card] = steps(anna, task)
    assert decide(anna, card)["state"] == "done" and lies("documents", "deleted", paper["id"])
    # Her yes wakes the conversation: the next turn is answered, the note it was given lies in the bin.
    with connection() as db:
        woken = db.execute("SELECT id FROM tasks WHERE parent_id=%s", (task["id"],)).fetchone()["id"]
    assert answered(dict(id=woken), monkeypatch) == ("completed", True)


@pytest.mark.parametrize("kind", ["note", "file"])
def test_a_shared_thing_goes_as_on_her_click(people, kind):
    """What she may only read she cannot put away, and what she may change goes the way of the click: same refusal, same
    state, same events. Another run that read it is ended as after a click."""
    anna, ben, _ = people

    def shared(role):
        if kind == "file":
            row = stored_file(anna.account, f"{uuid4()}.txt")
            grant(anna.client, row, ben.account, role=role)
            return row
        row = note(anna, "Plan")
        project = share(anna.account, ben.account, role)
        with connection() as db:
            db.execute("UPDATE documents SET data_owner=%s WHERE id=%s", (project, row["id"]))
        return row

    def now(row):
        table = "documents" if kind == "note" else "files"
        return ok(ben.client.get(f"/api/{table}/{row['id']}"))

    def click(row):
        current = now(row)
        if kind == "note":
            return ben.client.delete(f"/api/documents/{row['id']}", params=dict(revision=current["revision"]))
        return ben.client.patch(f"/api/files/{row['id']}", json=dict(
            name=current["name"], folder_id=current["folder_id"], revision=current["revision"], trashed=True))

    def told(change):
        """The events of notes or files that `change` sends."""
        with connection() as db:
            mark = db.execute("SELECT coalesce(max(id),0) v FROM events").fetchone()["v"]
        change()
        with connection() as db:
            rows = db.execute("SELECT kind FROM events WHERE id>%s AND (kind LIKE 'document%%' OR kind LIKE 'note%%' OR kind LIKE 'file%%')", (mark,)).fetchall()
        return sorted(row["kind"] for row in rows)

    def bin_it(task, row):
        return tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item(kind, row, now(row)["revision"])]))

    read = shared("reader")
    task = running_task(ben.account, tools_enabled=True)
    status = click(read).status_code
    assert status >= 400 and refused(task, "lumen_trash", dict(action="trash", items=[item(kind, read, now(read)["revision"])]))[0] == status

    clicked, tooled = shared("editor"), shared("editor")
    by_click = told(lambda: ok(click(clicked)))
    by_tool = told(lambda: bin_it(running_task(ben.account, tools_enabled=True), tooled))
    assert by_tool == by_click and by_tool, (by_tool, by_click)
    column = ("documents", "deleted") if kind == "note" else ("files", "trashed")
    assert lies(*column, tooled["id"]) and lies(*column, clicked["id"])

    # Another run of hers that read a thing and then sees it put away elsewhere stops, however it was put away.
    used = shared("editor")
    reading = running_task(ben.account, tools_enabled=True)
    tool_dispatch.invoke(reading, "lumen_notes_read" if kind == "note" else "lumen_files_versions", dict(id=str(used["id"])))
    bin_it(running_task(ben.account, tools_enabled=True), used)
    assert refused(reading, "lumen_drive_folders", dict())[0] >= 400


@pytest.mark.parametrize("granted", ["folder", "file"])
def test_a_file_in_a_shared_or_private_folder_goes_as_on_her_click(people, granted):
    """A file in a folder she was given, and a file given to her alone that lies in the owner's own folder."""
    anna, ben, _ = people

    def made(name):
        held = folder(anna, f"Ordner {name}")
        row = stored_file(anna.account, f"{name}.txt")
        with connection() as db:
            db.execute("UPDATE files SET folder_id=%s WHERE id=%s", (held["id"], row["id"]))
        grant(anna.client, held if granted == "folder" else row, ben.account, granted, role="editor")
        return row

    def state(row):
        with connection() as db:
            found = db.execute("SELECT trashed,folder_id IS NULL top FROM files WHERE id=%s", (row["id"],)).fetchone()
        return found["trashed"], found["top"]

    clicked, tooled = made("klick"), made("werkzeug")
    seen = ok(ben.client.get(f"/api/files/{clicked['id']}"))
    click = ben.client.patch(f"/api/files/{clicked['id']}", json=dict(
        name=seen["name"], folder_id=seen["folder_id"], revision=seen["revision"], trashed=True))
    revision = ok(ben.client.get(f"/api/files/{tooled['id']}"))["revision"]
    task = running_task(ben.account, tools_enabled=True)
    things = dict(action="trash", items=[item("file", tooled, revision)])
    if click.status_code != 200:
        assert refused(task, "lumen_trash", things)[0] == click.status_code, click.text
    else:
        assert tool_dispatch.invoke(task, "lumen_trash", things)["failed"] == []
    assert state(tooled) == state(clicked), (click.status_code, state(tooled), state(clicked))


def test_a_recording_goes_into_its_bin_and_back(native_data, audio):
    saved = record(audio, title="Planung")
    anna = audio.user
    task = running_task(anna, tools_enabled=True)
    gone = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("recording", saved)]))
    assert gone["failed"] == [] and lies("audio_records", "archived", saved["id"]), gone
    listed = tool_dispatch.invoke(task, "lumen_trash_list", dict(kind="recording"))["items"]
    assert [(row["name"], row["revision"]) for row in listed] == [("Planung", gone["done"][0]["revision"])], listed
    fresh = running_task(anna, tools_enabled=True)
    back = tool_dispatch.invoke(fresh, "lumen_trash", dict(action="restore", items=[item("recording", listed[0])]))
    assert back["failed"] == [] and not lies("audio_records", "archived", saved["id"]), back


@pytest.fixture
def mail_key(monkeypatch, tmp_path):
    """Drafts need the service key the server only reads."""
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    from service_keys import service_cipher

    service_cipher()


def resumed(task):
    """The turn that answers once she decided on a card, at work."""
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes' "
                          "WHERE parent_id=%s RETURNING *", (task["id"],)).fetchone()


def written(who, box, subject):
    body = dict(id=str(uuid4()), account_id=box["id"], recipients=["kai@example.test"], subject=subject, body="Text")
    return ok(who.client.post("/api/inbox/drafts", json=body))


def test_a_draft_goes_into_its_bin_and_back_and_a_released_or_sent_one_stays(mail_key, people):
    anna = people[0]
    box = mailbox(anna)
    paper, planned, gone = (written(anna, box, subject) for subject in ("Angebot", "Freitag", "Weg"))
    # As released for later and as sent: the mailbox here has no sign-in to release one with.
    with connection() as db:
        db.execute("UPDATE mail_drafts SET state='scheduled',scheduled_at=now()+interval '1 day',revision=2 WHERE id=%s", (planned["id"],))
        db.execute("UPDATE mail_drafts SET state='accepted' WHERE id=%s", (gone["id"],))
    task = running_task(anna.account, tools_enabled=True)
    got = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[
        item("mail_draft", paper), item("mail_draft", planned, 2), item("mail_draft", gone)]))
    assert [row["name"] for row in got["done"]] == ["Angebot"], got
    assert [row["reason"] for row in got["failed"]] == ["Geplante und gesendete Nachrichten bleiben, wie sie sind."] * 2, got
    assert lies("mail_drafts", "state", paper["id"]) == "declined"
    assert lies("mail_drafts", "state", planned["id"]) == "scheduled" and lies("mail_drafts", "state", gone["id"]) == "accepted"
    listed = tool_dispatch.invoke(task, "lumen_trash_list", dict(kind="mail_draft"))["items"]
    assert [(row["name"], row["revision"]) for row in listed] == [("Angebot", 2)], listed
    fresh = running_task(anna.account, tools_enabled=True)
    back = tool_dispatch.invoke(fresh, "lumen_trash", dict(action="restore", items=[item("mail_draft", listed[0])]))
    assert back["failed"] == [] and lies("mail_drafts", "state", paper["id"]) == "pending", back
    assert tool_dispatch.invoke(fresh, "lumen_trash_list", dict(kind="mail_draft"))["items"] == []
    assert refused(fresh, "lumen_trash", dict(action="restore", items=[item("mail_draft", paper, 3)])) == (409, "Liegt nicht im Papierkorb.")
    # A draft of a mailbox that is gone cannot be taken out, so it is not offered.
    with connection() as db:
        db.execute("UPDATE mail_drafts SET state='declined' WHERE id=%s", (paper["id"],))
        db.execute("UPDATE mail_accounts SET revoked=true WHERE id=%s", (box["id"],))
    assert tool_dispatch.invoke(running_task(anna.account, tools_enabled=True), "lumen_trash_list", dict(kind="mail_draft"))["items"] == []


def kept(who, identity):
    return ok(who.client.get(f"/api/code-library/{identity}"))


def running_flow(who):
    """An automation that is switched on: tested once, then enabled."""
    flow = entry(who.client, plan(clock_source(), node("save_note", "Uhr")))
    test_saved(who.client, flow)
    ok(enable(who.client, flow))
    return kept(who, flow["id"])


def switched(identity):
    with connection() as db:
        return db.execute("SELECT enabled FROM code_block_triggers WHERE entry_id=%s", (identity,)).fetchone()["enabled"]


def test_a_flow_a_routine_entry_and_a_tool_are_archived_as_in_the_app_and_come_back_switched_off(people):
    anna = people[0]
    flow = running_flow(anna)
    routine = ok(anna.client.post("/api/routines", json=dict(name="Morgens", kind="assistant", prompt="Kurz")))
    ok(anna.client.patch(f"/api/routines/{routine['id']}", json=dict(enabled=True, revision=routine["revision"])))
    bound = ok(anna.client.post("/api/code-library", json=dict(kind="automation", title="Morgenlauf", definition=dict(routine_id=routine["id"]))))
    tool = ok(anna.client.post("/api/code-library", json=dict(kind="tool", title="Vergleich", definition=dict(prompt="Vergleiche."))))
    project = ok(anna.client.post("/api/code-library", json=dict(kind="code", title="Gartenhaus")))
    task = running_task(anna.account, tools_enabled=True)
    # It reads the automations first, then puts them away itself.
    tool_dispatch.invoke(task, "lumen_code_list", dict())
    bound = kept(anna, bound["id"])
    things = [item("automation", flow), item("automation", bound), item("tool", tool)]
    got = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=things + [item("automation", project), item("tool", flow)]))
    assert [row["name"] for row in got["done"]] == ["Typed automation", "Morgenlauf", "Vergleich"] and len(got["failed"]) == 2, got
    assert all(kept(anna, row["id"])["archived"] for row in got["done"]) and not kept(anna, project["id"])["archived"]
    assert not switched(flow["id"]) and not lies("routines", "enabled", routine["id"])
    # Its own change is no source that went missing: the run goes on.
    listed = tool_dispatch.invoke(task, "lumen_trash_list", dict(kind="automation"))["items"]
    assert sorted(row["name"] for row in listed) == ["Morgenlauf", "Typed automation"], listed
    ended(task)
    second = later(anna, task)
    back = tool_dispatch.invoke(second, "lumen_trash", dict(action="restore", items=[item(row["kind"], row) for row in got["done"]]))
    assert back["failed"] == [], back
    assert not any(kept(anna, row["id"])["archived"] for row in got["done"])
    # As in the app: back in the collection, and switched off until she switches it on.
    assert not switched(flow["id"]) and not lies("routines", "enabled", routine["id"])
    ended(second)
    assert tool_dispatch.invoke(later(anna, second), "lumen_code_list", dict())["items"]


@pytest.mark.parametrize("touched", ["archived by hand", "taken out again by hand after Lumen put it away"])
def test_an_automation_she_changes_herself_still_ends_the_conversation_that_read_it(people, touched):
    anna = people[0]
    flow = entry(anna.client, plan(clock_source(), node("save_note", "Uhr")))
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_code_list", dict())
    if touched != "archived by hand":
        tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("automation", flow)]))
        tool_dispatch.invoke(task, "lumen_drive_folders", dict())
    current = kept(anna, flow["id"])
    body = {key: current[key] for key in ("kind", "title", "description", "definition", "project_id", "revision", "favorite", "archived")}
    ok(anna.client.put(f"/api/code-library/{flow['id']}", json=body | dict(archived=not current["archived"])))
    assert refused(task, "lumen_drive_folders", dict())[0] >= 400


def test_a_draft_and_an_automation_wait_on_one_card_that_names_them_and_are_taken_back(mail_key, people):
    anna, ben, _ = people
    paper = written(anna, mailbox(anna), "Angebot")
    flow = running_flow(anna)
    task = others_words_read(anna, ben)
    # Both were read in this conversation: putting them away leaves it usable.
    tool_dispatch.invoke(task, "lumen_inbox_read", dict(area="drafts", resource=paper["id"]))
    tool_dispatch.invoke(task, "lumen_code_read", dict(entry_id=flow["id"]))
    held = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("mail_draft", paper), item("automation", flow)]))
    assert held["done"] is False, held
    [card] = steps(anna, task)
    assert card["names"] == {paper["id"]: "Angebot", flow["id"]: "Typed automation"}, card
    ended(task)
    assert decide(anna, card)["state"] == "done"
    assert lies("mail_drafts", "state", paper["id"]) == "declined" and kept(anna, flow["id"])["archived"] and not switched(flow["id"])
    second = resumed(task)
    assert len(tool_dispatch.invoke(second, "lumen_trash_list", dict(kind="automation"))["items"]) == 1
    assert ok(anna.client.post(f"/api/acts/{card['id']}/undo", json={}))["state"] == "undone"
    assert lies("mail_drafts", "state", paper["id"]) == "pending" and not kept(anna, flow["id"])["archived"] and not switched(flow["id"])
    tool_dispatch.invoke(second, "lumen_drive_folders", dict())


def test_a_mail_rule_is_archived_and_taken_back_and_lumen_may_change_it_afterwards(people):
    anna = people[0]
    source = dict(kind="message", text="", trigger=dict(kind="message", account_id=mailbox(anna)["id"], mailbox="INBOX",
                                                        sender="", sample=dict(uid=10, validity="11")))
    rule = entry(anna.client, plan(source, node("mail_action", dict(action="important"))))
    # Switched on as after its test, which this mailbox has no sign-in for.
    with connection() as db:
        db.execute("UPDATE code_block_triggers SET enabled=true WHERE entry_id=%s", (rule["id"],))
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_code_list", dict())
    [gone] = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("automation", rule)]))["done"]
    assert kept(anna, rule["id"])["archived"] and not switched(rule["id"])
    [back] = tool_dispatch.invoke(task, "lumen_trash", dict(action="restore", items=[item("automation", gone)]))["done"]
    after = kept(anna, rule["id"])
    assert not after["archived"] and not switched(rule["id"])
    assert json.loads(after["definition"]["flow"]) == json.loads(rule["definition"]["flow"])
    # And on from what it took back: it changes the rule and goes on.
    changed = tool_dispatch.invoke(task, "lumen_code_prepare", dict(
        title="Post", plan=rule["definition"]["flow"], entry_id=rule["id"], revision=back["revision"]))
    assert changed["revision"] == back["revision"] + 1, changed
    tool_dispatch.invoke(task, "lumen_drive_folders", dict())


def test_the_archive_of_the_collection_shows_to_a_paired_computer_only_with_code(people):
    anna = people[0]
    flow = entry(anna.client, plan(clock_source(), node("save_note", "Uhr")))
    ok(anna.client.put(f"/api/code-library/{flow['id']}", json=dict(
        kind="automation", title=flow["title"], description="", definition=flow["definition"], project_id=None,
        revision=flow["revision"], favorite=False, archived=True)))
    for areas, seen in ((["tasks", "drive"], []), (["tasks", "code"], ["Typed automation"])):
        computer = paired(anna.client, areas)[1]
        task = running_task(anna.account, computer["id"], tools_enabled=True)
        assert [row["name"] for row in tool_dispatch.invoke(task, "lumen_trash_list", dict())["items"]] == seen, areas


def test_what_is_switched_on_is_put_away_only_with_her_yes_and_comes_back_switched_off(people):
    anna = people[0]
    flow = running_flow(anna)
    routine = ok(anna.client.post("/api/routines", json=dict(name="Morgens", kind="assistant", prompt="Kurz")))
    ok(anna.client.patch(f"/api/routines/{routine['id']}", json=dict(enabled=True, revision=routine["revision"])))
    bound = ok(anna.client.post("/api/code-library", json=dict(kind="automation", title="Morgenlauf", definition=dict(routine_id=routine["id"]))))
    idle = entry(anna.client, plan(clock_source(), node("save_note", "Uhr")))
    tool = ok(anna.client.post("/api/code-library", json=dict(kind="tool", title="Vergleich", definition=dict(prompt="Vergleiche."))))
    levels(anna.client, tasks="unasked")
    autonomous(anna.client, True)
    task = running_task(anna.account, tools_enabled=True, watched=False)
    # Like pausing it: taking it back does not switch it on again, so it waits whatever her level says.
    for row in (flow, bound):
        held = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("automation", row)]))
        assert held["done"] is False, held
    assert switched(flow["id"]) and lies("routines", "enabled", routine["id"])
    # What is switched off comes back as it was: made at once, as before.
    made = tool_dispatch.invoke(task, "lumen_trash", dict(action="trash", items=[item("automation", idle), item("tool", tool)]))
    assert made["done"] is True and kept(anna, idle["id"])["archived"] and kept(anna, tool["id"])["archived"], made
    waiting = [step for step in steps(anna, task) if step["state"] == "proposed"]
    assert len(waiting) == 2 and all("schaltet sie nicht wieder ein" in step["why"][0] for step in waiting), waiting
    ended(task)
    assert decide(anna, waiting[0])["state"] == "done" and not switched(flow["id"])
    assert ok(anna.client.post(f"/api/acts/{waiting[0]['id']}/undo", json={}))["state"] == "undone"
    assert not kept(anna, flow["id"])["archived"] and not switched(flow["id"])
    with connection() as db:
        said = db.execute("SELECT body FROM notifications WHERE source_key=%s", (f"act:{waiting[0]['id']}",)).fetchone()["body"]
    assert said == "Zurückgeholt. Eine Automation bleibt dabei ausgeschaltet."


def test_a_card_names_the_task_and_the_folder_that_lie_in_a_bin(inbox_target, people):
    anna = people[0]
    todo = inbox_task(anna.client, draft())
    held = folder(anna, "Altes")
    gone = ok(anna.client.patch(f"/api/inbox/tasks/{todo['id']}", json=dict(revision=todo["revision"], done=False, trashed=True)))
    lying = ok(anna.client.patch(f"/api/file-folders/{held['id']}", json=dict(name="Altes", parent_id=None, trashed=True, revision=held["revision"])))
    task = running_task(anna.account, tools_enabled=True, watched=False)
    tool_dispatch.invoke(task, "lumen_inbox_task_create", dict(id=todo["id"], revision=gone["revision"], done=True))
    tool_dispatch.invoke(task, "lumen_drive_edit", dict(kind="folder", id=held["id"], revision=lying["revision"], action="rename", name="Neu"))
    assert [step["names"] for step in steps(anna, task)] == [{todo["id"]: todo["title"]}, {held["id"]: "Altes"}]
