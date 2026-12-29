"""Observe real writes inside hold, before a step is offered or made without asking."""
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi import HTTPException
from psycopg import sql
from psycopg.types.json import Jsonb

import test_calendar_reminders as calendar
import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import group, ok
from test_chat_lumen import people  # noqa: F401
from test_held_changes import decide, ended, others_words_read, revision_of, steps, stored_file
from test_inbox import setup
from test_inbox_contacts import person as contact
from test_lumen_acts import call as note_step, stored_step
from test_projects import collection
from test_rehearsal_boundaries import untouched_files
from test_rust_routine_tools import made
from test_rust_task_audio import configured  # noqa: F401
from test_tool_rights import autonomous, levels, routine_task


pytestmark = pytest.mark.usefixtures("isolated_database")


def test_move_the_last_file_before_binning_its_folder(people):
    anna, ben, _ = people
    folder = ok(anna.client.post("/api/file-folders", json=dict(name="Leer danach")))
    file = stored_file(anna.account, "Letzte.txt")
    placed = ok(anna.client.patch(f"/api/files/{file['id']}", json=dict(
        revision=file["revision"], name=file["name"], folder_id=folder["id"], trashed=False)))
    run = others_words_read(anna, ben)
    bin_it = dict(action="trash", items=[dict(kind="folder", id=folder["id"], revision=folder["revision"])])
    with pytest.raises(HTTPException, match="Ordner ist nicht leer"):
        tool_dispatch.invoke(run, "lumen_trash", bin_it)
    assert steps(anna, run) == []
    move = dict(id=str(file["id"]), revision=placed["revision"], action="move", folder_id=None)
    assert tool_dispatch.invoke(run, "lumen_drive_edit", move)["done"] is False
    # The first step cannot excuse a failure in a different run.
    with pytest.raises(HTTPException, match="Ordner ist nicht leer"):
        tool_dispatch.invoke(others_words_read(anna, ben), "lumen_trash", bin_it)
    assert tool_dispatch.invoke(run, "lumen_trash", bin_it)["done"] is False
    first, second = steps(anna, run)

    def state():
        with connection() as db:
            return db.execute("""SELECT f.folder_id IS NULL AS moved, d.trashed AS binned
                FROM files f, file_folders d WHERE f.id=%s AND d.id=%s""", (file["id"], folder["id"])).fetchone()

    assert state() == dict(moved=False, binned=False)
    ended(run)
    assert decide(anna, first)["state"] == "done"
    assert state() == dict(moved=True, binned=False)
    assert decide(anna, second)["state"] == "done"
    assert state() == dict(moved=True, binned=True)


def due(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def test_a_pending_step_on_a_part_counts_only_for_its_main_run(people):
    anna, ben, _ = people
    run = others_words_read(anna, ben)
    part = running_task(anna.account, watched=False, delegated_by=run["id"], delegated_generation=run["generation"])
    name, args = "lumen_notification_remind", dict(title="Frist", due=due(-1))
    # Parts cannot write today. Exercise an existing step attached to one without granting it that right.
    with pytest.raises(HTTPException) as denied:
        tool_dispatch.invoke(part, name, args)
    assert denied.value.status_code == 403
    prior = stored_step(anna.account, "tool", "notes", note_step("Erster Schritt"))
    with connection() as db:
        db.execute("UPDATE acts SET task_id=%s WHERE id=%s", (part["id"], prior))
    with pytest.raises(HTTPException, match="Fälligkeit"):
        tool_dispatch.invoke(others_words_read(anna, ben), name, args)
    assert tool_dispatch.invoke(run, name, args)["done"] is False
    step, = steps(anna, run)
    assert decide(anna, step)["state"] == "failed"


def test_refused_unasked_reminder_is_no_step_or_completed_call(people):
    anna, _, _ = people
    levels(anna.client, tasks="unasked")
    autonomous(anna.client, True)
    name, wrong = "lumen_notification_remind", dict(title="Zu spät", due=due(-1))
    with pytest.raises(HTTPException) as direct:
        tool_dispatch.execute(running_task(anna.account, tools_enabled=True), name, wrong)
    assert direct.value.status_code == 422 and "Fälligkeit" in direct.value.detail
    run = routine_task(anna.client, anna.account)
    call = uuid4()
    with connection() as db:
        before = db.execute("SELECT id FROM notifications WHERE user_id=%s ORDER BY id", (anna.id,)).fetchall()
    with pytest.raises(HTTPException) as refused:
        tool_dispatch.execute(run, name, wrong, call)
    assert (refused.value.status_code, refused.value.detail) == (direct.value.status_code, direct.value.detail)
    assert steps(anna, run) == []
    with connection() as db:
        assert db.execute("SELECT id FROM notifications WHERE user_id=%s ORDER BY id", (anna.id,)).fetchall() == before
        assert db.execute("SELECT state FROM assistant_tool_calls WHERE id=%s", (call,)).fetchone()["state"] == "failed"


# The Rust contract test compares these very cases with held_areas.
WRITES = json.loads((Path(__file__).parent / "fixtures/step_rehearsals.json").read_text())


def observe(table):
    """The trigger's sequence counts attempts even after rollback. Its rows only count committed writes."""
    with connection() as db:
        db.execute("CREATE TABLE observed_writes(id bigserial PRIMARY KEY)")
        db.execute("""CREATE FUNCTION observe_write() RETURNS trigger SECURITY DEFINER LANGUAGE plpgsql AS $$
            BEGIN
                INSERT INTO observed_writes DEFAULT VALUES;
                RETURN NULL;
            END $$""")
        # The card has its own notification. Only watch the reminder the tool writes.
        changes = "INSERT OR UPDATE" if table == "notifications" else "INSERT OR UPDATE OR DELETE"
        when = "WHEN (NEW.kind='reminder')" if table == "notifications" else ""
        if table == "tasks":
            changes, when = "INSERT", "WHEN (NEW.kind IN ('speech','transcription'))"
        db.execute(sql.SQL("CREATE TRIGGER observed AFTER {} ON {} FOR EACH ROW {} EXECUTE FUNCTION observe_write()")
                   .format(sql.SQL(changes), sql.Identifier(table), sql.SQL(when)))


def writes():
    with connection() as db:
        row = db.execute("""SELECT CASE WHEN is_called THEN last_value ELSE 0 END AS attempted,
                            (SELECT count(*) FROM observed_writes) AS kept FROM observed_writes_id_seq""").fetchone()
        return row["attempted"], row["kept"]


def contents(table):
    """Compare the actual rows too, excluding the card's own notification."""
    reminders = sql.SQL(" WHERE kind='reminder'") if table == "notifications" else sql.SQL("")
    if table == "tasks":
        reminders = sql.SQL(" WHERE kind IN ('speech','transcription')")
    with connection() as db:
        return db.execute(sql.SQL("SELECT to_jsonb(t) AS row FROM {} t{} ORDER BY 1")
                          .format(sql.Identifier(table), reminders)).fetchall()


def test_unasked_reminder_is_tried_once_and_made_once(people):
    anna, _, _ = people
    levels(anna.client, tasks="unasked")
    autonomous(anna.client, True)
    run = routine_task(anna.client, anna.account)
    observe("notifications")
    answer = tool_dispatch.invoke(run, "lumen_notification_remind", dict(title="Nachsehen", due=due(1)))
    assert answer["done"] is True
    step, = steps(anna, run)
    assert step["state"] == "done" and not step["asked"]
    tried, kept = writes()
    assert tried == 2 * kept and kept > 0


def project_arguments(name, who):
    if name == "lumen_project_create":
        return dict(title="Dach")
    project = collection(who.client, "Dach")["id"]
    if name == "lumen_project_update":
        return dict(project_id=project, revision=revision_of(project), title="Garten")
    own = running_task(who.account, tools_enabled=True)
    if name in ("lumen_project_link", "lumen_project_unlink"):
        note = ok(who.client.post("/api/documents", json=dict(title="Plan", body="Dach", ai_allowed=True)))
        args = dict(project_id=project, revision=revision_of(project), kind="note", resource_id=note["id"])
        if name == "lumen_project_unlink":
            tool_dispatch.invoke(own, "lumen_project_link", args)
            args["revision"] = revision_of(project)
        return args
    create = dict(project_id=project, title="Prüfen")
    if name == "lumen_project_task_create":
        return create
    item = tool_dispatch.invoke(own, "lumen_project_task_create", create)
    changes = {"lumen_project_task_archive": dict(archived=True),
               "lumen_project_task_update": dict(changes=dict(notes="Morgen")),
               "lumen_project_task_remind": dict(due=due(1))}
    return dict(project_id=project, item_id=item["id"], revision=item["revision"], **changes[name])


def example(name, anna, ben, monkeypatch, tmp_path):
    if name == "lumen_media_speak":
        return anna, dict(text="Guten Tag", language="de")
    if name == "lumen_media_transcribe":
        from test_held_after_yes import recording_of

        return anna, dict(file_id=recording_of(anna))
    if name == "lumen_notes_create":
        return anna, dict(title="Vorrat", body="Mehl")
    if name == "lumen_bookmarks_save":
        return anna, dict(tiles=[dict(name="Rezepte", url="https://rezepte.example/")])
    if name.startswith("lumen_project_"):
        return anna, project_arguments(name, anna)
    if name == "lumen_drive_create_folder":
        return anna, dict(name="Ablage")
    if name == "lumen_drive_edit":
        file = stored_file(anna.account, "Alt.txt")
        return anna, dict(id=str(file["id"]), revision=file["revision"], action="rename", name="Neu.txt")
    if name == "lumen_trash":
        note = ok(anna.client.post("/api/documents", json=dict(title="Zettel", body="Text", ai_allowed=True)))
        return anna, dict(action="trash", items=[dict(kind="note", id=note["id"], revision=note["revision"])])
    if name == "lumen_notification_remind":
        return anna, dict(title="Nachsehen", due=due(1))
    if name == "lumen_notification_state":
        owner, user, path = calendar.setup_reminders()
        ok(owner.post(path, json=calendar.body(datetime.now(timezone.utc))))
        calendar.process(user)
        notice, = calendar.rows(user)
        assert notice["origin"]["kind"] == "calendar_event"
        return SimpleNamespace(client=owner, account=user, id=str(user["id"])), dict(
            identity=notice["id"], revision=notice["state_revision"], read=True)
    if name == "lumen_routine_edit":
        chat = group(anna, ben, name="Werkstatt")
        routine = made(anna.client, enabled=False, trigger="chat.message", chat_id=chat, words=["alt"])
        return anna, dict(id=str(routine["id"]), revision=routine["revision"], chat_id=chat, words=["neu"])
    if name == "lumen_household_save":
        return anna, dict(entry=dict(kind="device", title="Heizung", due="2028-12-26"))
    if name.startswith("lumen_inbox_calendar_"):
        club = ok(anna.client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Verein")))["id"]
        event = dict(title="Probe", start="2028-12-26T18:00:00+01:00", end="2028-12-26T19:00:00+01:00")
        if name == "lumen_inbox_calendar_propose":
            return anna, dict(calendar_id=club, **event)
        saved = ok(anna.client.post(f"/api/calendar/local/{club}/events", json=dict(id=str(uuid4()), **event)))
        return anna, dict(calendar_id=club, change=dict(event=dict(id=saved["id"], revision=1, title="Konzert")))
    if name == "lumen_inbox_contact_save":
        return anna, dict(contact=contact())
    if name == "lumen_inbox_contact_archive":
        saved = ok(anna.client.post("/api/inbox/contacts", json=contact()))
        return anna, dict(contact_id=saved["id"], revision=saved["revision"])
    if name == "lumen_inbox_organize":
        owner, user, cfg = setup(monkeypatch, tmp_path)
        message = uuid5(UUID(cfg["id"]), "INBOX:1:7")
        with connection(user["id"]) as db:
            db.execute("""INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata)
                        VALUES(%s,%s,%s,'INBOX',1,7,%s)""", (message, user["id"], cfg["id"],
                        Jsonb(dict(subject="Dach", sender="test@example.test", labels=[]))))
        mail = ok(owner.get(f"/api/inbox/messages/{message}/reference"))
        return SimpleNamespace(client=owner, account=user, id=str(user["id"])), dict(
            message_id=str(message), changes=dict(revision=mail["reference_revision"], labels=["Haus"]))
    raise AssertionError(name)


@pytest.mark.parametrize("name,table", WRITES.items())
def test_a_real_change_is_tried_and_fully_rolled_back_before_asking(people, name, table, monkeypatch, tmp_path, request):
    if table == "tasks":
        request.getfixturevalue("configured")
    anna, ben, _ = people
    who, args = example(name, anna, ben, monkeypatch, tmp_path)
    run = others_words_read(who, ben)
    observe(table)
    before = contents(table)
    with untouched_files(tmp_path / "data") if table == "tasks" else nullcontext():
        held = tool_dispatch.invoke(run, name, args)
    assert held["done"] is False
    step, = steps(who, run)
    assert step["state"] == "proposed" and step["step"]["tool"] == name
    tried, kept = writes()
    assert tried > 0 and kept == 0, (name, tried, kept)
    assert contents(table) == before
    assert tool_dispatch.invoke(run, name, args)["act"] == held["act"]
    assert writes() == (tried, 0)
    ended(run)
    assert decide(who, step)["state"] == "done"
    # A real permission must reach that same trigger, this time durably.
    total, kept = writes()
    assert total > tried and kept == total - tried
    assert contents(table) != before
    if table in ("tasks", "documents"):
        assert (tried, total, kept) == (1, 2, 1)
    if table == "bookmarks":
        # One insert and one update of the same tile in each pass.
        assert (tried, total, kept) == (2, 4, 2)
