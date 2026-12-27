"""Migrations 430 and 431 (Takt ab einer Minute) loosen one check each, on `routines` and on `device_schedules`: they run
on a database with routines of the person and of Lumen and with a schedule of devices, leave every row exactly as it
was, and from then on a start every minute is stored. The upper end of a year stays."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
LAST = "430_routine_every_minute.sql"


@pytest.fixture
def before(monkeypatch):
    """A database migrated up to the migration before 430, with one account."""
    from accounts import create_user
    from database import connection

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_takt_migration_" + uuid4().hex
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
        for path in sorted(MIGRATIONS.glob("*.sql")):
            if path.name >= LAST:
                db.execute(path.read_text())


def schedule(db, user, minutes):
    identity = uuid4()
    db.execute("INSERT INTO device_schedules(id,user_id,name,request,interval_minutes,next_run) VALUES(%s,%s,'Plan','{}',%s,now())",
               (identity, user["id"], minutes))
    return identity


def routine(db, user, minutes, cron="0 9 * * *"):
    identity = uuid4()
    db.execute(
        "INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,enabled,next_run)"
        " VALUES(%s,%s,%s,'Ordinary','assistant','Look.','interval',%s,%s,'UTC',true,now())",
        (identity, user["id"], user["data_owner"], minutes, cron))
    return identity


def test_the_rows_of_before_stay_as_they_were_and_one_minute_is_stored_from_then_on(before):
    from database import connection

    with connection() as db:
        kept = [routine(db, before, minutes) for minutes in (15, 60, 1440, 525600)]
        planned = [schedule(db, before, minutes) for minutes in (15, 60, 1440, 525600)]
        old = db.execute("SELECT * FROM routines WHERE id=ANY(%s) ORDER BY id", (kept,)).fetchall()
        old_planned = db.execute("SELECT * FROM device_schedules WHERE id=ANY(%s) ORDER BY id", (planned,)).fetchall()
        for make in (routine, schedule):
            with pytest.raises(psycopg.errors.CheckViolation):
                with db.transaction():
                    make(db, before, 1)
    migrate()
    with connection() as db:
        now = db.execute("SELECT * FROM routines WHERE id=ANY(%s) ORDER BY id", (kept,)).fetchall()
        assert [{name: row[name] for name in old[0]} for row in now] == old  # a later migration may add columns
        assert db.execute("SELECT * FROM device_schedules WHERE id=ANY(%s) ORDER BY id", (planned,)).fetchall() == old_planned
        assert db.execute("SELECT count(*) AS n FROM routines").fetchone()["n"] == 4
        assert db.execute("SELECT count(*) AS n FROM device_schedules").fetchone()["n"] == 4
        for minutes in (1, 2, 14):
            routine(db, before, minutes)
            schedule(db, before, minutes)
    for make, minutes in ((routine, 0), (routine, -1), (schedule, 0), (schedule, -1), (schedule, 525601)):
        with connection() as db:
            with pytest.raises(psycopg.errors.CheckViolation):
                make(db, before, minutes)


def test_an_empty_database_migrates_and_holds_the_floor_of_one_minute(before):
    from database import connection

    migrate()
    with connection() as db:
        routine(db, before, 1)
        schedule(db, before, 1)
        checks = {table: [row["definition"] for row in db.execute(
            "SELECT pg_get_constraintdef(oid) AS definition FROM pg_constraint WHERE conrelid=%s::regclass AND contype='c'", (table,)).fetchall()
            if "interval_minutes" in row["definition"]] for table in ("routines", "device_schedules")}
    assert checks == {"routines": ["CHECK ((interval_minutes >= 1))"],
                      "device_schedules": ["CHECK (((interval_minutes >= 1) AND (interval_minutes <= 525600)))"]}, checks
