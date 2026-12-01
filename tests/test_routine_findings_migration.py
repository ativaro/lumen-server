"""Migration 267 (Funde weg): `routine_findings` goes. Where a finding is kept, active or not, it stops, names the table and
changes nothing; on an empty table it runs through. It locks the table before it checks it."""
import os
from pathlib import Path
import re
from threading import Thread
import time
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
LAST = "267_routine_findings_removed.sql"


@pytest.fixture
def before(monkeypatch):
    """A database migrated up to the migration before 267, with one account."""
    from accounts import create_user
    from database import connection

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_findings_migration_" + uuid4().hex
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


def exists():
    from database import connection

    with connection() as db:
        return db.execute("SELECT to_regclass('public.routine_findings') IS NOT NULL AS found").fetchone()["found"]


def finding(db, user, active=True):
    routine = uuid4()
    db.execute("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone)"
               " VALUES(%s,%s,%s,'Ordinary','assistant','Look.','interval',60,'0 9 * * *','UTC')", (routine, user["id"], user["data_owner"]))
    db.execute("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,active) VALUES(%s,%s,'k','Titel','Detail',%s)",
               (routine, user["data_owner"], active))
    return routine


def test_an_empty_table_is_dropped_and_the_routines_stay(before):
    from database import connection

    with connection() as db:
        db.execute("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,last_fingerprint)"
                   " VALUES(%s,%s,%s,'Ordinary','assistant','Look.','interval',60,'0 9 * * *','UTC','abc')", (uuid4(), before["id"], before["data_owner"]))
    assert exists()
    migrate()
    assert not exists()
    with connection() as db:
        # The routine and its fingerprint (still read by an approved flow plan and a project run) are as they were.
        assert db.execute("SELECT name,last_fingerprint FROM routines").fetchone() == dict(name="Ordinary", last_fingerprint="abc")


@pytest.mark.parametrize("active", [True, False], ids=["an open finding", "a closed one"])
def test_a_kept_finding_stops_the_migration_which_names_the_table_and_changes_nothing(before, active):
    from database import connection

    with connection() as db:
        finding(db, before, active)
    with connection() as db:
        with pytest.raises(psycopg.errors.RaiseException) as stopped:
            db.execute((MIGRATIONS / LAST).read_text())
    message = str(stopped.value)
    assert "Migration 267" in message and "routine_findings: 1" in message and "Nichts wurde geändert" in message, message
    assert exists()
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM routine_findings").fetchone()["n"] == 1


def test_a_finding_that_appears_while_the_migration_waits_for_its_table_stops_it(before):
    """The table is locked before it is checked: a finding another connection commits meanwhile is seen, not dropped with it."""
    from database import connection

    outcome = {}

    def run():
        try:
            migrate()
            outcome["error"] = None
        except psycopg.errors.RaiseException as error:
            outcome["error"] = str(error)

    with connection() as writer:
        finding(writer, before)
        thread = Thread(target=run)
        thread.start()
        time.sleep(1.5)
        assert thread.is_alive(), outcome
        writer.commit()
    thread.join(60)
    assert outcome.get("error") and "routine_findings: 1" in outcome["error"], outcome
    assert exists()


def test_the_migration_locks_the_table_it_checks_before_it_checks_it():
    text = (MIGRATIONS / LAST).read_text()
    checking = text[text.index("DO $$"):text.index("END $$")]
    locked = re.search(r"LOCK TABLE ([\w, ]+) IN ACCESS EXCLUSIVE MODE;", text[:text.index("DO $$")])
    assert locked, "no lock before the check"
    read = set(re.findall(r"\bFROM (\w+)", checking))
    assert read and read <= set(re.split(r",\s*", locked.group(1))), (read, locked.group(1))
