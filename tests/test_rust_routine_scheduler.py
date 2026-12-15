"""Native scheduler, without model/provider dependencies."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID
import time

import pytest
from database import connection
from native_tool import _run
from test_auth import account
from test_rust_api import rust_server as rust_server
from test_projects import collection
from accounts import no_quiet, quiet_time
import automation_policy_oracle as oracle


@pytest.fixture
def clock(isolated_database, rust_server):
    from native_worker import apply_schema, routine_tick

    with connection() as db:
        apply_schema(db)
    return routine_tick


def ready(client, **changes):
    no_quiet(client)
    row = client.post(
        "/api/routines",
        json={"name": "Clock fixture", "kind": "assistant", **changes},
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


def test_internal_tick_rejects_unrelated_object_fields(clock):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as error:
        _run("routines", dict(operation="tick", id=str(UUID(int=1)), revision=1), mode="routine-jobs")
    assert error.value.status_code == 403


def test_budget_blocks_a_routine_and_does_not_count_manual_runs(clock):
    client, user = account()
    # Eight runs of the size one run may use at most.
    client.put("/api/automation-budget", json=dict(limit=8 * oracle.RUN, revision=0)).raise_for_status()
    first = ready(client)
    assert clock() == 1
    with connection() as db:
        template = db.execute(
            "UPDATE tasks SET state='completed',created=now()-interval '1 hour' WHERE routine_id=%s RETURNING id",
            (first["id"],),
        ).fetchone()["id"]
        oracle.spend(db, template, oracle.RUN)
        for manual in [False] * 7 + [True] * 3:
            oracle.seed_run(db, template, oracle.RUN, manual=manual)
    blocked = ready(client)
    assert clock() == 0
    with connection(user["id"]) as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (blocked["id"],)).fetchone()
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
    # The database refuses the write of one routine, as row security does: only that routine stays behind.
    blocked_client, _ = account()
    other_client, _ = account()
    blocked = ready(blocked_client)
    healthy = ready(other_client)
    with connection() as db:
        db.execute("CREATE FUNCTION refuse_write() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE insufficient_privilege; END $$")
        db.execute(f"CREATE TRIGGER refuse_write BEFORE UPDATE ON routines FOR EACH ROW WHEN (OLD.id='{blocked['id']}') EXECUTE FUNCTION refuse_write()")
    clock()
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (healthy["id"],)).fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM tasks WHERE routine_id=%s", (blocked["id"],)).fetchone()["n"] == 0
        assert db.execute("SELECT next_run<=now() due FROM routines WHERE id=%s", (blocked["id"],)).fetchone()["due"]
        db.execute("DROP TRIGGER refuse_write ON routines")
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


def test_one_look_of_the_clock_serves_every_due_routine(clock):
    client, user = account()
    due = [ready(client)["id"] for _ in range(45)]
    assert clock() == 45
    with connection() as db:
        served = db.execute("SELECT count(DISTINCT routine_id) n FROM tasks WHERE routine_id=ANY(%s)", (due,)).fetchone()["n"]
    assert served == 45 and clock() == 0
