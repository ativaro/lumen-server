"""Who started a task decides whether the person watches it, and in whose name it runs (`rust/src/task_create.rs`).

`tasks.watched` is written once, when the task is created, and only where the person herself starts it in a
signed-in session and sees it run (a message in a conversation over the web, the desktop application or
the phone). Every other way a task begins leaves it unwatched. `tasks.initiator_id` names the person who
started it; where that is not the person whose rights the run works with (a member who asks in someone's
shared Infrastruktur Bestand), the run gets only what belongs to both.
"""
import re
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from database import connection
from gateway_app import app
from test_auth import account
from test_tool_rights import CHANGING, names, refused

RUST = Path(__file__).resolve().parents[1] / "rust/src"

# Every way a task begins, and whether the person watches it run. A new way is a new line here, with its reason.
INSERTS = {
    "task_create.rs": 1,       # the one door of conversations: classified per caller by `Start` (below)
    "project_runs.rs": 1,      # a project's own run: its caller says by `Start`
    "routine_jobs.rs": 1,      # a routine's clock, an event, a webhook, „Jetzt ausführen“: nobody watches
    "memory_learning.rs": 1,   # the learning pass: no tools, nobody watches
    "inbox_calendar.rs": 1,    # a mail analysis: no tools, nobody watches
    "compose_pdf.rs": 1,       # a job without a model run
    "photo_submit.rs": 1,      # a job without a model run
    "translate.rs": 1,         # a job without a tool run; an automation step's own run (`block:`) starts here: nobody watches
}
# `Start::Person` (watched) and `Start::Clock` (not) per file: (person, clock).
STARTS = {
    # task_create.rs: a message (submit, also the reply to a notice), a repeat, an Inbox handoff and chat, a Code
    # turn and Code authoring: the person starts and sees them (6); a routine and the audio tool's child task are the
    # server's own (2).
    "task_create.rs": (7, 2),  # (`mark` names the person once more)
    "infrastructure.rs": (1, 1),          # the person's question or check in the app / the schedule and the window of a Dauerfreigabe
    "infrastructure_metrics.rs": (0, 1),  # a threshold breach and an event a system sends: both here, nobody watches
    "infrastructure_incidents.rs": (0, 1),  # the report of a closed Störfall
    "project_runs.rs": (1, 1),            # the click on „Ausführen“ / the project's schedule
    "project_question.rs": (1, 0),        # a question in a project conversation
    "project_code.rs": (1, 0),            # the person starts a Code action of a project task
    "code_v3.rs": (0, 1),                 # a step of an automation: its trigger starts it, nobody watches
}


def counted(pattern):
    found = {}
    for path in sorted(RUST.rglob("*.rs")):
        text = path.read_text().split("#[cfg(test)]\nmod tests")[0]
        n = len(re.findall(pattern, text))
        if n:
            found[path.name] = n
    return found


def test_every_way_a_task_begins_is_classified():
    assert counted(r"INSERT INTO tasks\(") == INSERTS
    person, clock = counted(r"Start::Person\b"), counted(r"Start::Clock\b")
    assert {name: (person.get(name, 0), clock.get(name, 0)) for name in set(person) | set(clock)} == STARTS
    # Nothing but the creation of a task writes `watched`, and no decision is made at a key of a task.
    assert counted(r"watched\s*=\s*true") == {"task_create.rs": 1}
    for name in ("acts.rs", "tool_dispatch.rs"):
        text = (RUST / name).read_text()
        assert "AUTOMATIC" not in text and not re.search(r'starts_with\("[a-z-]+:"\)', text), name


def task(identity):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def test_only_a_person_in_a_signed_in_session_starts_a_watched_task(isolated_database, rust_server):
    client, user = account()
    made = client.post("/api/tasks", json=dict(prompt="Hallo", idempotency_key=str(uuid4()))).json()
    row = task(made["id"])
    assert row["watched"] is True and row["initiator_id"] == user["id"]
    # A follow-up and a repeat are the person's as well.
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='x' WHERE id=%s", (made["id"],))
    follow = client.post("/api/tasks", json=dict(prompt="Weiter", parent_id=made["id"], idempotency_key=str(uuid4()))).json()
    assert task(follow["id"])["watched"] is True
    # A paired device submits without a person at the screen.
    paired = client.post("/api/devices", json={"name": "Synthetic desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + paired["token"]})
    sent = native.post("/bridge/tasks", json=dict(prompt="Ohne Person", idempotency_key=str(uuid4()))).json()
    row = task(sent["id"])
    assert row["watched"] is False and row["initiator_id"] is None
    # A routine's run, however it starts.
    from datetime import datetime, timezone
    from test_devices_routines import tick
    from test_taskexec_routine import due
    routine = due(client, dict(name="Prüfung", kind="assistant", prompt="Prüfe."))
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 minute' WHERE id=%s", (routine,))
    tick(datetime.now(timezone.utc))
    with connection() as db:
        queued = db.execute("SELECT watched,initiator_id FROM tasks WHERE routine_id=%s", (routine,)).fetchone()
    assert queued == dict(watched=False, initiator_id=None)


PRIVATE = {"lumen_inbox_search", "lumen_inbox_read", "lumen_notes_search", "lumen_notes_read", "lumen_files_search", "lumen_files_read",
           "lumen_calendar_events", "lumen_tasks_list", "lumen_routines_list", "lumen_memory_list", "lumen_drive_search", "lumen_news_since"}


def test_a_member_who_asks_in_a_shared_bestand_gets_only_what_belongs_to_both(isolated_database):
    """The run of a member's question works as the owner (`actor_id`), started by the member (`initiator_id`).

    The task row is written as `task_create::mark` writes it; the route itself (`POST /api/infrastructure/tasks?owner=`)
    ends in 403 for a member today, because its answer reads the task under the owner's session
    (`lumen_lock_task_result_reader`, migration 128: „current session revoked“) and the transaction is rolled back.
    The rule must hold the moment that read is fixed."""
    from test_tool_rights import infrastructure_task

    owner, user = account()
    member, who = account()
    asked = infrastructure_task(user, initiator_id=who["id"])
    assert asked["actor_id"] == user["id"] and asked["initiator_id"] == who["id"] and asked["watched"] is True
    offered = names(asked)
    assert not PRIVATE & offered and not set(CHANGING) & offered
    assert {"lumen_infrastructure_read", "lumen_infrastructure_record", "lumen_infrastructure_plan", "lumen_wait"} <= offered
    # Not offered is not callable either, and nothing ran.
    for name in ("lumen_inbox_search", "lumen_notes_read", "lumen_files_read", "lumen_drive_edit", "lumen_inbox_organize"):
        status, text = refused(asked, name, {})
        assert status == 403 and "Besitzer" in text, (name, status, text)
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM assistant_tool_calls WHERE task_id=%s AND state='completed'", (asked["id"],)).fetchone()["n"] == 0
    # The owner's own question keeps the owner's catalogue.
    mine = infrastructure_task(user, initiator_id=user["id"])
    assert {"lumen_inbox_search", "lumen_notes_read", "lumen_files_search"} <= names(mine)
