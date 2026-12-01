"""Migration 257 drops the observation columns, stops where an account still holds such data
and keeps the findings of ordinary routines readable and unchanged."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
LAST = "257_remove_observation.sql"
GONE = {
    "routines": {"watch_project", "next_review_at", "preparation"},
    "tasks": {"watch_snapshot", "watch_review_at"},
    "routine_findings": {"evidence", "next_step", "task_id", "feedback", "snoozed_until", "revision"},
}


@pytest.fixture
def before(monkeypatch):
    """A database migrated up to the migration before 257, with one account."""
    from accounts import create_user
    from database import connection

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_observation_migration_" + uuid4().hex
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=name))
    try:
        with connection() as db:
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name < LAST:
                    db.execute(path.read_text())
            user = create_user(uuid4().hex + "@test.invalid", "Owner", "synthetic test password", db=db)
        yield user
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def migrate():
    from database import connection

    with connection() as db:
        db.execute((MIGRATIONS / LAST).read_text())


def columns():
    from database import connection

    with connection() as db:
        rows = db.execute(
            "SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='public' "
            "AND table_name IN ('routines','tasks','routine_findings')").fetchall()
    found = {}
    for row in rows:
        found.setdefault(row["table_name"], set()).add(row["column_name"])
    return found


def routine(db, user, **fields):
    identity = uuid4()
    db.execute(
        "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone)"
        " VALUES(%s,%s,%s,'Ordinary','assistant','Look.','interval',60,'0 9 * * *','UTC')",
        (identity, user["id"], user["data_owner"]))
    for column, value in fields.items():
        db.execute(sql.SQL("UPDATE routines SET {}=%s WHERE id=%s").format(sql.Identifier(column)), (value, identity))
    return identity


def task(db, user, routine_id=None, **fields):
    identity = uuid4()
    db.execute(
        "INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,kind,prompt,title,state,routine_id)"
        " VALUES(%s,%s,'test',%s,%s,%s,'assistant','Look.','Run','completed',%s)",
        (identity, str(uuid4()), identity, user["data_owner"], user["id"], routine_id))
    for column, value in fields.items():
        db.execute(sql.SQL("UPDATE tasks SET {}=%s WHERE id=%s").format(sql.Identifier(column)), (value, identity))
    return identity


def finding(db, user, routine_id, key, **fields):
    db.execute(
        "INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,due) VALUES(%s,%s,%s,%s,%s,%s)",
        (routine_id, user["data_owner"], key, "Title " + key, "Detail " + key, "2027-01-01Z"))
    for column, value in fields.items():
        db.execute(sql.SQL("UPDATE routine_findings SET {}=%s WHERE routine_id=%s AND key=%s").format(sql.Identifier(column)),
                   (value, routine_id, key))


def test_empty_database_migrates_and_the_observation_columns_are_gone(before):
    assert all(names <= columns()[table] for table, names in GONE.items())
    migrate()
    after = columns()
    assert all(not names & after[table] for table, names in GONE.items())
    assert {"routine_id", "key", "title", "detail", "active", "due", "due_notified"} <= after["routine_findings"]


def test_the_project_check_of_a_run_survives_the_dropped_column(before):
    from database import connection

    migrate()
    with connection() as db:
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute(
                "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,project_item_id)"
                " VALUES(%s,%s,%s,'Run','assistant','','interval',60,'0 9 * * *','UTC',%s)",
                (uuid4(), before["id"], before["data_owner"], uuid4()))


def test_ordinary_findings_do_not_stop_the_migration_and_stay_unchanged(before):
    from database import connection

    read = "SELECT key,title,detail,active,due,due_notified,updated FROM routine_findings ORDER BY key"
    with connection() as db:
        owner = routine(db, before)
        finding(db, before, owner, "open-one")
        finding(db, before, owner, "closed-one", active=False, due_notified=True)
        # A run without a snapshot or review time is an ordinary run.
        task(db, before, owner)
        task(db, before, owner, watch_snapshot="{}")
        task(db, before, owner, watch_snapshot="null")
        expected = db.execute(read).fetchall()
    assert [row["key"] for row in expected] == ["closed-one", "open-one"]
    migrate()
    with connection() as db:
        assert db.execute(read).fetchall() == expected
        assert db.execute("SELECT count(*) AS n FROM tasks").fetchone()["n"] == 3


@pytest.mark.parametrize("case", [
    "watch_project", "next_review_at", "preparation", "watch_snapshot", "watch_review_at",
    "evidence", "next_step", "task_id", "feedback", "snoozed_until",
])
def test_data_of_the_observation_stops_the_migration_and_nothing_is_dropped(before, case):
    from database import connection

    with connection() as db:
        owner = routine(db, before)
        if case == "watch_project":
            project = uuid4()
            db.execute("INSERT INTO project_collections(id,owner_id,title,notes) VALUES(%s,%s,'Watched','')", (project, before["id"]))
            db.execute("UPDATE routines SET project_id=%s,watch_project=true WHERE id=%s", (project, owner))
        elif case == "next_review_at":
            db.execute("UPDATE routines SET next_review_at=now() WHERE id=%s", (owner,))
        elif case == "preparation":
            db.execute("UPDATE routines SET preparation=%s::jsonb WHERE id=%s", ('{"note_collection":"Prepared"}', owner))
        elif case == "watch_snapshot":
            task(db, before, owner, watch_snapshot='{"id":1}')
        elif case == "watch_review_at":
            task(db, before, owner, watch_review_at="2027-01-01Z")
        else:
            value = task(db, before, owner) if case == "task_id" else {
                "evidence": '[{"id":"x"}]', "next_step": "Call back.", "feedback": "done", "snoozed_until": "2027-01-01Z"}[case]
            finding(db, before, owner, "seen", **{case: value})
    with pytest.raises(psycopg.errors.RaiseException, match="Migration 257"):
        migrate()
    after = columns()
    assert all(names <= after[table] for table, names in GONE.items())
