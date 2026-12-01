"""Migration 262 (Selbst-Wecken) only adds columns: it runs on an empty database and on one with a
routine of the person, and it leaves that routine and its runs exactly as they were."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
LAST = "262_wecken.sql"
NEW = {"origin", "wake_conversation", "once", "until", "chain", "ended", "after_foreign", "edited", "resumed", "pending", "consumed"}


@pytest.fixture
def before(monkeypatch):
    """A database migrated up to the migration before 262, with one account."""
    from accounts import create_user
    from database import connection

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_wake_migration_" + uuid4().hex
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
        return {row["column_name"] for row in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name='routines'").fetchall()}


def routine(db, user, **fields):
    identity = uuid4()
    db.execute(
        "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,enabled,next_run)"
        " VALUES(%s,%s,%s,'Ordinary','assistant','Look.','interval',60,'0 9 * * *','UTC',true,now())",
        (identity, user["id"], user["data_owner"]))
    for column, value in fields.items():
        db.execute(sql.SQL("UPDATE routines SET {}=%s WHERE id=%s").format(sql.Identifier(column)), (value, identity))
    return identity


def test_an_empty_database_migrates_and_adds_the_columns(before):
    assert not NEW & columns()
    migrate()
    assert NEW <= columns()


def test_a_routine_of_the_person_stays_unchanged_and_is_marked_as_the_persons(before):
    from database import connection

    with connection() as db:
        identity = routine(db, before, last_fingerprint="abc", revision=7)
        old = db.execute("SELECT * FROM routines WHERE id=%s", (identity,)).fetchone()
        task = uuid4()
        db.execute(
            "INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,kind,prompt,title,state,routine_id)"
            " VALUES(%s,%s,'test',%s,%s,%s,'assistant','Look.','Run','completed',%s)",
            (task, str(uuid4()), task, before["data_owner"], before["id"], identity))
        run = db.execute("SELECT * FROM tasks WHERE id=%s", (task,)).fetchone()
    migrate()
    with connection() as db:
        now = db.execute("SELECT * FROM routines WHERE id=%s", (identity,)).fetchone()
        assert {key: value for key, value in now.items() if key not in NEW} == old
        assert (now["origin"], now["wake_conversation"], now["once"], now["until"], now["chain"], now["ended"],
                now["after_foreign"], now["edited"], now["resumed"], now["pending"], now["consumed"]) == ("person", None, False, None, [], None, False, None, None, [], [])
        assert db.execute("SELECT * FROM tasks WHERE id=%s", (task,)).fetchone() == run


def test_the_shape_of_a_wake_is_held_by_the_database(before):
    from database import connection

    migrate()
    insert = ("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,"
              "origin,wake_conversation,once,until) VALUES(%s,%s,%s,'Wecken','assistant','Look.','interval',60,'0 9 * * *','UTC',%s,%s,%s,%s)")
    with connection() as db:
        db.execute(insert, (uuid4(), before["id"], before["data_owner"], "lumen", uuid4(), True, None))
    for values in (("lumen", None, False, None), ("person", uuid4(), False, None), ("person", None, True, None),
                   ("person", None, False, "2030-01-01Z"), ("other", uuid4(), False, None)):
        with connection() as db:
            with pytest.raises(psycopg.errors.CheckViolation):
                db.execute(insert, (uuid4(), before["id"], before["data_owner"], *values))
