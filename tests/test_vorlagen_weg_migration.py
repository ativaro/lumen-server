"""Migration 256 (one run path): the tables, indexes and columns of the removed special runs go away.
Where their data exists it stops with a clear message and changes nothing; on empty tables it runs
through, and a routine is then only `assistant`."""
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

import database
from accounts import create_user
from database import connection

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
SQL = (MIGRATIONS / "256_vorlagen_weg.sql").read_text()


@pytest.fixture
def before_256(monkeypatch, request):
    """The schema as it stood before migration 256, from the migrations themselves."""

    def schema():
        with connection() as db:
            db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name >= "256":
                    break
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))

    with monkeypatch.context() as setup:
        setup.setattr(database, "migrate", schema)
        request.getfixturevalue("isolated_database")


def routine(db, user, name, kind="assistant", template="", trigger="interval"):
    identity = uuid4()
    db.execute("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,template) "
               "VALUES(%s,%s,%s,%s,%s,'',%s,60,'0 9 * * *','Europe/Zurich',%s)",
               (identity, user["id"], user["data_owner"], name, kind, trigger, template))
    return identity


def stops(db, rows, *words):
    """The migration refuses with a message naming what it found, and nothing is left changed."""
    with pytest.raises(psycopg.errors.RaiseException) as stopped:
        with db.transaction():
            rows()
            db.execute(SQL)
    for word in words:
        assert word in str(stopped.value), (word, str(stopped.value))
    assert "Nichts wurde geändert" in str(stopped.value)
    # Still the old schema: the tables and the column are there.
    assert db.execute("SELECT count(*) n FROM information_schema.tables WHERE table_name IN ('initiative_work','initiative_proposals','day_watch_looks')").fetchone()["n"] == 3
    assert db.execute("SELECT count(*) n FROM information_schema.columns WHERE table_name='routines' AND column_name IN ('template','push_budget')").fetchone()["n"] == 2


def test_it_stops_where_data_of_the_removed_runs_exists_and_runs_through_on_empty_tables(before_256):
    with connection() as db:
        user = create_user(f"a-{uuid4().hex}@test.invalid", "A", "a sufficiently long test phrase", db=db)

        def looked():
            db.execute("INSERT INTO day_watch_looks(routine_id,since,fresh) VALUES(%s,now(),1)", (routine(db, user, "Wache", template="day_watch"),))

        def worked():
            # Rows of a Vorhaben point at a project item and a task that this test does not need.
            db.execute("SET LOCAL session_replication_role=replica")
            db.execute("INSERT INTO initiative_work(item_id,project_id,user_id,routine_id,ends_at,plan,plan_hash) VALUES(%s,%s,%s,%s,now()+interval '7 days',%s,'x')",
                       (uuid4(), uuid4(), user["id"], routine(db, user, "Vorhaben"), Jsonb([{"step": 1}])))

        def proposed():
            db.execute("SET LOCAL session_replication_role=replica")
            db.execute("INSERT INTO initiative_proposals(id,task_id,user_id,project_id,item_id,kind,payload,hash) VALUES(%s,%s,%s,%s,%s,'start',%s,'x')",
                       (uuid4(), uuid4(), user["id"], uuid4(), uuid4(), Jsonb({})))

        stops(db, looked, "day_watch_looks: 1")
        stops(db, worked, "initiative_work: 1")
        stops(db, proposed, "initiative_proposals: 1")
        stops(db, lambda: routine(db, user, "Morgen", template="morning_overview", trigger="schedule"), "routines mit Vorlage", "morning_overview")
        stops(db, lambda: routine(db, user, "Alt", kind="summary"), "routines mit fester Art", "summary")
        stops(db, lambda: routine(db, user, "Haus", kind="household_check"), "household_check")

        # An ordinary routine and empty tables: it runs through.
        ordinary = routine(db, user, "Gewöhnlich")
        db.execute(SQL)
        assert db.execute("SELECT count(*) n FROM information_schema.tables WHERE table_name IN ('initiative_work','initiative_proposals','day_watch_looks')").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM information_schema.columns WHERE table_name='routines' AND column_name IN ('template','push_budget')").fetchone()["n"] == 0
        assert db.execute("SELECT count(*) n FROM pg_indexes WHERE indexname IN ('routines_one_morning_overview','routines_one_evening_overview','routines_one_day_watch','routines_one_initiative')").fetchone()["n"] == 0
        assert db.execute("SELECT kind FROM routines WHERE id=%s", (ordinary,)).fetchone()["kind"] == "assistant"
        # A routine is only `assistant` from now on.
        with pytest.raises(psycopg.errors.CheckViolation):
            with db.transaction():
                db.execute("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone) "
                           "VALUES(%s,%s,%s,'Neu','summary','','interval',60,'0 9 * * *','Europe/Zurich')", (uuid4(), user["id"], user["data_owner"]))
