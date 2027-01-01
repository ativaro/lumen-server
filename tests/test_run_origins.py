"""Who started a task decides whether the person watches it, and in whose name it runs (`rust/src/task_create.rs`).

`tasks.watched` is written once, when the task is created, and only where the person herself starts it in a
signed-in session and sees it run (a message in a conversation over the web, the desktop application or
the phone). Every other way a task begins leaves it unwatched. `tasks.initiator_id` names the person who
started it; where that is not the person whose rights the run works with (a member who asks in someone's
shared Infrastruktur Bestand), the run gets only what belongs to both.

`tasks.asked` says who began it: the person, or a program in her name (true, also the default of the column and of
every row written before it), or Lumen on its own (false: a clock, an event, a wake, a routine, a schedule). It is
written in the same place as `watched`, from the same `Start`, and read by the standard lists (`task_read::listed!`).
"""
import re
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

import native_worker
import tool_dispatch

from database import connection
from gateway_app import app
from test_auth import account
from test_infrastructure import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_tool_rights import CHANGING, names, refused

RUST = Path(__file__).resolve().parents[1] / "rust/src"

# Every way a task begins, and whether the person watches it run. A new way is a new line here, with its reason.
INSERTS = {
    "task_create.rs": 2,       # the one door of conversations, and `queue` (a project question, a saved tool, a flow step): classified per caller by `Start` (below)
    "routine_jobs.rs": 1,      # a routine's clock, an event, a webhook, „Jetzt ausführen“: nobody watches
    "inbox_calendar.rs": 1,    # a mail analysis: no tools; she asked for it, or Lumen checks the mail that arrived (`Start`)
    "compose_pdf.rs": 1,       # a job without a model run
    "photo_submit.rs": 1,      # a job without a model run
    "translate.rs": 1,         # a job without a tool run: her translation, a draft she asked for, and an automation step's own run (`block:`): `Start` says which
    "wake.rs": 1,              # a woken run (`wake::publish`): it continues its conversation, nobody watches (`tasks.watched` stays false), its text is Lumen's, not the person's (`engine_trace.woken`)
}
# `Start::Person` (hers: asked, watched when she sits at it) and `Start::Clock` (Lumen's own: not asked, not watched) per
# file: (person, clock). A file that inserts a task and names no `Start` is a job the person starts and no model runs;
# it keeps the default of `asked` (below).
STARTS = {
    # task_create.rs: a message (submit, also the reply to a notice), a repeat, an Inbox handoff and chat, a Code
    # turn and Code authoring: the person starts and sees them (6); `mark` writes `asked` from it (1). A routine, the audio
    # tool's child task and a subtask a run hands work to are the server's own (3): not asked, never watched. A question
    # about the systems is a message like any other.
    "task_create.rs": (7, 3),
    # What the Infrastructure app begins says who began it: her own button is hers like her typed question; the window of
    # a Dauerfreigabe and a member's button are not (`infrastructure.rs`), nor is the run for a threshold or an event, or
    # the report of a Störfall.
    "infrastructure.rs": (1, 2),
    "infrastructure_metrics.rs": (0, 1),
    "infrastructure_incidents.rs": (0, 1),
    "translate.rs": (1, 0),               # the translation she asks for
    "code_block_runs.rs": (3, 0),         # the draft of an automation she describes
    "code_flow.rs": (0, 1),               # the step of an automation that asks the model (`block:`): its trigger starts it
    "inbox_calendar.rs": (1, 1),          # the analysis she asks for / the check of mail that arrived
    "routine_jobs.rs": (0, 1),            # a routine's clock, an event, a webhook
    "wake.rs": (0, 1),                    # a wake of Lumen's own
    "task_rerun.rs": (1, 1),              # „Wiederholen“: the same kind of start as the original
    "project_question.rs": (1, 0),        # a question in a project conversation
    "chat.rs": (1, 0),                    # „@Lumen“ in a chat and „Nur ich“: the question she writes, browser only (`chat::begin`)
    "project_code.rs": (1, 0),            # the person starts a Code action of a project task
    "code_v3.rs": (0, 3),                 # a step of an automation, tested or run: its trigger starts it, nobody watches
}
# Jobs the person starts without a model run: they never begin a task on their own, `asked` stays at its default (true).
BY_DEFAULT = {"compose_pdf.rs", "photo_submit.rs"}


def counted(pattern, suffix="*.rs", root=RUST):
    found = {}
    for path in sorted(root.rglob(suffix)):
        text = path.read_text().split("#[cfg(test)]\nmod tests {")[0]  # `mod tests;` can stand above the code
        n = len(re.findall(pattern, text))
        if n:
            found[path.name] = n
    return found


def test_every_way_a_task_begins_is_classified():
    # Any spelling of the insert, SQL built with `format!` and SQL in migrations: a way that is not in the table fails here.
    spelled = r"(?i)INSERT\s+INTO\s+(?:public\.)?\"?tasks\"?\s*\("
    assert counted(spelled) == INSERTS
    assert counted(r"(?i)INSERT\s+INTO\s*(?:\{|\"\s*\+|\"\s*,)") == {}, "SQL whose table is built at run time"
    assert counted(spelled, "*.sql", RUST.parent.parent / "server/migrations") == {}
    assert counted(spelled, "*.sql") == {}
    assert counted(r"(?i)\bINTO\s+tasks\b(?!\s*\()") == {}, "an insert without a column list"
    person, clock = counted(r"Start::Person\b"), counted(r"Start::Clock\b")
    assert {name: (person.get(name, 0), clock.get(name, 0)) for name in set(person) | set(clock)} == STARTS
    # A repeat of what she asked for and nobody watched stays unwatched: the two places that repeat, and `mark`.
    assert counted(r"Start::Unwatched\b") == {"task_create.rs": 1, "task_rerun.rs": 1}
    # Every way a task begins says who begins it, or is a job of hers that keeps the default.
    assert set(INSERTS) - set(STARTS) == BY_DEFAULT
    # Nothing but the creation of a task writes `watched` and `asked` (`mark`, from the one `Start`), and no insert names them.
    assert counted(r"(?i)SET\s+watched\s*=") == {"task_create.rs": 1}
    assert counted(r"(?i)UPDATE\s+tasks\s+SET[^\"]*\basked\s*=") == {"task_create.rs": 1}
    assert counted(r"(?i)INSERT\s+INTO\s+tasks\s*\([^)]*\basked\b") == {}
    for name in ("acts.rs", "tool_dispatch.rs"):
        text = (RUST / name).read_text()
        assert "AUTOMATIC" not in text and not re.search(r'starts_with\("[a-z-]+:"\)', text), name


def task(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def test_a_subtask_is_lumens_own_start_and_never_watched_whether_its_run_is_or_not():
    """A subtask reads and thinks, its run acts: `task_create::part` begins it with Lumen's own start (`Start::Clock`), so `mark` writes it as
    not asked and not watched, and nobody is its initiator."""
    client, user = account()
    for watched in (True, False):
        main = native_worker.running_task(user, watched=watched, tools_enabled=True)
        assert main["watched"] is watched
        tool_dispatch.invoke(main, "lumen_subtask", {"titel": "Prüfen", "auftrag": "Prüfe etwas."})
        with connection() as db:
            part = db.execute("SELECT asked,watched,initiator_id,device_key_missing FROM tasks WHERE delegated_by=%s", (main["id"],)).fetchone()
        assert part["asked"] is False and part["watched"] is False and part["initiator_id"] is None and part["device_key_missing"] is False


def test_the_desktop_application_is_watched_only_over_its_own_key_and_only_at_the_one_route():
    """The conversation of the desktop application sends the person's own key (`devices.seat_hash`, issued when she
    pairs); a program holds only the device token. One route takes the key, and nothing but the creation reads it."""
    # The sites that take the key: the task route (its input and its admission), the check of the task's model, and the
    # shared receiver of task decisions (a device session says yes only with her own key: `person_key`).
    # Deleting for good asks for it too (`purge/mod.rs person`): without her key a desktop session is refused.
    # On desktop the profile shows the role only with the person's key and grants nothing on that basis.
    # The desktop's line (`mcp_desktop`) looks the key up itself (`desktop_line`): only over her key does a desktop offer
    # the model of its computer and answer the requests for it; it creates no task and decides nothing.
    code = lambda pattern: {name: n for name, n in counted(pattern).items() if name != "tests.rs"}  # the contract test is no route
    assert code(r"\bbegin_seat\(") == {"access.rs": 1, "notes.rs": 1, "provider_models.rs": 1,
                                           "task_approvals.rs": 1, "task_create.rs": 1}, "a route that takes the desktop key"
    assert code(r"\bdesktop_line\(") == {"access.rs": 1, "mcp_desktop.rs": 1}, "a route that takes the desktop key"
    assert code(r"task_approvals::receiver\(") == {"proposal_api.rs": 3, "proposal_decision.rs": 1,
                                                   "service_decision.rs": 1, "tool_approval.rs": 1}
    assert code(r"\bperson_key\(") == {"access.rs": 1, "api.rs": 1, "auth_pairing.rs": 1, "mod.rs": 1, "task_approvals.rs": 1}
    # ...and the routes that confirm, release or send for her through a device or an app session of her desktop ask
    # for it first (`task_approvals::needs_key`): the two decisions of the bridge, the proposals of the Code app, the
    # release of a mail draft, the approval of a calendar change, the yes in a chat window to a chat message Lumen
    # wants to send (`tool_approval`), the yes or the way back of a held change (`acts::begin`), her service connections and
    # her yes to a call (`service_access::begin`): the chat
    # window holds what its device holds and reaches these too. Proton in Inbox asks the same way: before a pair is reserved or checked (`pool.rs`), its
    # sign-in page opens (`portal.rs`), its mail or calendar is connected (`inbox_bridge.rs`), its contacts are linked
    # (`contacts.rs`) or the managed account is removed (`inbox_accounts.rs`). A new such route is a new line here.
    # What lets another person in or counts for her runs asks for it too: confirming a memory (`memory_preferences.rs`,
    # `document_write.rs`), adding to a project (`project_members.rs`), sharing a calendar or a shared vault
    # (`calendar_shared.rs`, `vault_shared.rs`), adding to a group chat or letting someone manage it (`chat.rs`).
    # So does her answer to what a connected service asks back (`service_questions.rs`).
    assert code(r"\bneeds_key\(") == {"task_approvals.rs": 2, "tool_approval.rs": 1, "acts.rs": 1,
                                       "inbox_send.rs": 1, "calendar_proposals.rs": 1, "pool.rs": 1, "portal.rs": 1,
                                       "contacts.rs": 1, "inbox_accounts.rs": 1, "inbox_bridge.rs": 3,
                                       "service_access.rs": 1, "memory_preferences.rs": 1, "document_write.rs": 1,
                                       "project_members.rs": 1, "calendar_shared.rs": 2, "vault_shared.rs": 1,
                                       "chat.rs": 2, "service_questions.rs": 1}
    assert code(r"lumen\.seat\b") == {"access.rs": 4, "task_create.rs": 3}
    # The chat window has no scope of its own: it holds what its device holds, as a phone does.
    assert code(r"Scope::Held\b") == {}
    assert counted(r"\bcreate_by_program\(") == {"paired_tasks.rs": 1, "task_create.rs": 1}, "the MCP transport takes the device token alone"


def test_an_app_session_of_the_desktop_is_the_persons_only_when_issued_with_her_key(isolated_database, rust_server):
    """`Device::Desktop` is no longer watched by itself: the device token, which a program holds as well, can issue
    such a session too. Only a session whose ticket carried the person's own key of the desktop counts as hers."""
    from test_desktop_seat import app_session, asked, bearer, pair
    from test_project_collections import create

    client, user = account()
    desktop = pair(client)
    project = create(client, "Projekt")
    plain = asked(client, app_session(bearer(desktop["token"]), user, desktop)[0], project)
    assert plain["watched"] is False and plain["initiator_id"] is None
    hers = asked(client, app_session(bearer(desktop["seat_token"]), user, desktop)[0], project)
    assert hers["watched"] is True and hers["initiator_id"] == user["id"]


def test_the_desktop_application_over_its_own_key_is_a_start_the_person_watches(isolated_database, rust_server):
    client, user = account()
    started = client.post("/api/device-pairings", json=dict(name="Synthetic desktop")).json()
    desktop = TestClient(app).post("/bridge/pairings/approve", json=dict(id=started["id"], code=started["code"], seat=True)).json()
    over_key = TestClient(app, headers={"Authorization": "Bearer " + desktop["seat_token"]})
    over_token = TestClient(app, headers={"Authorization": "Bearer " + desktop["token"]})
    mine = over_key.post("/bridge/tasks", json=dict(prompt="Im Gespräch", idempotency_key=str(uuid4()))).json()
    assert task(mine["id"])["watched"] is True and task(mine["id"])["initiator_id"] == user["id"] and task(mine["id"])["asked"] is True
    # The same application's program (an MCP client holding the device token) is a paired device without a person:
    # nobody watches, but the program works in her name, so it is hers (`asked`).
    theirs = over_token.post("/bridge/tasks", json=dict(prompt="Vom Programm", idempotency_key=str(uuid4()))).json()
    assert task(theirs["id"])["watched"] is False and task(theirs["id"])["initiator_id"] is None and task(theirs["id"])["asked"] is True


def test_only_a_person_in_a_signed_in_session_starts_a_watched_task(isolated_database, rust_server):
    client, user = account()
    made = client.post("/api/tasks", json=dict(prompt="Hallo", idempotency_key=str(uuid4()))).json()
    row = task(made["id"])
    assert row["watched"] is True and row["initiator_id"] == user["id"] and row["asked"] is True
    # A follow-up and a repeat are the person's as well.
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='x' WHERE id=%s", (made["id"],))
    follow = client.post("/api/tasks", json=dict(prompt="Weiter", parent_id=made["id"], idempotency_key=str(uuid4()))).json()
    assert task(follow["id"])["watched"] is True and task(follow["id"])["asked"] is True
    # A paired device submits without a person at the screen.
    paired = client.post("/api/devices", json={"name": "Synthetic desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + paired["token"]})
    sent = native.post("/bridge/tasks", json=dict(prompt="Ohne Person", idempotency_key=str(uuid4()))).json()
    row = task(sent["id"])
    assert row["watched"] is False and row["initiator_id"] is None and row["asked"] is True
    # A routine's run, however it starts: Lumen's own.
    from datetime import datetime, timezone
    from test_devices_routines import tick
    from test_taskexec_routine import due
    routine = due(client, dict(name="Prüfung", kind="assistant", prompt="Prüfe."))
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine,))
    tick(datetime.now(timezone.utc))
    with connection() as db:
        queued = db.execute("SELECT watched,initiator_id,asked FROM tasks WHERE routine_id=%s", (routine,)).fetchone()
    assert queued == dict(watched=False, initiator_id=None, asked=False)


PRIVATE = {"lumen_inbox_search", "lumen_inbox_read", "lumen_notes_search", "lumen_notes_read", "lumen_files_search", "lumen_files_read",
           "lumen_calendar_events", "lumen_tasks_list", "lumen_routines_list", "lumen_memory_list", "lumen_news_since"}


def test_a_member_who_asks_in_a_shared_bestand_gets_only_what_belongs_to_both(isolated_database):
    """The run of a member's question works as the owner (`actor_id`), started by the member (`initiator_id`).

    The task row is written as `task_create::mark` writes it; the route itself is checked in
    `test_infrastructure_shares.py`."""
    from test_tool_rights import infrastructure_task

    owner, user = account()
    member, who = account()
    owner.post("/api/infrastructure/shares", json=dict(email=who["email"], role="change")).raise_for_status()
    asked = infrastructure_task(user, initiator_id=who["id"])
    assert asked["actor_id"] == user["id"] and asked["initiator_id"] == who["id"] and asked["watched"] is True
    offered = names(asked)
    # Of the owner's notes a member's run has the three tools the app's drafts need (09.12.2026), each held to the
    # collection of a registered system; everything else personal is out of reach.
    drafting = {"lumen_notes_create", "lumen_notes_read", "lumen_notes_propose_edit"}
    assert not (PRIVATE - drafting) & offered and not set(CHANGING) & offered - drafting
    assert {"lumen_infrastructure_read", "lumen_infrastructure_record", "lumen_wait"} | drafting <= offered
    # Not offered is not callable either, and nothing ran.
    for name in ("lumen_inbox_search", "lumen_notes_search", "lumen_files_read", "lumen_drive_edit", "lumen_inbox_organize"):
        status, text = refused(asked, name, {})
        assert status == 403 and "Besitzer" in text, (name, status, text)
    # A note of hers outside a system's collection stays closed to the member's run.
    note = owner.post("/api/documents", json=dict(kind="note", title="Privat", body="Gehört nicht zur Infrastruktur", ai_allowed=True)).json()
    status, text = refused(asked, "lumen_notes_read", {"id": note["id"]})
    assert status == 403 and "liest Notizen nur in der Sammlung" in text, (status, text)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM assistant_tool_calls WHERE task_id=%s AND state='completed'", (asked["id"],)).fetchone()["n"] == 0
    # The owner's own question keeps the owner's catalogue.
    mine = infrastructure_task(user, initiator_id=user["id"])
    assert {"lumen_inbox_search", "lumen_notes_read", "lumen_files_search"} <= names(mine)


def test_a_repeat_is_the_same_kind_of_start_as_its_original(isolated_database, rust_server):
    from datetime import datetime, timezone

    from test_devices_routines import tick
    from test_taskexec_routine import due
    from test_tool_rights import infrastructure_task

    client, user = account()

    def rerun(row):
        done = client.post(f"/api/tasks/{row['id']}/rerun", json=dict(revision=row["revision"], request_id=str(uuid4())))
        assert done.status_code == 200, done.text
        return task(done.json()["id"])

    def finished(identity):
        with connection() as db:
            return db.execute("UPDATE tasks SET state='completed',result='x',lease_until=NULL WHERE id=%s RETURNING *", (identity,)).fetchone()

    # A routine's run, repeated: nobody watches the repeat either.
    routine = due(client, dict(name="Prüfung", kind="assistant", prompt="Prüfe."))
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine,))
    tick(datetime.now(timezone.utc))
    with connection() as db:
        queued = db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine,)).fetchone()
    again = rerun(finished(queued["id"]))
    assert again["watched"] is False and again["initiator_id"] is None and again["asked"] is False and str(again["routine_id"]) == routine
    # An event of a system carries its text in the order: repeated, it is still Lumen's own run.
    event = native_worker.running_task(user, watched=False, asked=False, idempotency_key=f"infrastructure-event:{uuid4()}:x")
    with connection() as db:
        db.execute("INSERT INTO infrastructure_tasks(task_id,user_id) VALUES(%s,%s)", (event["id"], user["id"]))
    again = rerun(finished(event["id"]))
    assert again["watched"] is False and again["initiator_id"] is None and again["asked"] is False
    # What the person typed herself, repeated by her, is still hers.
    typed = client.post("/api/tasks", json=dict(prompt="Hallo", idempotency_key=str(uuid4()))).json()
    again = rerun(finished(typed["id"]))
    assert again["watched"] is True and again["initiator_id"] == user["id"] and again["asked"] is True
    # What her program began in her name (nobody watched it) is hers, and so is its repeat: it does not vanish from her lists.
    program = TestClient(app, headers={"Authorization": "Bearer " + client.post("/api/devices", json={"name": "Synthetic desktop"}).json()["token"]})
    sent = program.post("/bridge/tasks", json=dict(prompt="Vom Programm", idempotency_key=str(uuid4()))).json()
    assert task(sent["id"])["watched"] is False and task(sent["id"])["asked"] is True
    again = rerun(finished(sent["id"]))
    # Repeated by her in the browser it is still hers, and still a run nobody watched: the text is the program's.
    assert again["asked"] is True and again["watched"] is False and again["initiator_id"] is None


def test_a_button_of_the_infrastructure_app_is_watched_like_the_typed_question(peer, isolated_database, rust_server):
    from test_infrastructure import connect, enter, examine, follow_up

    owner, user = account()
    assert enter(owner, connect(owner, peer["origin"])).status_code == 200
    button = examine(owner)
    assert button.status_code == 200, button.text
    row = task(button.json()["id"])
    assert row["watched"] is True and row["initiator_id"] == user["id"] and row["asked"] is True
    typed = follow_up(owner, "Wie geht es dem System?")
    assert typed.status_code == 200, typed.text
    row = task(typed.json()["id"])
    assert row["watched"] is True and row["initiator_id"] == user["id"] and row["asked"] is True


def test_a_member_continues_only_a_conversation_of_her_own(peer, isolated_database, rust_server):
    from test_infrastructure import connect, enter, examine

    owner, _ = account()
    member, who = account()
    assert enter(owner, connect(owner, peer["origin"])).status_code == 200
    assert owner.post("/api/infrastructure/shares", json=dict(email=who["email"], role="change")).status_code == 200
    mine = examine(owner).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (mine["id"],))
    # The owner's earlier turns are not hers to read: she does not continue them.
    follow = member.post("/api/tasks", json=dict(prompt="Und weiter?", parent_id=mine["id"], idempotency_key=str(uuid4())))
    assert follow.status_code == 404, follow.text
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE parent_id=%s", (mine["id"],)).fetchone()["n"] == 0


def run_of(identity):
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '10 minutes' WHERE id=%s RETURNING *", (identity,)).fetchone()


def test_a_project_conversation_reads_only_its_project_and_a_member_none_of_the_owners(isolated_database):
    from test_project_chat import setup, start
    from test_project_identity import collection
    from test_tool_rights import infrastructure_task

    owner, user, project, _ = setup()
    other = collection(owner)
    made = start(owner, project)
    assert made.status_code == 200, made.text
    run = run_of(made.json()["task"]["id"])
    assert run["watched"] is True
    shared_only = {name for name, spec in tool_dispatch.TOOLS.items() if spec.get("shared")}
    assert names(run) <= shared_only and "lumen_project_read" in names(run)
    # Its own project is readable, another project of the same person is not.
    assert tool_dispatch.invoke(run, "lumen_project_read", {"project_id": project["id"]})["project"]["id"] == project["id"]
    status, text = refused(run, "lumen_project_read", {"project_id": other["id"]})
    assert status == 403 and "gehört nicht zu diesem Gespräch" in text
    # A member's question in someone's Bestand has no project at all.
    _, who = account()
    owner.post("/api/infrastructure/shares", json=dict(email=who["email"], role="change")).raise_for_status()
    member = infrastructure_task(user, initiator_id=who["id"])
    status, text = refused(member, "lumen_project_read", {"project_id": project["id"]})
    assert status == 403 and "betreuten Bestand" in text
