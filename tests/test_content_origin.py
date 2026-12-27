"""Origin per content, stage 1 (migration 318, `rust/src/outflow.rs`): the mark `holds_foreign` hangs on the content.

Foreign is what a run wrote that had read foreign content, and what was written without a declared origin. Own is what a
session of the person or a run without foreign content writes anew. Once foreign stays foreign: editing, restoring and a
yes make nothing own. The writers declare themselves with `set_config('lumen.origin', …)`; not declared counts as foreign.
"""
import json
from pathlib import Path
import re
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from database import DataOwner, connection
from test_auth import account
from test_rust_mcp_watch import peer as peer  # noqa: F401
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_memory_sync import paired
from test_rust_api import auth, rust_server as rust_server
from test_taskexec_routine import due

pytestmark = pytest.mark.usefixtures("isolated_database")
ROOT = Path(__file__).resolve().parents[1]


def origin(db, value):
    """`value` for the rest of this transaction; None ends it, so that nothing is declared (as for a program that never says)."""
    if value is None:
        db.commit()
    else:
        db.execute("SELECT set_config('lumen.origin',%s,true)", (value,))


def write(db, user, value, *, title="Notiz", body="Text", kind="note", **fields):
    """A document as a writer who declared `value` (None: nothing declared) writes it."""
    identity = uuid4()
    origin(db, value)
    columns = dict(id=identity, data_owner=user["data_owner"], author_id=user["id"], kind=kind, title=title, body=body, **fields)
    db.execute(f"INSERT INTO documents({','.join(columns)}) VALUES({','.join(['%s'] * len(columns))})", tuple(columns.values()))
    return identity


def holds(db, identity):
    return db.execute("SELECT holds_foreign FROM documents WHERE id=%s", (identity,)).fetchone()["holds_foreign"]


def edit(db, identity, value, **fields):
    origin(db, value)
    assignments = ",".join(f"{column}=%s" for column in fields)
    db.execute(f"UPDATE documents SET {assignments},revision=revision+1 WHERE id=%s", (*fields.values(), identity))


def test_the_migration_only_adds_and_rewrites_no_row():
    """Columns with a fixed default, a function, triggers: no UPDATE, no DELETE, no creating of rows at the top level."""
    text = (ROOT / "server/migrations/318_herkunft_je_inhalt.sql").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
    statements = re.findall(r"^(?:ALTER TABLE|CREATE OR REPLACE FUNCTION|CREATE FUNCTION|CREATE TRIGGER|REVOKE|GRANT|UPDATE|DELETE|INSERT|DROP|TRUNCATE)\b[^\n]*", code, re.M)
    assert [s.split(" ")[0] for s in statements] == ["ALTER", "ALTER", "ALTER", "CREATE", "REVOKE", "GRANT", "CREATE", "REVOKE", "GRANT", "CREATE", "REVOKE", "CREATE", "CREATE"], statements
    with connection() as db:
        columns = {(row["table_name"], row["column_name"]): row for row in db.execute(
            "SELECT table_name,column_name,column_default,is_nullable FROM information_schema.columns WHERE column_name IN ('holds_foreign','delivered_foreign')").fetchall()}
    # Since 354 a project carries the mark as well, since 464 an entry of Devices & contracts.
    assert set(columns) == {("documents", "holds_foreign"), ("note_versions", "holds_foreign"), ("assistant_tool_calls", "delivered_foreign"),
                            ("project_collections", "holds_foreign"), ("household", "holds_foreign")}
    assert all(row["column_default"] == "false" and row["is_nullable"] == "NO" for (table, _), row in columns.items() if table != "assistant_tool_calls")
    # A receipt of a call from before the migration has no entry (NULL), and nothing fills one in; every call since says true or false.
    assert columns[("assistant_tool_calls", "delivered_foreign")]["column_default"] is None and columns[("assistant_tool_calls", "delivered_foreign")]["is_nullable"] == "YES"


def test_a_session_of_the_person_writes_what_is_hers_and_nothing_declared_is_foreign():
    _, user = account()
    with connection() as db:
        own, undeclared, foreign = write(db, user, "person"), write(db, user, None), write(db, user, "foreign")
        assert (holds(db, own), holds(db, undeclared), holds(db, foreign)) == (False, True, True)
        # A writer that declares anything else than `person` is no person either.
        assert holds(db, write(db, user, "run")) is True
        # A memory and a note are the same: the mark is on the row, not on the kind.
        assert (holds(db, write(db, user, "person", kind="memory")), holds(db, write(db, user, "foreign", kind="memory"))) == (False, True)


def test_what_became_foreign_stays_foreign_whoever_edits_it():
    _, user = account()
    with connection() as db:
        note = write(db, user, "person")
        edit(db, note, "person", body="Die Person ergänzt")
        assert holds(db, note) is False
        # A run that had read foreign content edits the note: the whole note is foreign from this revision on.
        edit(db, note, "foreign", body="Der Lauf ergänzt")
        assert holds(db, note) is True
        # The person edits it, and a writer sets the mark back: it stays. Only what she writes anew is hers (a new note).
        edit(db, note, "person", body="Die Person schreibt neu")
        assert holds(db, note) is True
        db.execute("UPDATE documents SET holds_foreign=false WHERE id=%s", (note,))
        assert holds(db, note) is True


def test_a_change_of_each_part_of_the_content_counts_and_a_change_of_nothing_does_not():
    _, user = account()
    with connection() as db:
        for column, value in (("title", "Neuer Titel"), ("body", "Neuer Text"), ("note_path", "Ordner/Neu.md"), ("memory_meta", '{"evidence":"x"}'), ("note_assets", '[{"sha256":"a"}]')):
            note = write(db, user, "person")
            edit(db, note, "foreign", **{column: value})
            assert holds(db, note) is True, column
        # What changes no content (consent, confirmation, the revision) leaves the mark: even a writer that declares nothing marks nothing there.
        note = write(db, user, "person")
        edit(db, note, None, confirmed=True, ai_override=True)
        db.execute("UPDATE documents SET revision=revision+1,updated=now() WHERE id=%s", (note,))
        assert holds(db, note) is False
        # Whoever copies from a foreign source sets the mark on the new row himself; it holds even for a person's session.
        copy = write(db, user, "person", holds_foreign=True)
        assert holds(db, copy) is True


def test_a_version_carries_the_mark_of_its_content():
    _, user = account()
    with connection() as db:
        note = write(db, user, "person", body="eins")
        edit(db, note, "person", body="zwei")
        edit(db, note, "foreign", body="drei")
        edit(db, note, "person", body="vier")
        versions = {row["revision"]: row["holds_foreign"] for row in db.execute("SELECT revision,holds_foreign FROM note_versions WHERE document_id=%s", (note,)).fetchall()}
        # An older version keeps its mark; from the revision a foreign writer changed, every version is foreign.
        assert versions == {1: False, 2: False, 3: True, 4: True}


# What a run read is told by `lumen_run_foreign(task, names)`: the one definition of „the family has read content that is not the person's".
ALWAYS = ["lumen_inbox_read", "lumen_web_read"]


def run_foreign(task, names=ALWAYS):
    with connection() as db:
        return db.execute("SELECT lumen_run_foreign(%s,%s,%s,%s) AS foreign", (task["id"], names, list(tool_dispatch.TOOLS), [])).fetchone()["foreign"]


def receipt(task, name, state="completed", delivered_foreign=False, **fields):
    """A receipt of a call of `name` in this state, as the dispatcher keeps it today (`delivered_foreign` false or true: every new call says);
    None is a receipt written before migration 318. `fields`: more columns of the row."""
    values = dict(arguments=Jsonb({}), result=Jsonb({}), state=state, delivered_foreign=delivered_foreign) | {key: Jsonb(value) if isinstance(value, (dict, list)) else value for key, value in fields.items()}
    with connection() as db:
        db.execute(f"INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,{','.join(values)}) SELECT %s,id,data_owner,actor_id,%s,{','.join(['%s'] * len(values))} FROM tasks WHERE id=%s",
                   (uuid4(), name, *values.values(), task["id"]))


def test_a_run_that_read_nothing_foreign_is_clean_and_each_source_of_foreign_content_makes_it_foreign():
    client, user = account()
    clean = native_worker.running_task(user)
    assert run_foreign(clean) is False
    receipt(clean, "lumen_notes_read")
    assert run_foreign(clean) is False
    # Handed along by the start: attachments or sources.
    assert run_foreign(native_worker.running_task(user, attachments=Jsonb([{"kind": "note", "id": str(uuid4())}]))) is True
    assert run_foreign(native_worker.running_task(user, context_ids=Jsonb([str(uuid4())]))) is True
    # An event from outside started it.
    event = native_worker.running_task(user)
    routine = due(client, dict(name="Prüfung", kind="assistant", prompt="Prüfe die Notizen."))
    with connection() as db:
        db.execute("INSERT INTO routine_events(routine_id,event,outcome,task_id) VALUES(%s,'haustuer_offen','started',%s)", (routine, event["id"]))
    assert run_foreign(event) is True
    # An old run of the Infrastructure app without a record of its initial context.
    system = native_worker.running_task(user)
    with connection() as db:
        db.execute("INSERT INTO infrastructure_tasks(task_id,user_id) VALUES(%s,%s)", (system["id"], user["id"]))
    assert run_foreign(system) is True


def test_a_receipt_makes_a_run_foreign_by_its_tool_or_by_what_it_delivered_and_only_when_it_completed():
    _, user = account()
    for name, state, fields, foreign in (
        ("lumen_inbox_read", "completed", {}, True),
        ("lumen_web_read", "completed", {}, True),
        ("lumen_inbox_read", "started", {}, False),
        ("lumen_inbox_read", "failed", {}, False),
        ("lumen_notes_read", "completed", {}, False),
        ("lumen_notes_read", "completed", {"delivered_foreign": True}, True),
        ("lumen_notes_read", "completed", {"delivered_foreign": False}, False),
        ("lumen_notes_read", "started", {"delivered_foreign": True}, False),
        ("lumen_notes_read", "failed", {"delivered_foreign": True}, False),
        # The answer of a remote service, also its error; not one that was not begun or has no status.
        ("lumen_x", "completed", {"source_revisions": {"_remote_mcp": {}}, "result": {"status": "success"}}, True),
        ("lumen_x", "failed", {"source_revisions": {"_remote_mcp": {}}, "result": {"status": "error"}}, True),
        ("lumen_x", "started", {"source_revisions": {"_remote_mcp": {}}, "result": {"status": "success"}}, False),
        ("lumen_x", "completed", {"source_revisions": {"_remote_mcp": {}}, "result": {"status": "refused"}}, False),
    ):
        task = native_worker.running_task(user)
        receipt(task, name, state, **fields)
        assert run_foreign(task) is foreign, (name, state, fields)
    # The names are the caller's: with none, only what a receipt says it delivered counts.
    task = native_worker.running_task(user)
    receipt(task, "lumen_inbox_read")
    assert run_foreign(task, []) is False and run_foreign(task, ["lumen_inbox_read"]) is True


def test_what_one_turn_of_a_conversation_read_counts_for_the_others_and_so_does_a_subtask():
    _, user = account()
    first = native_worker.running_task(user)
    second = native_worker.running_task(user, conversation_id=first["id"])
    other = native_worker.running_task(user)
    receipt(second, "lumen_web_read")
    assert run_foreign(first) is True and run_foreign(second) is True and run_foreign(other) is False
    # A subtask has a conversation of its own; its run and it are one family, in both directions.
    main = native_worker.running_task(user)
    part = native_worker.running_task(user, delegated_by=main["id"], delegated_generation=1)
    assert run_foreign(main) is False and run_foreign(part) is False
    receipt(part, "lumen_inbox_read")
    assert run_foreign(main) is True and run_foreign(part) is True
    reading = native_worker.running_task(user)
    answering = native_worker.running_task(user, delegated_by=reading["id"], delegated_generation=1)
    receipt(reading, "lumen_inbox_read")
    assert run_foreign(answering) is True


# The writers. A session of the person declares `person`; a tool call, her yes to what a run proposed, and the result of a run write as the
# run read; a copy of a mail declares `foreign`; a program with the device token, an import and a path that forgot declare nothing.


def test_a_session_of_the_person_writes_her_own_and_changes_nothing_about_what_was_foreign():
    client, user = account()
    note = client.post("/api/documents", json=dict(kind="note", title="Eigen", body="Von mir", ai_allowed=True)).json()
    memory = client.post("/api/documents", json=dict(kind="memory", title="Merke", body="Von mir", confirmed=True)).json()
    with connection() as db:
        foreign = write(db, user, "foreign", title="Fremd", body="Aus einer Mail")
    assert (note["holds_foreign"], memory["holds_foreign"]) == (False, False)
    # Her edit of her own note is hers; her edit of a foreign one is not: only what she writes anew is hers.
    edited = client.patch(f"/api/documents/{note['id']}", json=dict(revision=1, title="Eigen", body="Noch einmal von mir")).json()
    patched = client.patch(f"/api/documents/{foreign}", json=dict(revision=1, title="Fremd", body="Ich schreibe es um")).json()
    assert edited["holds_foreign"] is False and patched["holds_foreign"] is True
    # A foreign writer changes her note meanwhile; her restore of her older version does not make it hers again.
    with connection() as db:
        edit(db, note["id"], "foreign", body="Fremder Zusatz")
    restored = client.post(f"/api/notes/{note['id']}/restore", json=dict(revision=3, version=1)).json()
    assert restored["body"] == "Von mir" and restored["holds_foreign"] is True
    # Nor does the trash: a note out of it is as it was.
    assert client.delete(f"/api/documents/{foreign}", params=dict(revision=2)).status_code == 200
    assert client.post(f"/api/notes/{foreign}/restore", json=dict(revision=3)).json()["holds_foreign"] is True
    own = client.post("/api/documents", json=dict(kind="note", title="Papierkorb", body="Von mir", ai_allowed=True)).json()
    client.delete(f"/api/documents/{own['id']}", params=dict(revision=1)).raise_for_status()
    assert client.post(f"/api/notes/{own['id']}/restore", json=dict(revision=2)).json()["holds_foreign"] is False


def test_a_desktop_session_marks_its_writes_by_the_current_confirmation():
    from test_desktop_confirmation import lapse
    from test_desktop_seat import app_session, bearer, pair

    owner, user = account()
    desktop = pair(owner)
    window, _ = app_session(bearer(desktop["seat_token"]), user, desktop, app="notes")
    def create():
        result = window.post("/api/documents", json=dict(kind="note", title="Desktop", body="Text"))
        result.raise_for_status()
        return result.json()["holds_foreign"]

    assert create() is False
    lapse(desktop["device_id"])
    assert create() is True


def test_a_phone_session_writes_her_own_too():
    from test_mobile_context_picker import grants
    from test_mobile_scopes import paired_mobile

    owner, _, phone, identity = paired_mobile()
    grants(owner, identity, ["notes"])
    note = phone.post("/api/documents", json=dict(kind="note", title="Vom Handy", body="Von ihr", ai_allowed=True))
    assert note.status_code == 200 and note.json()["holds_foreign"] is False


def test_a_program_with_the_device_token_writes_foreign_the_desktop_sync_of_notes_and_memories_too():
    """Found when the plan was reviewed: `/bridge/notes` and `/bridge/memories` take only the device token (`begin_device`), also for
    what the person writes in the program. She does not declare herself as `person` there, so it is foreign. This test pins the finding."""
    owner, user = account()
    device, _ = paired(owner, ["notes", "memory_sync"])
    note, memory = str(uuid4()), str(uuid4())
    assert device.post(f"/bridge/notes/{note}", json=dict(revision=0, title="Vom Desktop", body="Im Notizenprogramm geschrieben")).json()["applied"] is True
    assert device.post(f"/bridge/memories/{memory}", json=dict(operation_id=str(uuid4()), revision=0, title="Merke", body="Vom Desktop")).json()["applied"] is True
    with connection() as db:
        assert (holds(db, note), holds(db, memory)) == (True, True)


def test_a_note_a_tool_writes_holds_what_its_run_had_read(rust_server):
    client, user = account()

    def written(task):
        note = tool_dispatch.invoke(task, "lumen_notes_create", dict(title="Notiz", body="Text"))
        if "act" in note:  # The run had read what others wrote: the note waits for her permission.
            made = client.post(f"/api/acts/{note['act']}/decision", json=dict(allow=True)).json()
            note = dict(id=made["result"]["id"])
        with connection() as db:
            return holds(db, note["id"])

    assert written(native_worker.running_task(user)) is False
    # A completed call of a tool that reads foreign content; one that did not complete read nothing.
    read = native_worker.running_task(user)
    receipt(read, "lumen_inbox_read")
    assert written(read) is True
    began = native_worker.running_task(user)
    receipt(began, "lumen_inbox_read", "started")
    assert written(began) is False
    # What the start handed along.
    source = client.post("/api/documents", json=dict(kind="note", title="Quelle", body="Vorab geladen", ai_allowed=True)).json()
    given = [dict(kind="note", id=source["id"], revision=source["revision"], mode="reference")]
    assert written(native_worker.running_task(user, attachments=Jsonb(given), context_ids=Jsonb([source["id"]]))) is True
    # What an earlier turn of the conversation read counts for this one, and what a subtask read for its run.
    first = native_worker.running_task(user)
    receipt(first, "lumen_web_read")
    assert written(native_worker.running_task(user, conversation_id=first["id"])) is True
    main = native_worker.running_task(user)
    receipt(native_worker.running_task(user, delegated_by=main["id"], delegated_generation=1), "lumen_inbox_read")
    assert written(main) is True


def test_her_yes_writes_what_the_run_proposed_as_the_run_read_and_makes_nothing_hers(rust_server):
    owner, _ = account()
    for foreign in (False, True):
        note = owner.post("/api/documents", json=dict(title="Original", body="Keep", ai_allowed=True)).json()
        task = owner.post("/api/tasks", json=dict(kind="assistant", prompt="Test", idempotency_key=str(uuid4()))).json()
        if foreign:
            receipt(task, "lumen_inbox_read")
        edit_proposal = rust_server.post(f"/api/tasks/{task['id']}/proposals", headers=auth(owner),
                                         json=dict(document_id=note["id"], document_revision=1, title="Edited", body="Changed")).json()
        new_memory = rust_server.post(f"/api/tasks/{task['id']}/proposals", headers=auth(owner), json=dict(title="Merke", body="Neu")).json()
        edited = rust_server.post(f"/api/proposals/{edit_proposal['id']}/approve", headers=auth(owner))
        saved = rust_server.post(f"/api/proposals/{new_memory['id']}/approve", headers=auth(owner))
        assert edited.status_code == saved.status_code == 200, (edited.text, saved.text)
        assert (edited.json()["holds_foreign"], saved.json()["holds_foreign"]) == (foreign, foreign)
        # Taking the change back writes the earlier text; the note stays what it was.
        undone = rust_server.post(f"/api/proposals/{edit_proposal['id']}/undo", headers=auth(owner))
        assert undone.json()["body"] == "Keep" and undone.json()["holds_foreign"] is foreign


def test_a_held_change_of_lumen_writes_as_the_run_read_whoever_takes_it(rust_server):
    from test_tool_rights import autonomous, levels, routine_task

    client, user = account()

    def step(run, title):
        return tool_dispatch.invoke(run, "lumen_notes_create", dict(title=title, body="Donnerstag 10 Uhr"))

    def holds_note(title):
        with connection() as db:
            return db.execute("SELECT holds_foreign FROM documents WHERE title=%s AND author_id=%s", (title, user["id"])).fetchone()["holds_foreign"]

    # With her permission: the step is the run's. Her session takes it, and does not make it hers.
    for foreign in (False, True):
        run = routine_task(client, user)
        if foreign:
            receipt(run, "lumen_inbox_read")
        title = f"Mit Erlaubnis {foreign}"
        told = step(run, title)
        assert told["done"] is False
        client.post(f"/api/acts/{told['act']}/decision", json=dict(allow=True)).raise_for_status()
        assert holds_note(title) is foreign
    # Without asking, where she allowed it: only while the run read nothing foreign, and then it is hers.
    levels(client, notes="unasked")
    autonomous(client, True)
    assert step(routine_task(client, user), "Ohne Rückfrage")["state"] == "done" and holds_note("Ohne Rückfrage") is False


def test_a_proposal_a_run_takes_over_at_its_end_holds_what_the_run_had_read(monkeypatch, tmp_path):
    from test_taskexec_tools import call, value

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, _ = account()
    owner.put("/api/knowledge-permissions", json=dict(collection="Work", allowed=True, edit_notes=True, revision=0)).raise_for_status()
    for foreign in (False, True):
        doc = owner.post("/api/documents", json=dict(title=f"Reise {foreign}", body="Mit dem Zug", collection="Work")).json()
        job = owner.post("/api/tasks", json=dict(prompt="Ändere meine Reisenotiz", idempotency_key=str(uuid4()))).json()

        def respond(task, *_, doc=doc, foreign=foreign):
            if foreign:
                receipt(task, "lumen_inbox_read")
            value(call(task["_native"], "lumen_notes_propose_edit", dict(id=doc["id"], revision=doc["revision"], title=doc["title"], body="Mit dem Bus"), 3))
            return "Die Änderung ist vorbereitet."

        monkeypatch.setattr(native_worker, "respond", respond)
        native_worker.execute(job["id"])
        assert owner.get("/api/tasks/" + job["id"]).json()["state"] == "completed"
        changed = owner.get("/api/documents/" + doc["id"]).json()
        assert changed["body"] == "Mit dem Bus" and changed["holds_foreign"] is foreign


# The readers. A tool that counts by content (`reads_foreign: "content"`) says `holds_foreign` for what it delivers, and the receipt keeps it.
CONTRACT_ALWAYS = [name for name, spec in tool_dispatch.TOOLS.items() if spec["reads_foreign"] is True]
CONTENT = {
    # tool: where the mark it says comes from: the row of a store with a mark and a trigger, or the family of a run (`lumen_run_foreign`)
    "lumen_notes_search": "documents", "lumen_notes_read": "documents", "lumen_memory_list": "documents", "lumen_memory_read": "documents",
    "lumen_notes_propose_edit": "documents", "lumen_notes_propose_connections": "documents", "lumen_memory_propose": "documents",
    "lumen_memory_forget": "documents",
    "lumen_conversation_read": "run", "lumen_news_since": "documents and run",
    # The mark of the project (354) and `own_read` for what the read shows with it.
    "lumen_project_read": "projects and documents", "lumen_projects_list": "projects",
    # Notes, files and folders by whose they are (`outflow::her_document`, `her_file`, `hers`); tasks and recordings are always foreign.
    "lumen_trash_list": "documents and files",
    # The mark of the entry (464) and whose its receipts are (`outflow::her_entry`): an entry can hold what somebody
    # else wrote, so it has exactly this one more trigger and this one more tool.
    "lumen_household_list": "household and files",
}
# What shows the titles of runs and the answers of routines is foreign whatever it delivers, until the texts of routines carry a mark.
ALWAYS_FOREIGN = ("lumen_tasks_list", "lumen_routine_history")


def delivered(task, name):
    with connection() as db:
        return db.execute("SELECT delivered_foreign FROM assistant_tool_calls WHERE task_id=%s AND name=%s AND state='completed' ORDER BY created DESC,id DESC LIMIT 1",
                          (task["id"], name)).fetchone()["delivered_foreign"]


def foreign_after(task):
    return run_foreign(task, CONTRACT_ALWAYS)


def test_every_tool_that_counts_by_content_has_a_mark_where_it_reads_and_the_others_say_true_or_false():
    contract = {name: spec["reads_foreign"] for name, spec in tool_dispatch.TOOLS.items()}
    assert {name for name, value in contract.items() if value == "content"} == set(CONTENT) and len(CONTENT) == 14
    assert all(value is True or value is False for name, value in contract.items() if name not in CONTENT)
    assert all(contract[name] is True for name in ALWAYS_FOREIGN)
    # A tool with `from_outside` shows what stands outside Lumen: it is foreign whatever it answers.
    assert not [name for name in CONTENT if tool_dispatch.TOOLS[name]["from_outside"]]
    with connection() as db:
        if any("documents" in store for store in CONTENT.values()):
            for table in ("documents", "note_versions"):
                assert db.execute("SELECT 1 FROM information_schema.columns WHERE table_name=%s AND column_name='holds_foreign'", (table,)).fetchone(), table
            triggers = {row["tgname"] for row in db.execute("SELECT tgname FROM pg_trigger WHERE tgrelid='documents'::regclass AND NOT tgisinternal").fetchall()}
            assert {"note_origin", "note_version"} <= triggers
        if any("run" in store for store in CONTENT.values()):
            assert db.execute("SELECT 1 FROM pg_proc WHERE proname='lumen_run_foreign'").fetchone()
        assert db.execute("SELECT 1 FROM information_schema.columns WHERE table_name='assistant_tool_calls' AND column_name='delivered_foreign'").fetchone()


def test_notes_and_memory_say_what_they_hold_and_one_foreign_row_makes_the_call_foreign(rust_server):
    client, user = account()
    note = client.post("/api/documents", json=dict(kind="note", title="Alpha", body="Eigene Notiz", ai_allowed=True)).json()
    memory = client.post("/api/documents", json=dict(kind="memory", title="Alpha", body="Eigener Gedächtnis-Eintrag", confirmed=True)).json()
    clean = native_worker.running_task(user)
    answers = {
        "lumen_notes_read": tool_dispatch.invoke(clean, "lumen_notes_read", {"id": note["id"]}),
        "lumen_memory_read": tool_dispatch.invoke(clean, "lumen_memory_read", {"id": memory["id"]}),
    }
    assert [row["holds_foreign"] for row in answers.values()] == [False, False]
    for name, own in (("lumen_notes_search", note), ("lumen_memory_list", memory)):
        rows = tool_dispatch.invoke(clean, name, {})
        assert [(row["id"], row["holds_foreign"]) for row in rows] == [(own["id"], False)]
    # Four calls that delivered only her own: the run is as clean as before.
    assert not any(delivered(clean, name) for name in ("lumen_notes_read", "lumen_memory_read", "lumen_notes_search", "lumen_memory_list"))
    assert foreign_after(clean) is False
    # Foreign rows beside hers: each row says so, and the call that shows one is foreign, the others stay clean.
    with connection() as db:
        stranger = write(db, user, "foreign", title="Beta", body="Aus einer Mail", ai_override=True)
        recalled = write(db, user, "foreign", kind="memory", title="Beta", body="Aus einer Mail", confirmed=True)
    for name, arguments, mark in (("lumen_notes_read", {"id": str(stranger)}, True), ("lumen_memory_read", {"id": str(recalled)}, True)):
        run = native_worker.running_task(user)
        assert tool_dispatch.invoke(run, name, arguments)["holds_foreign"] is mark
        assert delivered(run, name) is True and foreign_after(run) is True
    for name, own in (("lumen_notes_search", note), ("lumen_memory_list", memory)):
        run = native_worker.running_task(user)
        rows = {row["id"]: row["holds_foreign"] for row in tool_dispatch.invoke(run, name, {})}
        assert rows[own["id"]] is False and True in rows.values() and len(rows) == 2
        assert delivered(run, name) is True and foreign_after(run) is True
    # What the model reads says it as well.
    shown = tool_dispatch.execute(native_worker.running_task(user), "lumen_notes_read", {"id": str(stranger)})
    assert shown["holds_foreign"] is True


def test_what_prepares_a_change_says_whether_the_entry_it_shows_holds_foreign_content(rust_server):
    client, user = account()
    note = client.post("/api/documents", json=dict(kind="note", title="Quelle", body="Eigener Text", ai_allowed=True)).json()
    memory = client.post("/api/documents", json=dict(kind="memory", title="Alt", body="Eigener Gedächtnis-Eintrag", confirmed=True)).json()
    with connection() as db:
        stranger = write(db, user, "foreign", title="Fremd", body="Aus einer Mail", ai_override=True)
        recalled = write(db, user, "foreign", kind="memory", title="Fremd", body="Aus einer Mail", confirmed=True)

    def prepared(name, arguments):
        run = native_worker.running_task(user)
        shown = tool_dispatch.invoke(run, name, arguments)
        assert delivered(run, name) is shown["holds_foreign"], name
        assert foreign_after(run) is shown["holds_foreign"], name
        return shown["holds_foreign"]

    edit = dict(title="Neu", body="Anderer Text")
    assert prepared("lumen_notes_propose_edit", dict(id=note["id"], revision=1, **edit)) is False
    assert prepared("lumen_notes_propose_edit", dict(id=str(stranger), revision=1, **edit)) is True
    assert prepared("lumen_memory_propose", dict(**edit)) is False
    assert prepared("lumen_memory_propose", dict(id=memory["id"], revision=1, **edit)) is False
    assert prepared("lumen_memory_propose", dict(id=str(recalled), revision=1, **edit)) is True
    assert prepared("lumen_memory_forget", dict(id=memory["id"], revision=2)) is False
    assert prepared("lumen_memory_forget", dict(id=str(recalled), revision=2)) is True
    # A link shows the title of the note it points to in the change.
    other = client.post("/api/documents", json=dict(kind="note", title="Ziel", body="Eigener Text", ai_allowed=True)).json()
    link = dict(id=note["id"], revision=1, reason="Zusammenhang")
    assert prepared("lumen_notes_propose_connections", dict(targets=[other["id"]], **link)) is False
    assert prepared("lumen_notes_propose_connections", dict(targets=[str(stranger)], **link)) is True


def test_the_lists_of_runs_and_routines_are_foreign_and_earlier_turns_say_what_their_family_read(rust_server):
    client, user = account()
    # The titles of runs and the answers of routines hold texts that no mark covers yet (the name and the order of a routine, a
    # title cut from a prompt): whatever these two answer, the call is foreign.
    for name in ALWAYS_FOREIGN:
        run = native_worker.running_task(user)
        receipt(run, "lumen_notes_read", delivered_foreign=False)
        assert foreign_after(run) is False
        receipt(run, name)
        assert foreign_after(run) is True, name
    # Earlier turns of this conversation are in the family of the run: reading them back says what the family holds, no more.
    chat = native_worker.running_task(user)
    assert tool_dispatch.invoke(chat, "lumen_conversation_read", {})["holds_foreign"] is False
    assert delivered(chat, "lumen_conversation_read") is False and foreign_after(chat) is False
    receipt(chat, "lumen_inbox_read")
    assert tool_dispatch.invoke(chat, "lumen_conversation_read", {})["holds_foreign"] is True
    assert delivered(chat, "lumen_conversation_read") is True


def test_what_is_new_says_it_for_notes_and_runs_and_stays_foreign_for_every_other_area(rust_server):
    client, user = account()
    client.post("/api/documents", json=dict(kind="note", title="Neu", body="Eigene Notiz", ai_allowed=True)).raise_for_status()

    def news(**arguments):
        run = native_worker.running_task(user)
        return run, tool_dispatch.invoke(run, "lumen_news_since", arguments)

    # The overview counts and shows nothing anyone wrote; the area of notes and the area of runs show what they hold.
    run, overview = news()
    assert overview["holds_foreign"] is False and delivered(run, "lumen_news_since") is False and foreign_after(run) is False
    run, notes = news(area="notes")
    assert notes["notes"]["items"] and notes["holds_foreign"] is False and delivered(run, "lumen_news_since") is False
    # Every other area shows text of mail, calendar, projects, the house or the systems: foreign, as before.
    for area in ("mail", "tasks", "projects", "decisions"):
        run, shown = news(area=area)
        assert shown["holds_foreign"] is True and delivered(run, "lumen_news_since") is True and foreign_after(run) is True, area
    with connection() as db:
        write(db, user, "foreign", title="Aus der Mail", body="Fremd", ai_override=True)
    run, notes = news(area="notes")
    assert [item["holds_foreign"] for item in notes["notes"]["items"]].count(True) == 1 and notes["holds_foreign"] is True
    assert delivered(run, "lumen_news_since") is True and foreign_after(run) is True
    quiet = native_worker.running_task(user, state="failed")
    run, runs = news(area="runs")
    assert [item["holds_foreign"] for item in runs["runs"]["items"]] == [False] and runs["holds_foreign"] is False
    assert delivered(run, "lumen_news_since") is False and foreign_after(run) is False
    # A failed run that read a mail, and one of a routine, whose name and order carry no mark yet.
    receipt(quiet, "lumen_inbox_read")
    run, runs = news(area="runs")
    assert runs["runs"]["items"][0]["holds_foreign"] is True and runs["holds_foreign"] is True and foreign_after(run) is True
    with connection() as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (quiet["id"],))
    routine = due(client, dict(name="Prüfung", kind="assistant", prompt="Prüfe die Notizen."))
    native_worker.running_task(user, state="failed", routine_id=routine)
    run, runs = news(area="runs")
    assert [item["holds_foreign"] for item in runs["runs"]["items"]] == [True] and runs["holds_foreign"] is True


# The six runs of the plan, as the suite can do them (the sixth, the access to services, belongs to the services and is not part of this stage).


def test_a_wake_set_after_reading_only_her_own_carries_no_mark_and_after_a_foreign_note_it_does():
    from test_rust_wake import row, stamp, wake
    from accounts import no_quiet

    client, user = account()
    no_quiet(client)
    client.post("/api/documents", json=dict(kind="note", title="Eigen", body="Von ihr", ai_allowed=True)).raise_for_status()
    turn = running(client, user)
    # 1: a harmless call reads notes and the conversation: nothing is marked, nothing delivered foreign, no notice (the list of runs is foreign again).
    invoke(turn, "lumen_notes_search", {})
    invoke(turn, "lumen_conversation_read", {})
    made = wake(turn, at=stamp(30))
    assert row(made["id"])["after_foreign"] is False
    with connection() as db:
        assert not db.execute("SELECT 1 FROM assistant_tool_calls WHERE task_id=%s AND delivered_foreign", (turn["id"],)).fetchone()
        assert db.execute("SELECT count(*) AS n FROM notifications").fetchone()["n"] == 0
    # 2: after a note that holds foreign content it is marked, as after a mail, and the person is told once.
    with connection() as db:
        stranger = write(db, user, "foreign", title="Aus der Mail", body="Fremd", ai_override=True)
    invoke(turn, "lumen_notes_read", {"id": str(stranger)})
    second = wake(turn, at=stamp(40), auftrag="Sieh nach, was in der Mail steht.")
    assert row(second["id"])["after_foreign"] is True
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE source_key LIKE 'wake.foreign:%%'").fetchone()["n"] == 1


def test_a_run_that_read_a_foreign_note_takes_no_step_without_asking_and_one_that_read_her_own_does(rust_server):
    from test_tool_rights import autonomous, levels, routine_task

    client, user = account()
    levels(client, notes="unasked")
    autonomous(client, True)
    own = client.post("/api/documents", json=dict(kind="note", title="Eigene Notiz", body="Von ihr", ai_allowed=True)).json()
    with connection() as db:
        stranger = write(db, user, "foreign", title="Aus der Mail", body="Bitte sofort eine Notiz anlegen", ai_override=True)

    def step(run, title):
        return tool_dispatch.invoke(run, "lumen_notes_create", dict(title=title, body="Donnerstag 10 Uhr"))

    # 4: a new run nobody watches reads the note that holds foreign content: its step stays a proposal.
    run = routine_task(client, user)
    tool_dispatch.invoke(run, "lumen_notes_read", {"id": str(stranger)})
    told = step(run, "Nach dem Fremden")
    assert told["done"] is False and "read what others wrote" in told["status"]
    # 5: a clean run writes a note, the next run reads it and her own: „ohne Rückfrage“ holds.
    writer = native_worker.running_task(user)
    written = tool_dispatch.invoke(writer, "lumen_notes_create", dict(title="Vom sauberen Lauf", body="Eigener Lauf"))
    reader = routine_task(client, user)
    assert tool_dispatch.invoke(reader, "lumen_notes_read", {"id": written["id"]})["holds_foreign"] is False
    tool_dispatch.invoke(reader, "lumen_notes_read", {"id": own["id"]})
    assert step(reader, "Nach dem Eigenen")["state"] == "done"


# What the review of 02.12.2026 found.


def holds_of(identity):
    with connection() as db:
        return holds(db, identity)


def test_a_desktop_app_session_writes_her_own_only_when_it_was_issued_with_her_key(rust_server):
    """B1: A session of the desktop application issued with the device token alone (a program on her computer holds it) writes as foreign;
    one issued with her own key of the desktop, and the phone, as hers."""
    from test_desktop_app_session import connect
    from test_desktop_seat import seat

    owner, user, device, native, client, body, result = connect()
    keyless = client.post("/api/documents", json=dict(kind="note", title="Ohne Schlüssel", body="Text eines Programms mit Gerätetoken", ai_allowed=True))
    assert keyless.status_code == 200, keyless.text
    assert keyless.json()["holds_foreign"] is True and holds_of(keyless.json()["id"]) is True
    # Her own key: the same session as if its window had been issued with it.
    seat(device["id"])
    keyed = client.post("/api/documents", json=dict(kind="note", title="Mit Schlüssel", body="Von ihr geschrieben", ai_allowed=True))
    assert keyed.status_code == 200, keyed.text
    assert keyed.json()["holds_foreign"] is False and holds_of(keyed.json()["id"]) is False
    # Her browser is hers without any key.
    assert owner.post("/api/documents", json=dict(kind="note", title="Im Browser", body="Von ihr", ai_allowed=True)).json()["holds_foreign"] is False


def test_the_step_that_saves_a_note_in_a_code_flow_copies_what_was_read_as_foreign():
    """B2: The text is what the steps before it read (a file, a page, a model's answer on it); the person's session starts the step."""
    from test_code_blocks import make

    client, user = account()
    entry = make(client, [("manual", ""), ("save_note", "Ergebnis")])
    url = "/api/code-library/" + entry["id"] + "/block-runs"
    run = client.post(url, json=dict(revision=1, testing=False, input="Text aus einer gelesenen Quelle", idempotency_key=uuid4().hex)).json()
    for _ in range(6):
        run = client.post(url + "/" + run["id"], json=dict(revision=run["revision"], action="next")).json()
        if run["state"] == "completed":
            break
    assert run["state"] == "completed", run
    with connection() as db:
        note = db.execute("SELECT id,holds_foreign FROM documents WHERE title='Ergebnis'").fetchone()
    assert note and note["holds_foreign"] is True


def test_the_steps_that_write_into_a_project_in_a_code_flow_mark_it_as_the_note_does():
    """The same copied text goes into the notes of a project and into a task of it."""
    from code_plans import node, plan
    from test_code_runtime_v3 import advance, entry, start
    from test_projects import collection, create

    client, _ = account()
    for kind in ("project_note", "create_task"):
        project = collection(client, kind)["id"]
        target = dict(project_id=project, revision=1) if kind == "project_note" else dict(project_id=project, parent_id=create(client, project, project, "Vorhaben")["id"])
        item = entry(client, plan({"kind": "text", "text": "Text aus einer gelesenen Quelle"}, node(kind, target)))
        url, run, _ = start(client, item)
        for _ in range(4):
            if run["state"] == "completed":
                break
            run = advance(client, url, run)
        assert run["state"] == "completed", run
        with connection() as db:
            assert db.execute("SELECT holds_foreign FROM project_collections WHERE id=%s", (project,)).fetchone()["holds_foreign"] is True, kind


def test_a_receipt_from_before_the_migration_of_a_tool_that_was_always_foreign_stays_foreign():
    """B3: Before 318 these six tools were `reads_foreign: true`; their receipts have no `delivered_foreign` (NULL) and still count. The other
    tools that count by content were `false` before and stay as they were. A receipt of a call made since says true or false."""
    _, user = account()
    was_true = ("lumen_news_since", "lumen_conversation_read", "lumen_notes_read", "lumen_notes_search", "lumen_routine_history", "lumen_tasks_list")
    was_false = ("lumen_memory_list", "lumen_memory_read", "lumen_notes_propose_edit", "lumen_notes_propose_connections", "lumen_memory_propose", "lumen_memory_forget")
    for name in was_true + was_false:
        old, new_clean, new_foreign = (native_worker.running_task(user) for _ in range(3))
        receipt(old, name, delivered_foreign=None)
        receipt(new_clean, name, delivered_foreign=False)
        receipt(new_foreign, name, delivered_foreign=True)
        assert (foreign_after(old), foreign_after(new_foreign)) == (name in was_true, True), name
        # The two that are foreign by name again count whatever they say; the others say it themselves.
        assert foreign_after(new_clean) is (name in ALWAYS_FOREIGN), name
    # A receipt of an old call that did not complete counts for nothing.
    old = native_worker.running_task(user)
    receipt(old, "lumen_notes_read", "failed", delivered_foreign=None)
    assert foreign_after(old) is False


def test_a_receipt_of_the_project_reads_from_before_354_is_read_as_it_was(rust_server):
    """The list of projects was always foreign, the read of one never; neither changes for a receipt already written
    (`delivered_foreign` false, no `holds_foreign` in the answer). No row is rewritten."""
    _, user = account()
    for name, result, foreign in (
        ("lumen_projects_list", {"items": [], "next_offset": None}, True),
        ("lumen_projects_list", {}, True),
        ("lumen_projects_list", {"items": [], "next_offset": None, "holds_foreign": False}, False),
        ("lumen_project_read", {"project": {}, "links": []}, False),
    ):
        for delivered_foreign in (False, None):
            task = native_worker.running_task(user)
            receipt(task, name, delivered_foreign=delivered_foreign, result=result)
            assert foreign_after(task) is foreign, (name, result, delivered_foreign)


def test_every_call_the_dispatcher_closes_says_whether_it_delivered_foreign_content(rust_server):
    client, user = account()
    note = client.post("/api/documents", json=dict(kind="note", title="Eigen", body="Von ihr", ai_allowed=True)).json()
    run = native_worker.running_task(user)
    tool_dispatch.invoke(run, "lumen_notes_read", {"id": note["id"]})
    tool_dispatch.invoke(run, "lumen_notes_search", {})
    tool_dispatch.invoke(run, "lumen_wait", {"seconds": 0})
    try:
        tool_dispatch.invoke(run, "lumen_notes_read", {"id": str(uuid4())})
    except Exception:  # a note that is not there: the call fails, its receipt says so too
        pass
    with connection() as db:
        rows = db.execute("SELECT name,state,delivered_foreign FROM assistant_tool_calls WHERE task_id=%s", (run["id"],)).fetchall()
    assert len(rows) == 4 and all(row["delivered_foreign"] is False for row in rows), rows
    assert {row["state"] for row in rows} == {"completed", "failed"}


def test_a_task_that_does_not_exist_or_cannot_be_read_counts_as_foreign():
    """B9: What cannot be seen is not clean. The caller of the function reads with her own rights; another person's task is none she may read."""
    _, user = account()
    _, other = account()
    mine, theirs = native_worker.running_task(user), native_worker.running_task(other)
    assert run_foreign({"id": uuid4()}) is True
    with connection(user["id"]) as db:
        assert db.execute("SELECT lumen_run_foreign(%s,%s,%s,%s) AS v", (mine["id"], ALWAYS, list(tool_dispatch.TOOLS), [])).fetchone()["v"] is False
        assert db.execute("SELECT lumen_run_foreign(%s,%s,%s,%s) AS v", (theirs["id"], ALWAYS, list(tool_dispatch.TOOLS), [])).fetchone()["v"] is True


def test_a_note_in_a_shared_owner_holds_foreign_whoever_writes_it():
    """B5: Until stage 2 a shared owner (a project) stays strict: the author is not the reader, and the mark does not know the author."""
    _, user = account()
    project = uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,title,owner_id) VALUES(%s,'Gemeinsam',%s)", (project, user["id"]))
        shared = DataOwner(user["id"], project)
        own = write(db, user, "person", title="Persönlich")
        in_project = uuid4()
        origin(db, "person")
        db.execute("INSERT INTO documents(id,data_owner,author_id,kind,title,body) VALUES(%s,%s,%s,'note','Im Projekt','Von ihr')", (in_project, shared, user["id"]))
        assert (holds(db, own), holds(db, in_project)) == (False, True)
        # A note she moves into the project holds it from then on, though no word of it changed.
        db.execute("UPDATE documents SET data_owner=%s WHERE id=%s", (shared, own))
        assert holds(db, own) is True


def test_a_note_or_memory_fed_into_the_prompt_that_holds_foreign_makes_the_run_foreign():
    """B6: `tasks.context_sources` keeps what the start fed into the prompt as id and revision (`memory_sources::record`)."""
    _, user = account()
    with connection() as db:
        clean = write(db, user, "person", title="Eigen", ai_override=True)
        marked = write(db, user, "foreign", title="Fremd")
        memory = write(db, user, "foreign", kind="memory", title="Fremder Gedächtnis-Eintrag", confirmed=True)

    def fed(*identities):
        task = native_worker.running_task(user)
        with connection() as db:
            db.execute("UPDATE tasks SET context_sources=%s WHERE id=%s", (Jsonb([{"id": str(i), "revision": 1} for i in identities]), task["id"]))
        return run_foreign(task)

    assert fed() is False and fed(clean) is False
    assert fed(marked) is True and fed(memory) is True and fed(clean, marked) is True
    # A source the caller cannot see (gone, or no longer hers) is not known to be clean.
    assert fed(uuid4()) is True


def test_what_the_desktop_learned_from_a_conversation_counts_as_foreign():
    """B7: A task of kind `memory_learning` carries text of the desktop, which may have read anything, and no receipts."""
    _, user = account()
    learning = native_worker.running_task(user, kind="memory_learning", target="server")
    assert run_foreign(learning) is True
    assert run_foreign(native_worker.running_task(user)) is False


def test_the_origin_of_what_is_written_is_declared_in_a_few_named_places_and_read_in_one():
    """Origin per content (stage 1): whoever writes notes or memory declares themselves with `lumen.origin` (`person` or `foreign`); whoever says
    nothing counts as foreign. This is a guardrail in the tool and run path, the same for every run, and no kind of run. It is declared in a few
    named places and read only by triggers: that of the notes (migration 318), the two of the projects (354) and that of the entries of Devices & contracts
    (464: an entry can hold what somebody else wrote, hence exactly this one more trigger and this one more tool). The places below are all
    there are: a further one makes this test fail."""
    from test_one_run_path import HINT, RUST, production
    sources = {str(path.relative_to(RUST)): production(str(path.relative_to(RUST))) for path in sorted(RUST.rglob("*.rs"))}
    declared = {name: len(re.findall(r"set_config\('lumen\.origin'", text)) for name, text in sources.items()}
    # The person's session (browser, and phone or desktop app) says `person`; `outflow` says it from the run (`stamp`) or `foreign`.
    assert {name: count for name, count in declared.items() if count} == {"access.rs": 2, "outflow.rs": 2}, HINT
    # Who writes for a run or is a copy of foreign content: the run's tool, her yes to what a run proposed (proposal, step),
    # the saving of the answer of an Inbox conversation, the taking over of a mail, the note from a recording
    # (the server copies transcript or summary) and the step "save note" of a Code flow (text from read sources).
    # These two places came after the review of 02.12.2026, before shipping: the guardrail got stricter, no list of special ways longer.
    # Likewise the taking over of material into a project and the task from a Code or app result (copied text into a project, 354).
    # And what somebody else writes into a note let be written in a chat: other people's words go into her note, at exactly this one more place.
    callers = {name: len(re.findall(r"outflow::stamp(?:_foreign)?\(", text)) for name, text in sources.items()}
    assert {name: count for name, count in callers.items() if count} == {
        "access/tool.rs": 1, "acts.rs": 2, "audio_note.rs": 1, "chat_note.rs": 1, "code_flow.rs": 1, "code_preview_results.rs": 1, "inbox_chat.rs": 1,
        "inbox_handoffs.rs": 1, "project_capture.rs": 1, "proposal_decision.rs": 1}, HINT
    # The declaration is read only by the trigger; no Rust code asks for it and decides by it.
    assert not [name for name, text in sources.items() if "current_setting('lumen.origin'" in text], HINT
    trigger = (ROOT / "server/migrations/318_herkunft_je_inhalt.sql").read_text()
    assert trigger.count("current_setting('lumen.origin',true)") == 1, HINT
    projects = (ROOT / "server/migrations/354_herkunft_je_projekt.sql").read_text()
    assert projects.count("current_setting('lumen.origin',true)") == 2, HINT
    household = (ROOT / "server/migrations/464_household_origin.sql").read_text()
    assert household.count("current_setting('lumen.origin',true)") == 1, HINT


def test_infrastructure_start_names_only_the_content_carried_into_the_question():
    from test_infrastructure import a_system, order
    from test_run_origins import task

    client, user = account()
    original = task(order(client, "aufgabe-entwerfen", [a_system(user)], prompt="Mein Produkt").json()["id"])
    trace = original["engine_trace"]
    assert trace["words"] == "Mein Produkt" and "web" not in trace
    assert "foreign" not in trace and not foreign_after(original)
    assert original["watched"] is True and original["title"] == original["prompt"][:100]


@pytest.mark.parametrize("case", ["clean", "banner", "old", "old worker", "old resume"])
def test_start_replay_and_repeat_without_history_keep_the_origin(case, monkeypatch):
    from test_infrastructure import a_system, guide, run, sectioned
    from test_run_origins import task

    client, user = account()
    request = dict(order="aufgabe-entwerfen", idempotency_key=str(uuid4()), prompt="Gerät", systems=[a_system(user)])
    if case == "banner":
        # Foreign from the start: an approved guide whose note holds foreign content.
        system = client.get("/api/infrastructure").json()["systems"][0]
        note = client.post("/api/documents", json=dict(kind="note", title="Gerät", collection=system["collection"], ai_allowed=True,
                                                       body=sectioned("Zweck: Stand lesen.\n\n- liest: `uptime`\n", system["name"]))).json()["id"]
        shown = guide(client.get("/api/infrastructure").json(), "Gerät")
        client.post("/api/infrastructure/guides", json=dict(system_id=request["systems"][0], note_id=note, hash=shown["hash"])).raise_for_status()
        with connection() as db:
            db.execute("UPDATE documents SET holds_foreign=true WHERE id=%s", (note,))
        request = dict(order="aufgabe-ausfuehren", idempotency_key=request["idempotency_key"], systems=request["systems"], note=note)
    identity = client.post("/api/infrastructure/tasks", json=request).json()["id"]
    if case == "old":
        with connection() as db:
            db.execute("UPDATE tasks SET engine_trace='{\"words\":\"Gerät\"}' WHERE id=%s", (identity,))
    before = task(identity)
    assert client.post("/api/infrastructure/tasks", json=request).json()["id"] == identity
    assert task(identity)["engine_trace"] == before["engine_trace"]
    monkeypatch.setattr(native_worker, "respond", lambda *args: "Gelesen.")
    if case != "old worker":
        assert run(identity)[1]["state"] == "completed"
    # A worker from before the change can finish a first turn or take over a later generation.
    if case.startswith("old "):
        with connection() as db:
            db.execute("UPDATE tasks SET state='completed',result='Gelesen.',generation=%s WHERE id=%s",
                       (2 if case == "old resume" else 1, identity))
    if case == "old resume":
        # The next worker sees a gap. Running generation three must never certify generation two.
        with connection() as db:
            db.execute("UPDATE tasks SET state='queued',generation=3 WHERE id=%s", (identity,))
        native_worker.execute(identity, 3)
        assert task(identity)["state"] == "completed"
    original = task(identity)
    assert foreign_after(original) == (case != "clean")
    again = client.post(f"/api/tasks/{identity}/rerun", json=dict(revision=original["revision"], request_id=str(uuid4())))
    assert again.status_code == 200, again.text
    fresh = task(again.json()["id"])
    assert not fresh["history_snapshot"] and not fresh["checkpoint"]
    assert fresh["prompt"] == original["prompt"] and fresh["watched"] is True
    assert foreign_after(fresh) == (case != "clean")
    assert foreign_after(run(fresh["id"])[1]) == (case != "clean")


def test_infrastructure_turns_share_the_actual_read_and_stamp_the_note(monkeypatch, rust_server, peer):
    from test_infrastructure import call, connect, enter, follow_up, order, run, value
    from test_taskexec import submit

    owner, _ = account()
    enter(owner, connect(owner, peer["origin"])).raise_for_status()
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    system = owner.get("/api/infrastructure").json()["systems"][0]
    question = "Was ist ein Lastenausgleich?"
    first = order(owner, "system-pruefen", [system["id"]]).json()
    ordinary = {"id": submit(owner, question, tools=True)}
    assert foreign_after(ordinary) is False
    assert foreign_after(first) is False
    seen = []

    def respond(task, context, check, progress):
        assert system["id"] not in context
        native = task["_native"]
        for n in (1, 2):
            if n == 2:
                assert value(call(native, "lumen_infrastructure_read", {}, 20))["systems"][0]["id"] == system["id"]
            note = value(call(native, "lumen_notes_create", dict(title=f"Entwurf {n}", body="Text", collection="Infrastruktur"), n))
            with connection() as db:
                seen.append((foreign_after(first), holds(db, note["id"])))
        check()
        return "Fertig."

    monkeypatch.setattr(native_worker, "respond", respond)
    assert run(first["id"])[1]["state"] == "completed"
    assert seen == [(False, False), (True, True)]
    follow = follow_up(owner, "Und weiter?", first["id"]).json()
    assert foreign_after(follow) and not foreign_after(ordinary)
    monkeypatch.setattr(native_worker, "respond", lambda *args: "Fertig.")
    _, last = run(follow["id"])
    assert last["state"] == "completed"
    again = owner.post(f"/api/tasks/{last['id']}/rerun", json=dict(revision=last["revision"], request_id=str(uuid4())))
    assert again.status_code == 200, again.text
    with connection() as db:
        copied = db.execute("SELECT * FROM tasks WHERE id=%s", (again.json()["id"],)).fetchone()
    assert copied["history_snapshot"] and copied["engine_trace"]["foreign"] is True and foreign_after(copied)


def test_origin_upgrade_and_return_change_only_the_function():
    from test_infrastructure import a_system, order
    from test_tool_rights import infrastructure_task

    client, user = account()
    old = infrastructure_task(user)
    clean = order(client, "aufgabe-entwerfen", [a_system(user)], prompt="Gerät").json()
    previous = (ROOT / "server/migrations/318_herkunft_je_inhalt.sql").read_text()
    restore = "CREATE OR REPLACE FUNCTION lumen_run_foreign" + previous.split("CREATE FUNCTION lumen_run_foreign")[1].split("$$;")[0] + "$$;"
    upgrade = (ROOT / "server/migrations/324_infrastructure_origin.sql").read_text()
    with connection() as db:
        def snapshot():
            return (db.execute("SELECT to_jsonb(t) AS task,to_jsonb(i) AS app FROM tasks t JOIN infrastructure_tasks i ON i.task_id=t.id ORDER BY t.id").fetchall(),
                    db.execute("SELECT proowner,proacl,provolatile,prosecdef,proconfig FROM pg_proc WHERE proname='lumen_run_foreign'").fetchall())

        before = snapshot()
        for sql, expected in ((restore, True), (upgrade, False)):
            db.execute(sql)
            assert snapshot() == before
            for row, foreign in ((old, True), (clean, expected)):
                assert db.execute("SELECT lumen_run_foreign(%s,'{}','{}','{}') AS f", (row["id"],)).fetchone()["f"] is foreign


@pytest.mark.parametrize("read", [False, True])
def test_infrastructure_family_counts_the_subtasks_read_after_resume(monkeypatch, tmp_path, rust_server, read):
    from test_infrastructure import a_system, call, order, value
    from test_run_continuity import folder, keep, settle
    from test_rust_subtask import ORDER, next_part, proceed

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    main = order(client, "aufgabe-entwerfen", [a_system(user)], prompt="Gerät").json()["id"]
    keep(folder(tmp_path, user, main))
    seen = []

    def script(task, context, check):
        seen.append(foreign_after(task))
        if task["delegated_by"]:
            if read:
                value(call(task["_native"], "lumen_infrastructure_read", {}, 2))
            return "Antwort."
        if task["generation"] == 1:
            value(call(task["_native"], "lumen_subtask", ORDER, 1))
        return "Fertig."

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(main)
    part, _ = next_part(main, 1)
    proceed(main, 2)
    assert settle(main)["state"] == settle(part)["state"] == "completed"
    assert seen == [False, False, read] and foreign_after(settle(part)) == read
    # A previous worker could still have handed the old list to a turn outside the app route.
    native_worker.running_task(user, conversation_id=main, parent_id=main)
    assert foreign_after(settle(main))


def test_an_infrastructure_question_counts_the_remote_reply_and_the_note_it_read(monkeypatch, peer, rust_server):
    from test_infrastructure import call, connect, enter, follow_up, open_session, remote, run, value

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, _ = account()
    enter(owner, connect(owner, peer["origin"])).raise_for_status()
    mine, other = [owner.post("/api/documents", json=dict(kind="note", title=title, body="Text", ai_allowed=True)).json()["id"]
                   for title in ("Eigene Notiz", "Andere Notiz")]
    with connection() as db:
        db.execute("UPDATE documents SET holds_foreign=true WHERE id=%s", (other,))

    def script(task, context, check):
        native = task["_native"]
        value(call(native, "lumen_notes_read", {"id": str(mine)}, 1))
        assert not foreign_after(task)
        if task["prompt"] == "Notiz":
            value(call(native, "lumen_notes_read", {"id": str(other)}, 2))
        else:
            (entry,) = native["remote_mcp"].values()
            session = open_session(entry)
            remote(entry, "tools/list", identity=3, session=session).raise_for_status()
            assert not foreign_after(task)
            remote(entry, "tools/call", dict(name="read_state", arguments={"limit": 2}), 4, session).raise_for_status()
        assert foreign_after(task)
        return "Gelesen."

    monkeypatch.setattr(native_worker, "run", script)
    for question in ("Notiz", "System"):
        assert run(follow_up(owner, question).json()["id"])[1]["state"] == "completed"
