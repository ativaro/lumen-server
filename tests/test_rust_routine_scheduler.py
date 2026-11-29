"""Native scheduler and its durable source jobs, without model/provider dependencies."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5
import time

import pytest
from database import connection
from native_tool import _run
from test_auth import account
from test_rust_watch_jobs import probe as probe
from test_rust_api import rust_server as rust_server
from test_project_watch import setup_watch
from test_project_automation import setup, schedule
from test_projects import collection, save
from rust_tool_fixture import finish_routine_jobs as finish_sources
from accounts import no_quiet, quiet_time


@pytest.fixture
def clock(probe):
    from native_worker import apply_schema

    with connection() as db:
        apply_schema(db)

    from native_worker import routine_tick as tick

    return tick


def jobs():
    with connection() as db:
        return db.execute(
            "SELECT id,args FROM procrastinate_jobs WHERE task_name='lumen.watch.capture' AND status='todo' ORDER BY id"
        ).fetchall()




def ready(client, **changes):
    no_quiet(client)
    row = client.post(
        "/api/routines",
        json={"name": "Clock fixture", "kind": "summary", **changes},
    ).json()
    client.patch(
        "/api/routines/" + row["id"], json={"enabled": True, "revision": row["revision"]}
    ).raise_for_status()
    with connection() as db:
        return db.execute(
            "UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s RETURNING *", (row["id"],)
        ).fetchone()


def test_native_tick_coalesces_due_runs_and_uses_current_actor(clock):
    client, user = account()
    row = ready(client)
    with ThreadPoolExecutor(max_workers=4) as pool:
        counts = list(pool.map(lambda _: clock(), range(4)))
    assert sum(counts) == 1
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()
        assert task["actor_id"] == user["id"] and task["data_owner"] == user["data_owner"]
        assert task["conversation_id"] == task["id"]
        assert len(task["engine_trace"]["automation_origin"]) == 1
        assert (
            db.execute("SELECT count(*) n FROM outbox WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 1
        )
        assert db.execute("SELECT next_run FROM routines WHERE id=%s", (row["id"],)).fetchone()[
            "next_run"
        ] > datetime.now(timezone.utc)
    assert clock() == 0




@pytest.mark.parametrize("change", ["inactive", "locked", "quiet"])
def test_native_scheduler_skips_inactive_and_locked_routines_and_runs_in_the_quiet_time(clock, change):
    client, user = account()
    row = ready(client)
    if change == "inactive":
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        assert clock() == 0
    elif change == "quiet":
        hour = datetime.now(timezone.utc).hour
        # A routine the person planned (formerly without own quiet time) runs at night as before;
        # only its notice waits for the end of the one quiet time.
        quiet_time(user, hour, (hour + 1) % 24, "UTC")
        assert clock() == 1
    else:
        with connection() as db:
            db.execute("SELECT id FROM routines WHERE id=%s FOR UPDATE", (row["id"],))
            assert clock() == 0
        assert clock() == 1


def test_once_code_clock_has_one_task_and_no_next_due(clock):
    from test_code_creation import plan, make

    client, _ = account()
    day = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    entry = make(
        client,
        {**plan(), "clock": dict(kind="once", time="09:15", date=day, days=[0], month_day=1, minutes=60)},
    )
    row = client.get("/api/routines").json()[0]
    client.patch(
        "/api/routines/" + row["id"], json={"revision": row["revision"], "enabled": True}
    ).raise_for_status()
    with connection() as db:
        row = db.execute("SELECT * FROM routines WHERE id=%s", (row["id"],)).fetchone()
    assert clock(row["next_run"] + timedelta(seconds=1)) == 1
    assert clock(row["next_run"] + timedelta(seconds=2)) == 0
    with connection() as db:
        assert (
            db.execute("SELECT next_run FROM routines WHERE id=%s", (row["id"],)).fetchone()["next_run"]
            is None
        )
        current = db.execute("SELECT last_task FROM code_library WHERE id=%s", (entry["id"],)).fetchone()
        assert current["last_task"]


def test_native_watch_is_durably_queued_then_uses_native_probe(clock):
    _, _, _, _, _, row = setup_watch()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert clock() == 1
    queued = jobs()
    assert len(queued) == 1 and queued[0]["args"] == {"routine_id": row["id"], "revision": row["revision"]}
    with connection() as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()
    assert finish_sources()[0]
    assert clock() == 0


def project_ready():
    client, user = account()
    project = collection(client)["id"]
    _, item = setup(client, project)
    schedule(client, project, item)
    with connection() as db:
        row = db.execute(
            "UPDATE routines SET next_run=now()-interval '1 second' WHERE project_item_id=%s RETURNING *",
            (item["id"],),
        ).fetchone()
    return client, user, project, item, row


def test_native_project_job_preserves_occurrence_and_source_copy(clock):
    client, user, project, item, row = project_ready()
    note = client.post(
        "/api/documents", json=dict(title="Current", body="Copied evidence", ai_allowed=True)
    ).json()
    item = save(
        client,
        project,
        item,
        attachments=[dict(kind="note", id=note["id"], revision=note["revision"], mode="copy")],
    ).json()
    with connection() as db:
        revision = db.execute("SELECT revision FROM routines WHERE id=%s", (row["id"],)).fetchone()[
            "revision"
        ]
    schedule(client, project, item, version=revision)
    with connection() as db:
        row = db.execute(
            "UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s RETURNING *", (row["id"],)
        ).fetchone()
    assert clock() == 1
    identity = finish_sources()[0]
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
        run = db.execute("SELECT * FROM project_runs WHERE task_id=%s", (identity,)).fetchone()
        expected = uuid5(row["id"], row["next_run"].isoformat())
        assert task["actor_id"] == user["id"] and task["routine_id"] == row["id"]
        assert len(task["engine_trace"]["automation_origin"]) == 1
        assert task["idempotency_key"] == "project:" + str(expected) and run["request_id"] == expected
        assert task["attachments"][0]["text"] == note["body"]


def test_native_project_dependency_waits_and_editing_invalidates_queued_job(clock):
    from test_projects import create

    client, _, project, item, row = project_ready()
    before = create(client, project, item["parent_id"], "Before", "manual")
    item = save(client, project, item, depends=[before["id"]]).json()
    with connection() as db:
        revision = db.execute("SELECT revision FROM routines WHERE id=%s", (row["id"],)).fetchone()[
            "revision"
        ]
    schedule(client, project, item, version=revision)
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert clock() == 1
    assert finish_sources() == [None]
    with connection() as db:
        current = db.execute(
            "SELECT enabled,project_error FROM routines WHERE id=%s", (row["id"],)
        ).fetchone()
        assert current["enabled"] and "abhängigen" in current["project_error"]
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert clock() == 1
    save(client, project, item, goal="Changed before execution").raise_for_status()
    assert finish_sources() == [None]


def test_project_editor_does_not_block_scheduler(clock):
    _, _, project, _, row = project_ready()
    with connection() as db:
        db.execute("SELECT id FROM project_collections WHERE id=%s FOR UPDATE", (project,))
        start = time.monotonic()
        assert clock() == 1
        assert time.monotonic() - start < 1
    assert finish_sources()[0]


def test_busy_project_retains_original_occurrence_until_editor_finishes(clock):
    _, _, project, _, row = project_ready()
    with connection() as db:
        db.execute("SELECT id FROM project_collections WHERE id=%s FOR UPDATE", (project,))
        assert clock() == 1
        queued = jobs()[0]["args"]
        started = time.monotonic()
        assert finish_sources() == [None]
        assert time.monotonic() - started < 1
    with connection() as db:
        saved = db.execute("SELECT next_run FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert saved["next_run"] == row["next_run"]
    assert clock() == 1
    assert jobs()[0]["args"] == queued
    assert finish_sources()[0]


def test_queued_project_occurrences_coalesce_without_overwriting_first(clock):
    _, _, _, _, row = project_ready()
    assert clock() == 1
    first = jobs()[0]["args"]
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert clock() == 0
    assert jobs()[0]["args"] == first
    identity = finish_sources()[0]
    with connection() as db:
        request = db.execute("SELECT request_id FROM project_runs WHERE task_id=%s", (identity,)).fetchone()[
            "request_id"
        ]
    assert request == uuid5(row["id"], row["next_run"].isoformat())


def test_internal_tick_rejects_unrelated_object_fields(probe):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as error:
        _run("routines", dict(operation="tick", id=str(UUID(int=1)), revision=1), mode="routine-jobs")
    assert error.value.status_code == 403


def test_project_source_file_is_read_by_native_background_identity(clock):
    from test_project_watch_files import upload

    client, _, project, item, row = project_ready()
    source = upload(client, b"Source copied by the background reader.\n")
    item = save(
        client,
        project,
        item,
        attachments=[dict(kind="file", id=source["id"], revision=source["version"], mode="copy")],
    ).json()
    with connection() as db:
        revision = db.execute("SELECT revision FROM routines WHERE id=%s", (row["id"],)).fetchone()[
            "revision"
        ]
    schedule(client, project, item, version=revision)
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (row["id"],))
    assert clock() == 1
    identity = finish_sources()[0]
    with connection() as db:
        assert identity, db.execute(
            "SELECT enabled,project_error FROM routines WHERE id=%s", (row["id"],)
        ).fetchone()
        task = db.execute("SELECT attachments FROM tasks WHERE id=%s", (identity,)).fetchone()
        assert task["attachments"][0]["text"] == "Source copied by the background reader.\n"


def test_budget_does_not_block_plain_reminders_or_count_manual_runs(clock):
    client, user = account()
    client.put("/api/automation-budget", json=dict(daily_limit=8, revision=0)).raise_for_status()
    first = ready(client, kind="assistant")
    assert clock() == 1
    with connection() as db:
        template = db.execute(
            "UPDATE tasks SET state='completed',created=now()-interval '1 hour' WHERE routine_id=%s RETURNING id",
            (first["id"],),
        ).fetchone()["id"]
        for manual in [False] * 6 + [True] * 3:
            db.execute(
                "INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,kind,prompt,title,state,routine_id,created,manual_run) SELECT gen_random_uuid(),gen_random_uuid(),request_hash,conversation_id,data_owner,actor_id,kind,prompt,title,'completed',routine_id,now()-interval '1 hour',%s FROM tasks WHERE id=%s",
                (manual, template),
            )
    blocked = ready(client, kind="assistant")
    plain = ready(client, kind="summary")
    assert clock() == 1
    with connection(user["id"]) as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (blocked["id"],)).fetchone()
        assert db.execute("SELECT id FROM tasks WHERE routine_id=%s", (plain["id"],)).fetchone()
        assert db.execute("SELECT next_run FROM routines WHERE id=%s", (blocked["id"],)).fetchone()[
            "next_run"
        ] > datetime.now(timezone.utc) + timedelta(hours=22)


def test_scheduler_does_not_borrow_an_actor_selected_before_reassignment(clock):
    owner, first = account()
    _, second = account()
    project = collection(owner)["id"]
    row = ready(owner)
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project, second["id"]))
        db.execute(
            "UPDATE routines SET data_owner=ROW(%s,%s)::lumen_data_owner WHERE id=%s",
            (first["id"], project, row["id"]),
        )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as db:
            db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (first["id"],))
            pending = pool.submit(clock)
            deadline = time.monotonic() + 3
            while True:
                db.execute("SELECT pg_stat_clear_snapshot()")
                if db.execute(
                    "SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE datname=current_database() AND wait_event_type='Lock' AND query LIKE 'SELECT name FROM users%') ready"
                ).fetchone()["ready"]:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.01)
            db.execute(
                "UPDATE routines SET user_id=%s,revision=revision+1 WHERE id=%s", (second["id"], row["id"])
            )
        assert pending.result(timeout=5) == 0
    with connection() as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()
    assert clock() == 1
    with connection() as db:
        assert (
            db.execute("SELECT actor_id FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()["actor_id"]
            == second["id"]
        )


def test_one_unwritable_routine_does_not_stop_the_clock_for_other_accounts(clock):
    # A project role withdrawn to reader keeps the routine visible but not writable for its owner.
    from uuid import uuid4

    blocked_client, blocked_user = account()
    other_client, other_user = account()
    blocked = ready(blocked_client)
    healthy = ready(other_client)
    project = uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Foreign')", (project, other_user["id"]))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'manager')", (project, other_user["id"]))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project, blocked_user["id"]))
        db.execute("UPDATE routines SET project_id=%s WHERE id=%s", (project, blocked["id"]))
    clock()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (healthy["id"],)).fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (blocked["id"],)).fetchone()["n"] == 0
        assert db.execute("SELECT next_run<=now() due FROM routines WHERE id=%s", (blocked["id"],)).fetchone()["due"]
        db.execute("UPDATE routines SET enabled=false WHERE id=%s", (blocked["id"],))  # leave no due leftover behind


def test_native_unreadable_schedule_tells_the_owner_once_and_keeps_the_routine(clock):
    client, user = account()
    row = ready(client, trigger="schedule", cron="0 9 * * *", timezone="Europe/Berlin")
    with connection() as db:  # a pattern saved under older parser rules
        db.execute("UPDATE routines SET cron='61 9 * * *' WHERE id=%s", (row["id"],))
    assert [clock(), clock(), clock()] == [0, 0, 0]
    with connection() as db:
        notices = db.execute(
            "SELECT title,body,kind,origin FROM notifications WHERE user_id=%s AND source_key=%s",
            (user["id"], "routine.schedule:" + str(row["id"])),
        ).fetchall()
        kept = db.execute("SELECT cron,enabled,next_run<=now() due FROM routines WHERE id=%s", (row["id"],)).fetchone()
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()["n"] == 0
    assert len(notices) == 1 and notices[0]["kind"] == "problem"
    assert notices[0]["title"] == "Routine „Clock fixture“ läuft nicht" and "Zeitplan" in notices[0]["body"]
    assert notices[0]["origin"] == {"kind": "routine", "id": str(row["id"])}
    assert kept == {"cron": "61 9 * * *", "enabled": True, "due": True}
    listed = next(r for r in client.get("/api/routines").json() if r["id"] == str(row["id"]))
    assert listed["schedule_invalid"] is True and listed["enabled"] is True
    with connection() as db:
        db.execute("UPDATE routines SET enabled=false WHERE id=%s", (row["id"],))  # leave no due leftover behind
