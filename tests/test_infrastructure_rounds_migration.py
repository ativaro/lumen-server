"""Migration 258 (Runden weg): `infrastructure_rounds` and `infrastructure_advisory_rounds` go. Where a round exists, also an ended
one, one of a Dauerfreigabe or one of a Herstellermeldung, it stops, names the table that holds rows and changes nothing; on empty
tables it runs through. 256, 257 and 258 run one after the other on a database without data. Each of the three locks the tables
it checks before it checks them."""
from pathlib import Path
import re
from threading import Thread
import time
from uuid import uuid4

import psycopg
import pytest

from accounts import create_user
from database import connection
from test_vorlagen_weg_migration import before_256 as before_256  # noqa: F401  (fixture: the schema before migration 256)

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
SQL = {number: next(MIGRATIONS.glob(f"{number}_*.sql")).read_text() for number in (256, 257, 258)}
ROUNDS = ("infrastructure_rounds", "infrastructure_advisory_rounds")


def before_258(db):
    """The schema as it stood before migration 258 (256 and 257 are run), and an account."""
    db.execute(SQL[256])
    db.execute(SQL[257])
    return create_user(f"a-{uuid4().hex}@test.invalid", "A", "a sufficiently long test phrase", db=db)


def a_round(db, user, **fields):
    identity = uuid4()
    db.execute("INSERT INTO infrastructure_rounds(id,user_id,kind,ended) VALUES(%s,%s,'check',%s)", (identity, user["id"], fields.get("ended")))
    if "standing_id" in fields:
        db.execute("UPDATE infrastructure_rounds SET standing_id=%s WHERE id=%s", (fields["standing_id"], identity))
    return identity


def a_standing(db, user):
    identity = uuid4()
    db.execute("INSERT INTO infrastructure_standing(id,user_id,guide,note_id,systems,content,incident,until) "
               "VALUES(%s,%s,'Wartung',%s,%s,'{}'::jsonb,true,now()+interval '30 days')", (identity, user["id"], uuid4(), [uuid4()]))
    return identity


def an_advisory_round(db, user):
    advisory = uuid4()
    db.execute("INSERT INTO infrastructure_advisories(id,user_id,url,source,read,title,body,severity,affects) "
               "VALUES(%s,%s,'https://example.invalid/a','Hersteller',now(),'Meldung','','notice','1.0')", (advisory, user["id"]))
    identity = a_round(db, user)
    db.execute("INSERT INTO infrastructure_advisory_rounds(round_id,advisory_id,user_id) VALUES(%s,%s,%s)", (identity, advisory, user["id"]))
    return identity


def schema(db):
    """What 258 changes: the two tables and the column of the task that marks the run of a Dauerfreigabe."""
    tables = {row["table_name"] for row in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_name = ANY(%s)", (list(ROUNDS),))}
    column = db.execute("SELECT count(*) n FROM information_schema.columns WHERE table_name='infrastructure_tasks' AND column_name='standing_id'").fetchone()["n"]
    return tables, column


def test_256_257_and_258_run_one_after_the_other_on_a_database_without_data(before_256):
    with connection() as db:
        assert schema(db) == (set(ROUNDS), 0)
        for number in (256, 257, 258):
            db.execute(SQL[number])
        assert schema(db) == (set(), 1)
        # The column is the key of the run a Dauerfreigabe began: it points at the Dauerfreigabe and lets go of it.
        assert db.execute("SELECT confdeltype::text AS confdeltype FROM pg_constraint WHERE conrelid='infrastructure_tasks'::regclass AND confrelid='infrastructure_standing'::regclass "
                          "AND conkey=(SELECT array_agg(attnum) FROM pg_attribute WHERE attrelid='infrastructure_tasks'::regclass AND attname='standing_id')").fetchone()["confdeltype"] == "n"


@pytest.mark.parametrize("case,named,not_named", [
    ("ended", ["infrastructure_rounds: 1"], ["infrastructure_advisory_rounds"]),
    ("standing", ["infrastructure_rounds: 1"], ["infrastructure_advisory_rounds"]),
    ("advisory", ["infrastructure_rounds: 1", "infrastructure_advisory_rounds: 1"], []),
])
def test_a_round_stops_the_migration_which_names_its_table_and_changes_nothing(before_256, case, named, not_named):
    with connection() as db:
        user = before_258(db)
        if case == "ended":
            a_round(db, user, ended="2026-11-30T10:00:00Z")
        elif case == "standing":
            a_round(db, user, standing_id=a_standing(db, user))
        else:
            an_advisory_round(db, user)
    with connection() as db:
        with pytest.raises(psycopg.errors.RaiseException) as stopped:
            db.execute(SQL[258])
    message = str(stopped.value)
    assert "Migration 258" in message and "Nichts wurde geändert" in message, message
    assert all(word in message for word in named) and not any(word in message for word in not_named), message
    with connection() as db:
        # Still the old schema, and the rows are still there.
        assert schema(db) == (set(ROUNDS), 0)
        assert db.execute("SELECT count(*) n FROM infrastructure_rounds").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM infrastructure_advisory_rounds").fetchone()["n"] == (case == "advisory")
        assert db.execute("SELECT count(*) n FROM infrastructure_rounds WHERE standing_id IS NOT NULL").fetchone()["n"] == (case == "standing")


def test_a_round_that_begins_while_the_migration_waits_for_its_tables_stops_it(before_256):
    """The tables are locked before they are checked: a round another connection commits meanwhile is seen, not dropped with them."""
    with connection() as db:
        user = before_258(db)
    outcome = {}

    def migrate():
        try:
            with connection() as db:
                db.execute(SQL[258])
            outcome["error"] = None
        except psycopg.errors.RaiseException as error:
            outcome["error"] = str(error)

    with connection() as writer:
        # The writer holds the table first; the migration begins and has to wait for the lock.
        a_round(writer, user)
        thread = Thread(target=migrate)
        thread.start()
        time.sleep(1.5)
        assert thread.is_alive(), outcome
        writer.commit()
    thread.join(60)
    assert outcome.get("error") and "infrastructure_rounds: 1" in outcome["error"], outcome
    with connection() as db:
        assert schema(db) == (set(ROUNDS), 0)


@pytest.mark.parametrize("number", [256, 257, 258])
def test_each_migration_locks_the_tables_it_checks_before_it_checks_them(number):
    text = SQL[number]
    checking = text[text.index("DO $$"):text.index("END $$")]
    locked = re.search(r"LOCK TABLE ([\w, ]+) IN ACCESS EXCLUSIVE MODE;", text[:text.index("DO $$")])
    assert locked, "no lock before the check"
    read = set(re.findall(r"\bFROM (\w+)", checking))
    assert read and read <= set(re.split(r",\s*", locked.group(1))), (read, locked.group(1))
