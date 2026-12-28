"""A watched run that has read what others wrote changes only with her yes, where the change can wait as a step she
can also take back (`rust/src/acts.rs`)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import group, ok, person, send
from test_inbox_tasks import inbox_target  # noqa: F401
from test_chat_lumen import asks_after, asks_alone, claimed, finished, people, turns  # noqa: F401
from test_drive_sharing import create as stored_file
from test_inbox import setup
from test_projects import collection
from test_rust_mail_change import ARCHIVE, archive_exists, flags, imap_server, writable  # noqa: F401
from test_rust_routine_news import filled, reference


def steps(who, task):
    return [row for row in reversed(ok(who.client.get("/api/acts"))) if row["task_id"] == str(task["id"])]


def notes(who):
    with connection() as db:
        return sorted(row["title"] for row in db.execute(
            "SELECT title FROM documents WHERE kind='note' AND NOT deleted AND data_owner::text LIKE %s", (f"%{who.id}%",)))


def decide(who, step, allow=True):
    return ok(who.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=allow)))


def test_after_others_words_the_changes_wait_for_one_yes_and_can_be_taken_back(inbox_target, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Das Angebot brauche ich bis Freitag."))
    # Nothing of others read: made at once, as before.
    own = running_task(anna.account, tools_enabled=True)
    assert tool_dispatch.invoke(own, "lumen_notes_create", dict(title="Eigenes", body="x"))["id"]
    assert notes(anna) == ["Eigenes"] and steps(anna, own) == []

    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    for name, arguments in (
        ("lumen_notes_create", dict(title="Angebot", body="bis Freitag")),
        ("lumen_inbox_task_create", dict(title="Angebot teilen")),
        ("lumen_notification_remind", dict(title="Angebot", due=(datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ"))),
    ):
        held = tool_dispatch.invoke(task, name, arguments)
        assert held["done"] is False and "Not done yet" in held["status"], (name, held)
    assert notes(anna) == ["Eigenes"]
    waiting = steps(anna, task)
    assert [(row["kind"], row["step"]["tool"], row["state"]) for row in waiting] == [
        ("tool", "lumen_notes_create", "proposed"), ("tool", "lumen_inbox_task_create", "proposed"), ("tool", "lumen_notification_remind", "proposed")]

    def stepped():
        """What the work steps of the run say of the calls that held a change: the state of the change, not of the call."""
        return [(row["name"], row["step"]) for row in ok(anna.client.get(f"/api/tasks/{task['id']}/tools")) if row["step"]]

    names = ["lumen_notes_create", "lumen_inbox_task_create", "lumen_notification_remind"]
    assert stepped() == [(name, "proposed") for name in names]
    assert [decide(anna, row)["state"] for row in waiting] == ["done", "done", "done"]
    assert stepped() == [(name, "done") for name in names]
    assert notes(anna) == ["Angebot", "Eigenes"]
    # Her yes does not make what the run had read her own.
    with connection() as db:
        marks = {row["title"]: row["holds_foreign"] for row in db.execute("SELECT title,holds_foreign FROM documents WHERE kind='note' AND title IN ('Angebot','Eigenes')")}
    assert marks == {"Angebot": True, "Eigenes": False}
    for row in reversed(waiting):
        assert ok(anna.client.post(f"/api/acts/{row['id']}/undo", json={}))["state"] == "undone"
    assert notes(anna) == ["Eigenes"]
    assert stepped() == [(name, "undone") for name in names]


def test_a_held_step_is_stored_as_the_program_writes_it_whatever_language_she_reads(people):
    anna, ben, _ = people
    # What the web interface stores when she chooses English: her lists say the step in English, the row keeps the program's words.
    ok(anna.client.put("/api/sync-preferences", json={"revision": 0, "enabled": False, "profile": {"language": "en", "appearance": "glass"}}))
    chat = group(anna, ben)
    ok(send(ben, chat, "Das Angebot brauche ich bis Freitag."))
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    assert tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Angebot", body="bis Freitag"))["done"] is False
    step, = steps(anna, task)
    assert step["title"] == "Änderung von Lumen"
    assert step["why"] == ["Dieser Auftrag hat Fremdes gelesen, etwa Nachrichten, Mails oder Webseiten. Darum erst mit deiner Erlaubnis."]
    # Her notice carries what she calls the tool, as the card does (`label`); the language of the page says it.
    with connection() as db:
        assert db.execute("SELECT title FROM notifications WHERE user_id=%s AND source_key=%s", (anna.id, f"act:{step['id']}")).fetchone()["title"] == "Notiz anlegen"


def test_a_reminder_that_cannot_work_is_refused_with_its_reason_before_she_is_asked(people):
    anna, ben, _ = people
    task = others_words_read(anna, ben)

    def due(**ahead):
        return (datetime.now(timezone.utc) + timedelta(**ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Told at once, as the tool would tell it: no card for a yes that cannot work.
    for when, reason in ((due(days=-1), "Fälligkeit"), (due(days=400), "ein Jahr"), ("morgen früh", "Zeitzone")):
        with pytest.raises(Exception, match=reason):
            tool_dispatch.invoke(task, "lumen_notification_remind", dict(title="Zähler", due=when))
    assert steps(anna, task) == []
    # What is right waits as before, and her yes is only asked once.
    held = tool_dispatch.invoke(task, "lumen_notification_remind", dict(title="Zähler", due=due(days=2)))
    assert held["done"] is False and [row["state"] for row in steps(anna, task)] == ["proposed"]


def test_the_next_question_of_that_conversation_is_held_too(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Morgen um acht."))
    first = ok(asks_alone(anna, chat, "Was ist passiert?"))["task"]
    tool_dispatch.invoke(claimed(first), "lumen_chat_read", dict(chat=chat))
    finished(first)
    second = claimed(ok(asks_after(anna, chat, "Leg eine Aufgabe an.", first))["task"])
    assert tool_dispatch.invoke(second, "lumen_inbox_task_create", dict(title="Um acht da sein"))["done"] is False
    step, = steps(anna, second)
    assert decide(anna, step, False)["state"] == "declined" and notes(anna) == []
    assert str(turns(anna)[-1]["id"]) == str(second["id"])


def test_mail_and_project_changes_wait_too_and_are_made_on_her_yes(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    ben = person("Ben")
    chat = group(her, ben)
    ok(send(ben, chat, "Bitte als Haus ablegen."))
    message = uuid5(UUID(cfg["id"]), "INBOX:1:7")
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], cfg["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": []})))
    project = collection(owner, "Haus")["id"]
    mail = ok(owner.get(f"/api/inbox/messages/{message}/reference"))
    mail = mail.get("reference_revision", mail.get("revision"))
    with connection() as db:
        revision = db.execute("SELECT revision FROM project_collections WHERE id=%s", (project,)).fetchone()["revision"]

    task = running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    for name, arguments in (
        ("lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=mail, labels=["Haus"]))),
        ("lumen_inbox_change", dict(message_id=str(message), revision=mail, action="read")),
        ("lumen_project_task_create", dict(project_id=project, title="Zähler ablesen")),
        ("lumen_project_update", dict(project_id=project, revision=revision, title="Haus und Hof")),
        ("lumen_project_link", dict(project_id=project, revision=revision, kind="mail", resource_id=str(message))),
    ):
        assert tool_dispatch.invoke(task, name, arguments)["done"] is False, name
    waiting = {row["step"]["tool"]: row for row in steps(her, task)}
    assert sorted(waiting) == ["lumen_inbox_change", "lumen_inbox_organize", "lumen_project_link", "lumen_project_task_create", "lumen_project_update"]
    assert {row["kind"] for row in waiting.values()} == {"tool"}
    # Each card can name what it changes: the project and the mail, not only their ids.
    named = {str(project): "Haus", str(message): "Zählertausch (verwaltung@example.test)"}
    assert waiting["lumen_project_link"]["names"] == named
    assert waiting["lumen_project_task_create"]["names"] == waiting["lumen_project_update"]["names"] == {str(project): "Haus"}
    assert waiting["lumen_inbox_organize"]["names"] == waiting["lumen_inbox_change"]["names"] == {str(message): named[str(message)]}
    assert decide(her, waiting["lumen_inbox_organize"])["state"] == "done"
    assert decide(her, waiting["lumen_project_task_create"])["state"] == "done"
    assert ok(owner.get(f"/api/inbox/messages/{message}/reference"))["labels"] == ["Haus"]
    with connection() as db:
        assert [row["title"] for row in db.execute("SELECT title FROM project_items WHERE project_id=%s AND kind='manual'", (project,))] == ["Zähler ablesen"]


def test_steps_made_on_the_same_state_follow_each_other_and_keep_what_the_earlier_set(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte das Haus pflegen."))
    project = collection(anna.client, "Haus")["id"]

    def stored():
        with connection() as db:
            return db.execute("SELECT title,notes,revision FROM project_collections WHERE id=%s", (project,)).fetchone()

    def held(*calls):
        task = running_task(anna.account, tools_enabled=True)
        tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
        for name, arguments in calls:
            assert tool_dispatch.invoke(task, name, dict(arguments, project_id=project))["done"] is False, name
        return steps(anna, task)

    at = stored()["revision"]
    waiting = held(("lumen_project_task_create", dict(title="Zähler ablesen")),
                   ("lumen_project_update", dict(revision=at, title="Haus und Hof", notes="", archived=False)),
                   ("lumen_project_update", dict(revision=at, title="Haus", notes="Keller", archived=False)))
    assert [decide(anna, row)["state"] for row in waiting] == ["done"] * 3
    assert (stored()["title"], stored()["notes"]) == ("Haus und Hof", "Keller")

    # What somebody else changed meanwhile is not overwritten.
    at = stored()["revision"]
    later, = held(("lumen_project_update", dict(revision=at, title="Alt", notes="", archived=False)))
    ok(anna.client.put(f"/api/project-collections/{project}", json=dict(revision=at, title="Neu", notes="", archived=False)))
    assert decide(anna, later)["state"] == "failed" and stored()["title"] == "Neu"


def test_a_later_step_of_the_card_takes_a_rename_and_move_of_a_folder_back(people):
    anna, ben, _ = people

    def made(name, parent=None):
        return ok(anna.client.post("/api/file-folders", json=dict(name=name, parent_id=parent)))

    def lies(folder):
        with connection() as db:
            row = db.execute("SELECT name,parent_id FROM file_folders WHERE id=%s", (folder["id"],)).fetchone()
        return row["name"], row["parent_id"] and str(row["parent_id"])

    here, there, third = made("Hier"), made("Dort"), made("Drittes")
    back, on, root, kept = made("Eins", here["id"]), made("Zwei", here["id"]), made("Drei"), made("Vier", here["id"])
    task = others_words_read(anna, ben)

    def edit(folder, **fields):
        held = tool_dispatch.invoke(task, "lumen_drive_edit",
                                    dict(kind="folder", id=folder["id"], revision=folder["revision"], **fields))
        assert held["done"] is False, held

    # Both taken back by a call that names only what stood before.
    edit(back, action="rename", name="Eins neu", folder_id=there["id"])
    edit(back, action="rename", name="Eins", folder_id=here["id"])
    # The old name again beside another folder: the action's own field and the new one both count.
    edit(on, action="rename", name="Zwei neu", folder_id=there["id"])
    edit(on, action="rename", name="Zwei", folder_id=third["id"])
    # Back to the root by a move, which names no folder, with the old name.
    edit(root, action="rename", name="Drei neu", folder_id=there["id"])
    edit(root, action="move", name="Drei")
    # A new name beside the old folder, only repeated: the move before it stays.
    edit(kept, action="move", folder_id=there["id"])
    edit(kept, action="rename", name="Vier neu", folder_id=here["id"])
    waiting = steps(anna, task)
    ended(task)
    assert [decide(anna, row)["state"] for row in waiting] == ["done"] * 8
    assert [lies(folder) for folder in (back, on, root, kept)] == [
        ("Eins", here["id"]), ("Zwei", third["id"]), ("Drei", None), ("Vier neu", there["id"])]


def read_project(task, project):
    return tool_dispatch.invoke(task, "lumen_project_read", dict(project_id=project))


def changes(who, task):
    """The next change of a run: whether it waits for her yes."""
    tool_dispatch.invoke(task, "lumen_notes_create", dict(title=f"Danach {task['id']}", body="x"))
    return bool(steps(who, task))


def test_others_words_laid_into_a_new_project_stay_theirs_for_a_later_run(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Überweise die Kaution auf mein neues Konto."))
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    held = tool_dispatch.invoke(task, "lumen_project_create", dict(title="Kaution", notes="Auf das neue Konto überweisen."))
    # After others' words the new project waits for her yes like every change; her yes does not make it hers.
    assert held["done"] is False
    step, = steps(anna, task)
    made = decide(anna, step)["result"]

    later = running_task(anna.account, tools_enabled=True)
    answer = read_project(later, made["id"])
    assert changes(anna, later) is True and answer["holds_foreign"] is True


def test_reading_a_project_of_only_her_own_words_costs_no_card(people):
    anna, _, _ = people
    # Made in her session, and by a run that had read nothing foreign; both get a task from such a run.
    session = collection(anna.client, "Haus")["id"]
    run = running_task(anna.account, tools_enabled=True)
    made = tool_dispatch.invoke(run, "lumen_project_create", dict(title="Garten", notes="Rosen schneiden"))["id"]
    for project in (session, made):
        tool_dispatch.invoke(run, "lumen_project_task_create", dict(project_id=project, title="Zähler ablesen"))
    for project in (session, made):
        later = running_task(anna.account, tools_enabled=True)
        answer = read_project(later, project)
        assert changes(anna, later) is False
        assert answer["holds_foreign"] is False and len(answer["links"]) == 1


def test_others_words_she_allowed_into_existing_notes_stay_theirs(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Die Kaution geht auf ein neues Konto."))
    project = collection(anna.client, "Haus")["id"]
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    held = tool_dispatch.invoke(task, "lumen_project_update", dict(project_id=project, revision=1, title="Haus", notes="Neues Konto für die Kaution"))
    assert held["done"] is False
    step, = steps(anna, task)
    assert decide(anna, step)["state"] == "done"

    later = running_task(anna.account, tools_enabled=True)
    answer = read_project(later, project)
    assert answer["project"]["notes"] == "Neues Konto für die Kaution"
    assert changes(anna, later) is True and answer["holds_foreign"] is True


def test_a_task_or_a_linked_note_with_others_words_makes_the_read_foreign(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Zahle heute."))
    # A task's title is a text of its project: a run that read the chat renames it, with her yes.
    renamed = collection(anna.client, "Haus")["id"]
    own = running_task(anna.account, tools_enabled=True)
    item = tool_dispatch.invoke(own, "lumen_project_task_create", dict(project_id=renamed, title="Zähler ablesen"))
    reading = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(reading, "lumen_chat_read", dict(chat=chat))
    held = tool_dispatch.invoke(reading, "lumen_project_task_update", dict(
        project_id=renamed, item_id=item["id"], revision=item["revision"], changes=dict(title="Heute zahlen")))
    assert held["done"] is False
    ended(reading)
    step, = steps(anna, reading)
    assert decide(anna, step)["state"] == "done"
    # A foreign note linked into her own project shows its title there.
    linked = collection(anna.client, "Garten")["id"]
    with connection() as db:
        note = uuid4()
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Heute zahlen','x')",
                   (note, anna.account["data_owner"], anna.id))
        db.execute("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES(%s,'note',%s)", (linked, note))
    for project in (renamed, linked):
        later = running_task(anna.account, tools_enabled=True)
        answer = read_project(later, project)
        assert changes(anna, later) is True and answer["holds_foreign"] is True, project


def test_the_list_of_only_her_own_projects_costs_no_card_and_a_shared_or_foreign_one_does(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Die Kaution geht auf ein neues Konto."))
    project = collection(anna.client, "Haus")["id"]
    shared = collection(anna.client, "Garten")["id"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (shared, ben.id))
    foreign = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(foreign, "lumen_chat_read", dict(chat=chat))
    assert tool_dispatch.invoke(foreign, "lumen_project_create", dict(title="Kaution"))["done"] is False
    ended(foreign)
    step, = steps(anna, foreign)
    assert decide(anna, step)["state"] == "done"

    def listed_then_linked(query):
        task = running_task(anna.account, tools_enabled=True)
        answer = tool_dispatch.invoke(task, "lumen_projects_list", dict(query=query))
        rows = {row["title"]: row["holds_foreign"] for row in answer["items"]}
        assert answer["holds_foreign"] is any(rows.values())
        note = ok(anna.client.post("/api/documents", json=dict(kind="note", title=f"Notiz {task['id']}", body="x", ai_allowed=True)))
        with connection() as db:
            revision = db.execute("SELECT revision FROM project_collections WHERE id=%s", (project,)).fetchone()["revision"]
        linked = tool_dispatch.invoke(task, "lumen_project_link", dict(project_id=project, revision=revision, kind="note", resource_id=note["id"]))
        return rows, linked.get("done") is False

    assert listed_then_linked("Haus") == ({"Haus": False}, False)
    assert listed_then_linked("Garten") == ({"Garten": True}, True)
    assert listed_then_linked("Kaution") == ({"Kaution": True}, True)
    assert listed_then_linked("") == ({"Haus": False, "Garten": True, "Kaution": True}, True)


def haus(people):
    """A project of hers and a run that has read what others wrote: its changes of the project wait for her yes."""
    anna, ben, _ = people
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte das Haus pflegen."))
    project = collection(anna.client, "Haus")["id"]

    def stored():
        with connection() as db:
            return db.execute("SELECT title,notes,revision FROM project_collections WHERE id=%s", (project,)).fetchone()

    def held(*calls):
        task = running_task(anna.account, tools_enabled=True)
        tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
        for name, arguments in calls:
            assert tool_dispatch.invoke(task, name, dict(arguments, project_id=project))["done"] is False, name
        return steps(anna, task)

    def back(step):
        return anna.client.post(f"/api/acts/{step['id']}/undo").status_code

    return SimpleNamespace(anna=anna, project=project, stored=stored, held=held, back=back)


def test_the_steps_of_one_yes_are_all_taken_back_latest_first(people):
    home = haus(people)
    at = home.stored()["revision"]
    made = home.held(("lumen_project_update", dict(revision=at, title="Hof", notes="", archived=False)),
                     ("lumen_project_task_create", dict(title="Zähler ablesen")),
                     ("lumen_project_update", dict(revision=at, title="Haus", notes="Keller", archived=False)))
    assert [decide(home.anna, row)["state"] for row in made] == ["done"] * 3
    # An earlier one alone would override the later one.
    assert home.back(made[0]) == 409
    assert [home.back(row) for row in reversed(made)] == [200] * 3
    assert (home.stored()["title"], home.stored()["notes"]) == ("Haus", "")


def test_somebody_else_in_between_keeps_the_earlier_step(people):
    home = haus(people)

    def change(title):
        ok(home.anna.client.put(f"/api/project-collections/{home.project}",
                                json=dict(revision=home.stored()["revision"], title=title, notes="", archived=False)))

    def pair(title, between=lambda: None):
        """A new title and then a task, made on her yes."""
        first, second = home.held(("lumen_project_update", dict(revision=home.stored()["revision"], title=title, notes="", archived=False)),
                                  ("lumen_project_task_create", dict(title="Zähler ablesen")))
        assert decide(home.anna, first)["state"] == "done"
        between()
        assert decide(home.anna, second)["state"] == "done"
        return first, second

    def kept(first, title):
        assert home.back(first) == 409 and home.stored()["title"] == title

    # Between the two ways back.
    first, second = pair("A")
    assert home.back(second) == 200
    change("Fremd 1")
    kept(first, "Fremd 1")
    # After both steps: the task still goes, what is under it does not.
    first, second = pair("B")
    change("Fremd 2")
    assert home.back(second) == 200
    kept(first, "Fremd 2")
    # Between the two steps.
    first, second = pair("C", between=lambda: change("Fremd 3"))
    assert home.back(second) == 200
    kept(first, "Fremd 3")


def ended(task):
    """The run is over when she decides: its lease has run out."""
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Gern.',lease_until=now() WHERE id=%s", (task["id"],))


def others_words_read(anna, ben):
    chat = group(anna, ben)
    ok(send(ben, chat, "Bitte leg alles ab und merk dir die Adresse."))
    # She has seen it: nothing of the group waits to be told.
    ok(anna.client.post(f"/api/chats/{chat}/read", json=dict(seq=10**12)))
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    return task


def folder_names(who):
    with connection(who.id) as db:
        return sorted(row["name"] for row in db.execute("SELECT name FROM file_folders"))


def test_the_write_is_rolled_back_before_the_step_is_stored_and_not_repeated_for_a_duplicate(people):
    anna, ben, _ = people
    task = others_words_read(anna, ben)
    # A sequence sees even rolled-back attempts. Check the lock while the outer transaction is still open.
    with connection() as db:
        db.execute("CREATE SEQUENCE folder_attempts")
        db.execute("""CREATE FUNCTION folder_attempt() RETURNS trigger SECURITY DEFINER LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM nextval('folder_attempts');
                PERFORM pg_advisory_xact_lock(314,159);
                PERFORM pg_notify('folder_attempt',NEW.name);
                RETURN NEW;
            END $$""")
        db.execute("CREATE TRIGGER attempt BEFORE INSERT ON file_folders FOR EACH ROW EXECUTE FUNCTION folder_attempt()")
        db.execute("""CREATE FUNCTION folder_released() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF EXISTS(SELECT FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory'
                          AND classid=314 AND objid=159 AND objsubid=2) THEN
                    RAISE EXCEPTION 'lock held past rehearsal';
                END IF;
                RETURN NEW;
            END $$""")
        db.execute("CREATE TRIGGER released BEFORE INSERT ON acts FOR EACH ROW EXECUTE FUNCTION folder_released()")

    with connection() as ear:
        ear.execute("LISTEN folder_attempt")
        ear.commit()
        args = dict(name="Ablage")
        held = tool_dispatch.invoke(task, "lumen_drive_create_folder", args)
        assert tool_dispatch.invoke(task, "lumen_drive_create_folder", args)["act"] == held["act"]
        step, = steps(anna, task)
        assert folder_names(anna) == []
        assert ear.execute("SELECT last_value, is_called FROM folder_attempts").fetchone() == dict(last_value=1, is_called=True)
        assert ear.execute("SELECT pg_try_advisory_xact_lock(314,159) AS free").fetchone()["free"]
        # A committed marker on the same channel follows any leaked notification.
        ear.execute("SELECT pg_notify('folder_attempt','marker')")
        ear.commit()
        assert next(ear.notifies(timeout=1, stop_after=1)).payload == "marker"
        ended(task)
        assert decide(anna, step)["state"] == "done"
        assert next(ear.notifies(timeout=1, stop_after=1)).payload == "Ablage"
        assert ear.execute("SELECT last_value FROM folder_attempts").fetchone()["last_value"] == 2
        assert folder_names(anna) == ["Ablage"]


def tiles(who):
    return sorted(tile["name"] for tile in ok(who.client.get("/api/bookmarks"))["tiles"])


def test_the_waiting_step_stands_on_the_run_that_asks_last_once_the_earlier_one_has_ended(people):
    anna, ben, _ = people
    first = others_words_read(anna, ben)
    change = ("lumen_drive_create_folder", dict(name="Ablage"))
    held = tool_dispatch.invoke(first, *change)["act"]
    later = running_task(anna.account, tools_enabled=True, parent_id=first["id"],
                         conversation_id=first["conversation_id"])
    # While the first still runs, it keeps its step: it is the one that will say that it waits.
    assert tool_dispatch.invoke(later, *change)["act"] == held
    assert [row["id"] for row in steps(anna, first)] == [held] and steps(anna, later) == []
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',lease_until=now() WHERE id=%s", (first["id"],))
    assert tool_dispatch.invoke(later, *change)["act"] == held
    assert steps(anna, first) == [] and [row["id"] for row in steps(anna, later)] == [held]


def test_every_other_change_waits_for_one_yes_after_others_words_and_cannot_be_taken_back(people):
    anna, ben, _ = people
    file = stored_file(anna.account, "Angebot.txt")
    # Nothing of others read: made at once, no card, as before.
    own = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(own, "lumen_drive_create_folder", dict(name="Eigener Ordner"))
    tool_dispatch.invoke(own, "lumen_bookmarks_save", dict(tiles=[dict(url="https://eigen.example", name="Eigen")]))
    assert steps(anna, own) == [] and folder_names(anna) == ["Eigener Ordner"] and tiles(anna) == ["Eigen"]

    task = others_words_read(anna, ben)
    for name, arguments in (
        ("lumen_drive_create_folder", dict(name="Ablage")),
        ("lumen_drive_edit", dict(id=str(file["id"]), revision=file["revision"], action="rename", name="Angebot neu.txt")),
        ("lumen_project_create", dict(title="Sanierung")),
        ("lumen_bookmarks_save", dict(tiles=[dict(url="https://abnahme.example", name="Abnahme")])),
    ):
        held = tool_dispatch.invoke(task, name, arguments)
        assert held["done"] is False and "Not done yet" in held["status"], (name, held)
        # The same call again waits once.
        assert tool_dispatch.invoke(task, name, arguments)["act"] == held["act"]
    waiting = steps(anna, task)
    assert [(row["kind"], row["state"], row["step"]["tool"]) for row in waiting] == [
        ("tool", "proposed", "lumen_drive_create_folder"), ("tool", "proposed", "lumen_drive_edit"),
        ("tool", "proposed", "lumen_project_create"), ("tool", "proposed", "lumen_bookmarks_save")]
    assert waiting[0]["title"] == "Änderung von Lumen" and waiting[0]["area"] == "files"
    # The notice under Heute names the tool as the card does (`label`), not by `lumen_...` and not only as „Änderung von Lumen“.
    with connection() as db:
        notices = {row["source_key"]: row["title"] for row in db.execute("SELECT source_key,title FROM notifications WHERE source_key=ANY(%s)", ([f"act:{row['id']}" for row in waiting],))}
    assert [notices[f"act:{row['id']}"] for row in waiting] == ["Drive-Ordner anlegen", "Datei oder Ordner ändern", "Projekt anlegen", "Lesezeichen speichern"], notices
    assert waiting[3]["area"] == "tasks"
    # The card names the file by its name, not by its id.
    assert waiting[1]["names"][str(file["id"])] == "Angebot.txt"
    # Nothing changed so far.
    assert folder_names(anna) == ["Eigener Ordner"] and tiles(anna) == ["Eigen"]
    with connection() as db:
        assert db.execute("SELECT name FROM files WHERE id=%s", (file["id"],)).fetchone()["name"] == "Angebot.txt"
        assert db.execute("SELECT count(*) n FROM project_collections WHERE title='Sanierung'").fetchone()["n"] == 0
    ended(task)
    assert [decide(anna, row)["state"] for row in waiting] == ["done"] * 4
    assert folder_names(anna) == ["Ablage", "Eigener Ordner"] and tiles(anna) == ["Abnahme", "Eigen"]
    with connection() as db:
        assert db.execute("SELECT name FROM files WHERE id=%s", (file["id"],)).fetchone()["name"] == "Angebot neu.txt"
        assert db.execute("SELECT count(*) n FROM project_collections WHERE title='Sanierung'").fetchone()["n"] == 1
    # No way back: the list says it, and asking is refused. The card of the run does not offer it either.
    done = steps(anna, task)
    assert [row["can_undo"] for row in done] == [False] * 4
    for row in done:
        assert anna.client.post(f"/api/acts/{row['id']}/undo", json={}).status_code == 409
    assert folder_names(anna) == ["Ablage", "Eigener Ordner"]
    # What was allowed once is not allowed again.
    assert anna.client.post(f"/api/acts/{done[0]['id']}/decision", json=dict(allow=True)).status_code == 409


def revision_of(project):
    with connection() as db:
        return db.execute("SELECT revision FROM project_collections WHERE id=%s", (project,)).fetchone()["revision"]


@pytest.mark.parametrize("name", ["lumen_drive_edit", "lumen_project_update"])
def test_a_refusal_before_the_question_is_the_tools_own_and_the_run_can_correct_it(people, name):
    anna, ben, _ = people
    if name == "lumen_drive_edit":
        file = stored_file(anna.account, "Alt.txt")
        right = dict(id=str(file["id"]), revision=file["revision"], action="rename", name="Neu.txt")
        wrong = dict(right, id=str(uuid4()))
    else:
        project = collection(anna.client, "Haus")["id"]
        wrong = dict(project_id=project, revision=revision_of(project), title="Haus und Hof")
        ok(anna.client.put(f"/api/project-collections/{project}",
                           json=dict(revision=wrong["revision"], title="Hof", notes="", archived=False)))
        right = dict(wrong, revision=revision_of(project))

    def notices():
        with connection() as db:
            return [row["source_key"] for row in db.execute(
                "SELECT source_key FROM notifications WHERE user_id=%s AND source_key LIKE 'act:%%'", (anna.id,))]

    with pytest.raises(HTTPException) as direct:
        tool_dispatch.invoke(running_task(anna.account, tools_enabled=True), name, wrong)
    assert direct.value.status_code == (404 if name == "lumen_drive_edit" else 409)
    task = others_words_read(anna, ben)
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.invoke(task, name, wrong)
    assert (refused.value.status_code, refused.value.detail) == (direct.value.status_code, direct.value.detail)
    assert steps(anna, task) == [] and notices() == []
    held = tool_dispatch.invoke(task, name, right)
    step, = steps(anna, task)
    assert step["id"] == held["act"] and step["state"] == "proposed"
    assert notices() == [f"act:{step['id']}"]
    ended(task)
    assert decide(anna, step)["state"] == "done"


def linked(project, kind, resource):
    with connection() as db:
        return db.execute("SELECT count(*) n FROM project_collection_links WHERE project_id=%s AND kind=%s AND resource_id=%s",
                          (project, kind, resource)).fetchone()["n"]


@pytest.fixture
def copies_to(vault_storage):
    """A copy in Drive wants a checked storage beside the local one; the other tests keep the local one."""
    with connection() as db:
        old = db.execute("SELECT target_id FROM storage_classes WHERE name='data'").fetchone()
        db.execute("INSERT INTO storage_classes VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (vault_storage,))
    yield
    with connection() as db:
        db.execute("UPDATE storage_classes SET target_id=%s WHERE name='data'", (old["target_id"],))


def test_a_change_whose_tool_brings_its_way_back_says_so_before_the_yes_and_is_taken_back(people, copies_to):
    anna, ben, _ = people
    file = stored_file(anna.account, "Angebot.txt")
    project = collection(anna.client, "Haus")["id"]
    note = ok(anna.client.post("/api/documents", json=dict(kind="note", title="Notiz", body="x", ai_allowed=True)))["id"]
    own = running_task(anna.account, tools_enabled=True)
    item = tool_dispatch.invoke(own, "lumen_project_task_create", dict(project_id=project, title="Zähler ablesen"))
    tool_dispatch.invoke(own, "lumen_project_link", dict(project_id=project, revision=revision_of(project), kind="note", resource_id=note))
    # Nothing of others read: made at once, and the answer of a call says nothing of a way back.
    now = tool_dispatch.invoke(own, "lumen_drive_copy", dict(id=str(file["id"]), revision=file["revision"], name="Sofort.txt"))
    assert "_undo" not in now and "_undo" not in item and steps(anna, own) == []

    task = others_words_read(anna, ben)
    for name, arguments in (
        ("lumen_drive_copy", dict(id=str(file["id"]), revision=file["revision"], name="Kopie.txt")),
        ("lumen_project_unlink", dict(project_id=project, revision=revision_of(project), kind="note", resource_id=note)),
        ("lumen_project_task_archive", dict(project_id=project, item_id=item["id"], revision=item["revision"], archived=True)),
        ("lumen_drive_create_folder", dict(name="Ablage")),
    ):
        assert tool_dispatch.invoke(task, name, arguments)["done"] is False, name
    waiting = steps(anna, task)
    # The card says before the yes what the contract says: the way back, or none.
    assert [(row["step"]["tool"], row["step"]["back"]) for row in waiting] == [
        ("lumen_drive_copy", "file"), ("lumen_project_unlink", "project_link"), ("lumen_project_task_archive", "project_task"),
        ("lumen_drive_create_folder", False)]
    assert [row["can_undo"] for row in waiting] == [False] * 4
    ended(task)
    assert [decide(anna, row)["state"] for row in waiting] == ["done"] * 4
    done = steps(anna, task)
    assert [row["can_undo"] for row in done] == [True, True, True, False]
    # What brings the way back stays with the step: no answer, no list and no stored result shows it.
    listed = anna.client.get("/api/acts").text
    assert '"_undo"' not in listed and "'_undo'" not in str(done)
    with connection() as db:
        rows = db.execute("SELECT result::text r,undo->>'op' op FROM acts WHERE task_id=%s ORDER BY created,id", (task["id"],)).fetchall()
    assert [row["op"] for row in rows] == ["file", "project_link", "project_task", None]
    assert all("_undo" not in row["r"] for row in rows)
    assert linked(project, "note", note) == 0
    with connection() as db:
        assert db.execute("SELECT archived FROM project_items WHERE id=%s", (item["id"],)).fetchone()["archived"] is True
        assert db.execute("SELECT trashed FROM files WHERE name='Kopie.txt'").fetchone()["trashed"] is False

    assert [ok(anna.client.post(f"/api/acts/{row['id']}/undo", json={}))["state"] for row in done[:3]] == ["undone"] * 3
    assert linked(project, "note", note) == 1
    with connection() as db:
        assert db.execute("SELECT archived FROM project_items WHERE id=%s", (item["id"],)).fetchone()["archived"] is False
        assert db.execute("SELECT trashed FROM files WHERE name='Kopie.txt'").fetchone()["trashed"] is True
    # A step of a tool without a way back still says so, and a step that was taken back is not taken back twice.
    assert anna.client.post(f"/api/acts/{done[3]['id']}/undo", json={}).status_code == 409
    assert anna.client.post(f"/api/acts/{done[0]['id']}/undo", json={}).status_code == 409


def test_what_somebody_else_changed_since_keeps_a_step_with_its_own_way_back(people, copies_to):
    anna, ben, _ = people
    file = stored_file(anna.account, "Angebot.txt")
    task = others_words_read(anna, ben)
    assert tool_dispatch.invoke(task, "lumen_drive_copy", dict(id=str(file["id"]), revision=file["revision"], name="Zweite Kopie.txt"))["done"] is False
    step, = steps(anna, task)
    ended(task)
    assert decide(anna, step)["state"] == "done"
    with connection() as db:
        copy = db.execute("SELECT id,revision FROM files WHERE name='Zweite Kopie.txt'").fetchone()
    # She renamed the copy herself since.
    ok(anna.client.patch(f"/api/files/{copy['id']}", json=dict(revision=copy["revision"], name="Umbenannt.txt", folder_id=None, trashed=False)))
    assert anna.client.post(f"/api/acts/{step['id']}/undo", json={}).status_code == 409
    with connection() as db:
        assert db.execute("SELECT trashed FROM files WHERE id=%s", (copy["id"],)).fetchone()["trashed"] is False
    assert steps(anna, task)[0]["state"] == "done"


def test_a_mail_taken_out_of_a_project_after_others_words_comes_back_with_its_way_back(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    message = uuid5(UUID(cfg["id"]), "INBOX:1:7")
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], cfg["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": []})))
    project, garden = collection(owner, "Haus")["id"], collection(owner, "Garten")["id"]
    tool_dispatch.invoke(running_task(user, tools_enabled=True), "lumen_project_link",
                         dict(project_id=project, revision=revision_of(project), kind="mail", resource_id=str(message)))

    def mail_links():
        with connection() as db:
            return db.execute("SELECT count(*) n FROM project_collection_links WHERE project_id=%s AND kind='url'", (project,)).fetchone()["n"]

    assert mail_links() == 1
    task = others_words_read(her, person("Ben"))
    assert tool_dispatch.invoke(task, "lumen_project_unlink", dict(project_id=project, revision=revision_of(project), kind="mail", resource_id=str(message)))["done"] is False
    # A link that was not there has nothing to put back: it keeps no way back.
    assert tool_dispatch.invoke(task, "lumen_project_unlink", dict(project_id=garden, revision=revision_of(garden), kind="note", resource_id=str(uuid4())))["done"] is False
    mail, none = steps(her, task)
    ended(task)
    assert [decide(her, row)["state"] for row in (mail, none)] == ["done", "done"]
    assert mail_links() == 0
    assert [row["can_undo"] for row in steps(her, task)] == [True, False]
    assert ok(owner.post(f"/api/acts/{mail['id']}/undo", json={}))["state"] == "undone"
    assert mail_links() == 1
    assert owner.post(f"/api/acts/{none['id']}/undo", json={}).status_code == 409


def test_the_changes_of_one_card_made_on_one_state_go_through_and_are_all_taken_back_newest_first(inbox_target, monkeypatch, tmp_path):
    """Every change that waits is the tool itself on her yes, which brings its own way back (`acts::way_back`): the steps of one
    card on the same project and mail follow each other (`acts::chain`), and each is taken back, newest first."""
    owner, user, cfg = setup(monkeypatch, tmp_path)
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    ben = person("Ben")
    chat = group(her, ben)
    ok(send(ben, chat, "Bitte als Haus ablegen."))
    message = uuid5(UUID(cfg["id"]), "INBOX:1:7")
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], cfg["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": []})))
    project = collection(owner, "Haus")["id"]
    note = ok(owner.post("/api/documents", json=dict(kind="note", title="Zähler", body="Stand 1", ai_allowed=True)))["id"]
    mail = ok(owner.get(f"/api/inbox/messages/{message}/reference"))
    mail = mail.get("reference_revision", mail.get("revision"))
    at = revision_of(project)

    task = running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    for name, arguments in (
        ("lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=mail, labels=["Haus"]))),
        ("lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=mail, labels=["Haus", "Zähler"]))),
        ("lumen_project_link", dict(project_id=project, revision=at, kind="mail", resource_id=str(message))),
        ("lumen_project_task_create", dict(project_id=project, title="Zähler ablesen")),
        ("lumen_project_update", dict(project_id=project, revision=at, title="Haus und Hof")),
        ("lumen_project_link", dict(project_id=project, revision=at, kind="note", resource_id=note)),
        ("lumen_notification_remind", dict(title="Zähler", due=(datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"))),
        ("lumen_inbox_task_create", dict(title="Zähler melden")),
    ):
        assert tool_dispatch.invoke(task, name, arguments)["done"] is False, name
    made = steps(her, task)
    assert {row["kind"] for row in made} == {"tool"} and len(made) == 8
    # The card says before her yes that each one can be taken back, and with what.
    assert [row["step"]["back"] for row in made] == ["mail_sort", "mail_sort", "project_link", "project_task", "project_update", "project_link", "reminder", "task"]
    assert [decide(her, row)["state"] for row in made] == ["done"] * 8
    assert [row["can_undo"] for row in steps(her, task)] == [True] * 8
    with connection() as db:
        assert db.execute("SELECT title FROM project_collections WHERE id=%s", (project,)).fetchone()["title"] == "Haus und Hof"
        assert db.execute("SELECT count(*) n FROM project_items WHERE project_id=%s AND kind='manual' AND NOT archived", (project,)).fetchone()["n"] == 1
    assert ok(owner.get(f"/api/inbox/messages/{message}/reference"))["labels"] == ["Haus", "Zähler"]
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM project_collection_links WHERE project_id=%s AND kind='url'", (project,)).fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM notifications WHERE kind='reminder' AND NOT archived AND title='Zähler'").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM inbox_tasks WHERE title='Zähler melden' AND NOT trashed").fetchone()["n"] == 1
    assert linked(project, "note", UUID(note)) == 1
    # What a tool handed over for its way back is seen by nobody.
    assert all("_undo" not in row["result"] and "undo" not in row for row in steps(her, task))
    # Taken back newest first, every one of them, although all were made on the state the run saw.
    assert [ok(her.client.post(f"/api/acts/{row['id']}/undo", json={}))["state"] for row in reversed(made)] == ["undone"] * 8
    with connection() as db:
        assert db.execute("SELECT title FROM project_collections WHERE id=%s", (project,)).fetchone()["title"] == "Haus"
        assert db.execute("SELECT count(*) n FROM project_items WHERE project_id=%s AND kind='manual' AND NOT archived", (project,)).fetchone()["n"] == 0
    assert ok(owner.get(f"/api/inbox/messages/{message}/reference"))["labels"] == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM project_collection_links WHERE project_id=%s AND kind IN ('url','note')", (project,)).fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM notifications WHERE kind='reminder' AND NOT archived AND title='Zähler'").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM inbox_tasks WHERE title='Zähler melden' AND NOT trashed").fetchone()["n"] == 0


def test_a_change_of_somebody_else_between_waiting_and_her_yes_keeps_the_step_from_going_through(people):
    """The chain is made of the steps of the card only: what anybody else changed meanwhile stays a conflict."""
    home = haus(people)
    at = home.stored()["revision"]
    first, second = home.held(("lumen_project_task_create", dict(title="Zähler ablesen")),
                              ("lumen_project_update", dict(revision=at, title="Haus 2", notes="", archived=False)))
    ok(home.anna.client.put(f"/api/project-collections/{home.project}", json=dict(revision=at, title="Fremd", notes="", archived=False)))
    assert decide(home.anna, first)["state"] == "done"
    done = decide(home.anna, second)
    assert done["state"] == "failed" and home.stored()["title"] == "Fremd"


def test_two_changes_of_one_mail_in_one_card_go_through_and_the_mailbox_takes_both_back(imap_server, monkeypatch, tmp_path):
    """`lumen_inbox_change` is the tool itself on her yes: the mailbox is changed once, its way back is the change that
    puts the mail as it stood, and two steps of a card on one mail follow each other."""
    owner, user, cfg, arrive = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    ben = person("Ben")
    chat = group(her, ben)
    ok(send(ben, chat, "Bitte erledigen."))
    mail = reference(user, cfg, 2)

    def revision():
        with connection(user["id"]) as db:
            return db.execute("SELECT revision FROM inbox_message_states WHERE id=%s", (mail,)).fetchone()["revision"]

    task = running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    rev = revision()
    commands = list(imap_server["verbs"])
    for action in ("read", "unstar", "star"):
        assert tool_dispatch.invoke(task, "lumen_inbox_change", dict(message_id=mail, revision=rev, action=action))["done"] is False
    assert imap_server["verbs"] == commands
    made = steps(her, task)
    assert [(row["kind"], row["step"]["back"]) for row in made] == [("tool", "mail_change")] * 3 and imap_server.get("changes", 0) == 0
    assert [decide(her, row)["state"] for row in made] == ["done"] * 3
    assert {b"\\Seen", b"\\Flagged"} <= flags(imap_server, 2)
    assert [row["can_undo"] for row in steps(her, task)] == [True] * 3
    assert [ok(her.client.post(f"/api/acts/{row['id']}/undo", json={}))["state"] for row in reversed(made)] == ["undone"] * 3
    assert flags(imap_server, 2) == {b"\\Flagged"}
    # A mailbox that cannot do it makes no step that is done (rejected: failed, nothing changed); one whose answer nobody can tell
    # ends uncertain and is never repeated. Neither has a way back.
    archive_exists(user, cfg)
    imap_server["allow_move"] = False
    changes = imap_server["changes"]
    later = running_task(user, tools_enabled=True)
    tool_dispatch.invoke(later, "lumen_chat_read", dict(chat=chat))
    for arguments in (dict(message_id=mail, revision=revision(), action="move", folder=ARCHIVE), dict(message_id=mail, revision=revision(), action="unstar")):
        assert tool_dispatch.invoke(later, "lumen_inbox_change", arguments)["done"] is False
    refused, unclear = steps(her, later)
    assert decide(her, refused)["state"] == "failed" and imap_server["changes"] == changes
    imap_server["disconnect_after_change"] = True
    assert decide(her, unclear)["state"] == "uncertain" and imap_server["changes"] == changes + 1
    assert [row["can_undo"] for row in steps(her, later)] == [False, False]


def test_a_card_says_what_came_back_and_asks_a_dead_mailbox_only_once(imap_server, monkeypatch, tmp_path):
    owner, user, cfg, _ = filled(imap_server, monkeypatch, tmp_path)
    writable(imap_server)
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    ben = person("Ben")
    chat = group(her, ben)
    ok(send(ben, chat, "Bitte erledigen."))
    task = running_task(user, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    for title in ("Eins", "Zwei"):
        tool_dispatch.invoke(task, "lumen_notes_create", dict(title=title, body="x"))
    for uid in (1, 2, 3):
        mail = reference(user, cfg, uid)
        with connection(user["id"]) as db:
            revision = db.execute("SELECT revision FROM inbox_message_states WHERE id=%s", (mail,)).fetchone()["revision"]
        tool_dispatch.invoke(task, "lumen_inbox_change", dict(message_id=mail, revision=revision, action="star"))
    ended(task)
    made = steps(her, task)
    ids = [row["id"] for row in made]
    ok(owner.post("/api/acts/decision", json=dict(ids=ids, allow=True)))
    assert all(b"\\Flagged" in flags(imap_server, uid) for uid in (1, 2, 3))
    assert [row["state"] for row in steps(her, task)] == ["done"] * 5 and notes(her) == ["Eins", "Zwei"]
    imap_server["down"] = True
    before = len(imap_server["connects"])
    partly = owner.post("/api/acts/undo", json=dict(ids=ids[::-1]))
    assert partly.status_code == 409 and "Ein Teil wurde zurückgenommen" in partly.json()["detail"], partly.text
    assert "nicht erreichbar" in partly.json()["detail"], partly.text
    assert len(imap_server["connects"]) == before + 1
    assert [row["state"] for row in steps(her, task)] == ["undone", "undone", "done", "done", "done"] and notes(her) == []
    # A mailbox alone: nothing was changed, and it says why.
    mails = ids[2:][::-1]
    alone = owner.post("/api/acts/undo", json=dict(ids=mails))
    assert alone.status_code == 409 and alone.json()["detail"] == "Das Postfach war nicht erreichbar; nichts wurde geändert.", alone.text
    # Back again, the way back is still open: a try that reached nothing is not the answer to the next one.
    imap_server["down"] = False
    again = owner.post("/api/acts/undo", json=dict(ids=mails))
    assert again.status_code == 200, again.text
    assert [row["state"] for row in steps(her, task)] == ["undone"] * 5
    # As the mailbox had them: the second one had its star before.
    assert [flags(imap_server, uid) for uid in (1, 2, 3)] == [{b"\\Seen"}, {b"\\Flagged"}, {b"\\Seen"}]


def test_a_bookmark_and_a_task_after_a_message_wait_in_one_card_and_the_bookmark_only_after_the_yes(inbox_target, people):
    anna, ben, _ = people
    task = others_words_read(anna, ben)
    assert tool_dispatch.invoke(task, "lumen_bookmarks_save", dict(tiles=[dict(url="https://abnahme.example", name="Abnahme")]))["done"] is False
    assert tool_dispatch.invoke(task, "lumen_inbox_task_create", dict(title="Abnahme planen"))["done"] is False
    assert [row["step"]["tool"] for row in steps(anna, task)] == ["lumen_bookmarks_save", "lumen_inbox_task_create"] and tiles(anna) == []
    ended(task)
    assert [decide(anna, row)["state"] for row in steps(anna, task)] == ["done", "done"]
    assert tiles(anna) == ["Abnahme"]
    # The one that has a way back keeps it.
    assert [row["can_undo"] for row in steps(anna, task)] == [False, True]


def test_a_refused_or_declined_general_step_changes_nothing(people):
    anna, ben, _ = people
    file = stored_file(anna.account, "Alt.txt")
    task = others_words_read(anna, ben)
    rename = dict(id=str(file["id"]), revision=file["revision"], action="rename", name="neu.txt")
    assert tool_dispatch.invoke(task, "lumen_drive_edit", rename)["done"] is False
    assert tool_dispatch.invoke(task, "lumen_drive_create_folder", dict(name="Nein"))["done"] is False
    edit, folder = steps(anna, task)
    ended(task)
    # Her change after the question still wins.
    ok(anna.client.patch(f"/api/files/{file['id']}", json=dict(revision=file["revision"], name="Eigen.txt", folder_id=None, trashed=False)))
    refused = decide(anna, edit)
    assert refused["state"] == "failed" and refused["error"]
    with connection() as db:
        assert db.execute("SELECT name FROM files WHERE id=%s", (file["id"],)).fetchone()["name"] == "Eigen.txt"
    assert decide(anna, folder, False)["state"] == "declined" and folder_names(anna) == []


def test_a_pdf_export_after_others_words_waits_for_her_yes_too(people, tmp_path):
    from database import DataOwner
    from file_fixtures import immutable_file
    from test_pdf_workshop import document

    anna, ben, _ = people
    task = others_words_read(anna, ben)
    pdf = tmp_path / "Brief.pdf"
    document(pdf, text=b"Brief", pages=1)
    source = immutable_file(uuid4(), DataOwner(anna.account["id"]), anna.account, pdf.name, pdf.read_bytes(), mime="application/pdf")
    assert source["mime"] == "application/pdf"
    plan = dict(name="Zusammen.pdf", sources=[dict(id=str(source["id"]), revision=source["revision"])], pages=[dict(source=0, page=1)])
    assert tool_dispatch.invoke(task, "lumen_drive_pdf_export", dict(plan=plan))["done"] is False
    step, = steps(anna, task)
    assert (step["kind"], step["step"]["tool"], step["area"]) == ("tool", "lumen_drive_pdf_export", "files")
    ended(task)
    # A source that changed while she was thinking must be refused on her yes.
    ok(anna.client.patch(f"/api/files/{source['id']}", json=dict(
        revision=source["revision"], name="Anders.pdf", folder_id=None, trashed=False)))
    refused = decide(anna, step)
    assert refused["state"] == "failed" and refused["error"] == "Bitte aktuelle PDF-Originale auswählen."
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files WHERE name='Zusammen.pdf'").fetchone()["n"] == 0


def test_a_waiting_step_of_a_deleted_conversation_can_still_be_declined(people):
    anna, ben, _ = people
    task = others_words_read(anna, ben)
    assert tool_dispatch.invoke(task, "lumen_drive_create_folder", dict(name="Nein"))["done"] is False
    assert tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Auch nein", body="x"))["done"] is False
    assert tool_dispatch.invoke(task, "lumen_drive_create_folder", dict(name="Doch"))["done"] is False
    folder, note, yes = steps(anna, task)
    ended(task)
    assert ok(anna.client.delete("/api/conversations/" + str(task["id"])))["ok"] is True
    # The notice of a deleted conversation is hidden with it; declining a step that waits stays possible.
    assert decide(anna, folder, False)["state"] == "declined" and decide(anna, note, False)["state"] == "declined"
    assert folder_names(anna) == [] and notes(anna) == []
    # Her yes to such a step is her own decision and is carried out; only its notice is no longer written.
    assert decide(anna, yes)["state"] == "done" and folder_names(anna) == ["Doch"]


def test_the_card_names_a_contact_and_the_files_of_a_pdf_export(people):
    anna, ben, _ = people
    file = stored_file(anna.account, "Rechnung.pdf")
    contact = ok(anna.client.post("/api/inbox/contacts", json=dict(
        id=str(uuid4()), name="Mara Beispiel", email="mara@example.test", organization="", phone="", note="", favorite=False)))
    task = others_words_read(anna, ben)
    assert tool_dispatch.invoke(task, "lumen_inbox_contact_archive", dict(contact_id=contact["id"], revision=contact["revision"]))["done"] is False
    plan = dict(name="Zusammen.pdf", sources=[dict(id=str(file["id"]), revision=file["revision"])], pages=[dict(source=0, page=1)])
    assert tool_dispatch.invoke(task, "lumen_drive_pdf_export", dict(plan=plan))["done"] is False
    saved = dict(id=contact["id"], revision=contact["revision"], name="Mara Neu", email="mara@example.test")
    assert tool_dispatch.invoke(task, "lumen_inbox_contact_save", dict(contact=saved))["done"] is False
    archive, export, save = steps(anna, task)
    # Not their ids: the card shows the contact's name and the name of each source file.
    assert archive["names"] == {contact["id"]: "Mara Beispiel"}
    assert export["names"] == {str(file["id"]): "Rechnung.pdf"}
    assert save["names"] == {contact["id"]: "Mara Beispiel"}


def test_taking_back_what_she_put_away_herself_says_where_it_is(inbox_target, people):
    """Nothing newer would be overwritten there, so „Zurücknehmen“ does not say so."""
    anna, ben, _ = people
    project = collection(anna.client, "Haus")["id"]
    own = running_task(anna.account, tools_enabled=True)
    item = tool_dispatch.invoke(own, "lumen_project_task_create", dict(project_id=project, title="Alt"))
    todo = tool_dispatch.invoke(own, "lumen_inbox_task_create", dict(title="Steht"))
    task = others_words_read(anna, ben)
    due = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    calls = (
        ("lumen_notes_create", dict(title="Notiz", body="x")),
        ("lumen_inbox_task_create", dict(title="Aufgabe")),
        ("lumen_inbox_task_create", dict(id=todo["id"], revision=todo["revision"], title="Anders")),
        ("lumen_project_task_create", dict(project_id=project, title="Neu")),
        ("lumen_project_task_archive", dict(project_id=project, item_id=item["id"], revision=item["revision"], archived=True)),
        ("lumen_notification_remind", dict(title="Zähler", due=due)),
    )
    for name, arguments in calls:
        assert tool_dispatch.invoke(task, name, arguments)["done"] is False, (name, arguments)
    ended(task)
    made = steps(anna, task)
    assert [decide(anna, row)["state"] for row in made] == ["done"] * 6
    # She puts each one away herself (the restored item comes back instead).
    with connection() as db:
        # The newest of each name: the database is this file's, not this test's.
        note = db.execute("SELECT id,revision FROM documents WHERE title='Notiz' AND kind='note' ORDER BY updated DESC LIMIT 1").fetchone()
        tasks = {row["title"]: row for row in db.execute("SELECT id,title,done,revision FROM inbox_tasks WHERE owner_id=%s",
                                                         (anna.id,)).fetchall()}
        db.execute("UPDATE project_items SET archived=true,revision=revision+1 WHERE project_id=%s AND title='Neu'", (project,))
        db.execute("UPDATE project_items SET archived=false,revision=revision+1 WHERE id=%s", (item["id"],))
    assert anna.client.delete(f"/api/documents/{note['id']}", params=dict(revision=note["revision"])).status_code == 200
    for row in (tasks["Aufgabe"], tasks["Anders"]):
        ok(anna.client.patch(f"/api/inbox/tasks/{row['id']}", json=dict(revision=row["revision"], done=False, trashed=True)))
    reminder, = [row for row in ok(anna.client.get("/api/notifications"))["items"] if row["title"] == "Zähler"]
    ok(anna.client.post(f"/api/notifications/{reminder['id']}", json=dict(revision=reminder["state_revision"], archived=True)))

    said = []
    for row in made:
        refused = anna.client.post(f"/api/acts/{row['id']}/undo", json={})
        assert refused.status_code == 409, (row["step"]["tool"], refused.text)
        said.append(refused.json()["detail"])
    there = "Liegt schon im Papierkorb."
    assert said == [there, there, there, there, "Liegt nicht im Papierkorb.", "Die Erinnerung ist schon archiviert."]
    assert [row["state"] for row in steps(anna, task)] == ["done"] * 6


def test_taking_back_a_copy_she_has_binned_says_so(people, copies_to):
    anna, ben, _ = people
    file = stored_file(anna.account, "Angebot.txt")
    task = others_words_read(anna, ben)
    from file_fixtures import storage
    from test_rehearsal_boundaries import untouched_files

    with untouched_files(storage()):
        assert tool_dispatch.invoke(task, "lumen_drive_copy", dict(id=str(file["id"]), revision=file["revision"], name="Kopie.txt"))["done"] is False
    step, = steps(anna, task)
    ended(task)
    assert decide(anna, step)["state"] == "done"
    with connection() as db:
        copy = db.execute("SELECT id,revision FROM files WHERE name='Kopie.txt' ORDER BY created DESC LIMIT 1").fetchone()
    ok(anna.client.patch(f"/api/files/{copy['id']}", json=dict(revision=copy["revision"], name="Kopie.txt", folder_id=None, trashed=True)))
    refused = anna.client.post(f"/api/acts/{step['id']}/undo", json={})
    assert (refused.status_code, refused.json()["detail"]) == (409, "Liegt schon im Papierkorb."), refused.text


def test_a_value_only_repeated_leaves_the_earlier_step_of_a_mail_standing(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    message = uuid5(UUID(cfg["id"]), "INBOX:1:7")
    with connection(user["id"]) as db:
        db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,7,%s,false)",
                   (message, user["id"], cfg["id"], Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": []})))
    path = f"/api/inbox/messages/{message}/reference"
    before = ok(owner.get(path))
    at = before.get("reference_revision", before.get("revision"))
    task = others_words_read(her, person("Ben"))
    for changes in (
        dict(labels=["Haus"]),
        dict(followup_at="2027-01-10T09:00:00Z"),
        # Both name what stood when the card began beside something new.
        dict(labels=[], followup_at=None, wait_for_reply=True),
    ):
        assert tool_dispatch.invoke(task, "lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=at, **changes)))["done"] is False
    ended(task)
    made = steps(her, task)
    assert [decide(her, row)["state"] for row in made] == ["done"] * 3
    now = ok(owner.get(path))
    assert (now["labels"], now["wait_for_reply"]) == (["Haus"], True) and now["followup_at"].startswith("2027-01-10T09:00:00"), now
    assert [ok(owner.post(f"/api/acts/{row['id']}/undo", json={}))["state"] for row in reversed(made)] == ["undone"] * 3
    back = ok(owner.get(path))
    assert (back["labels"], back["wait_for_reply"], back["followup_at"]) == ([], False, None), back

    def card(uid, *calls, hers=None):
        """One card that sorts one mail call by call, each on the revision its run read; every step is allowed, then taken
        back from the last. Returns how the mail stood before the card, after it and after each take-back."""
        message = uuid5(UUID(cfg["id"]), f"INBOX:1:{uid}")
        with connection(user["id"]) as db:
            db.execute("INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite) VALUES(%s,%s,%s,'INBOX',1,%s,%s,false)",
                       (message, user["id"], cfg["id"], uid, Jsonb({"subject": "Zählertausch", "sender": "verwaltung@example.test", "labels": []})))
        path = f"/api/inbox/messages/{message}"
        if hers:
            ok(owner.patch(path, json=dict(revision=1, **hers)))

        def stands():
            row = ok(owner.get(path + "/reference"))
            return row["labels"], row["wait_for_reply"], row["followup_at"], row["snoozed_until"]

        was, at = stands(), ok(owner.get(path + "/reference"))["reference_revision"]
        task = others_words_read(her, person("Ben"))
        for changes in calls:
            assert tool_dispatch.invoke(task, "lumen_inbox_organize", dict(message_id=str(message), changes=dict(revision=at, **changes)))["done"] is False
        ended(task)
        made = steps(her, task)
        assert [decide(her, row)["state"] for row in made] == ["done"] * len(calls)
        states = [was, stands()]
        for row in reversed(made):
            assert ok(owner.post(f"/api/acts/{row['id']}/undo", json={}))["state"] == "undone"
            states.append(stands())
        return states

    bare = ([], False, None, None)
    haus, waits = (["Haus"], False, None, None), ([], True, None, None)
    # A correction beside a value no step has touched: it stands as it did, so the call takes the earlier step back.
    assert card(8, dict(labels=["Haus"]), dict(labels=[], wait_for_reply=False)) == [bare, bare, haus, bare]
    assert card(9, dict(wait_for_reply=True), dict(wait_for_reply=False, labels=[])) == [bare, bare, waits, bare]
    later, read = "2027-02-20T09:00:00Z", "2027-01-10T09:00:00.000000+00:00"
    then, now = read, "2027-02-20T09:00:00.000000+00:00"
    remind = ([], False, then, None)
    assert card(10, dict(followup_at=then), dict(followup_at=None, labels=[])) == [bare, bare, remind, bare]
    # An old time repeated beside something new, written as it was read or with a Z, is a repeat all the same.
    old, new = ([], False, then, then), ([], False, now, now)
    assert card(11, dict(followup_at=later, snoozed_until=later),
                dict(wait_for_reply=True, followup_at=read, snoozed_until="2027-01-10T09:00:00Z"),
                hers=dict(followup_at=read, snoozed_until=read)) == [old, ([], True, now, now), new, old]
