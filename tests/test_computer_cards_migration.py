"""Migration 279 (the old computer cards go): where a command was asked for or a request of the old queue is kept,
it stops, names the numbers and changes nothing; on empty tables the table, view and columns go and an ordinary
request of the queue is stored as before."""
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

import database
from database import connection

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
SQL = (MIGRATIONS / "279_computer_cards_removed.sql").read_text()


@pytest.fixture
def before_279(monkeypatch, request):
    def schema():
        with connection() as db:
            db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name >= "279":
                    break
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))

    with monkeypatch.context() as setup:
        setup.setattr(database, "migrate", schema)
        request.getfixturevalue("isolated_database")


def effect(db):
    db.execute("INSERT INTO desktop_effects(call_id,device_id,selection,snapshot) VALUES(%s,%s,%s,%s)",
               (uuid4(), uuid4(), Jsonb({}), Jsonb({})))


def folder_request(db):
    db.execute("""INSERT INTO desktop_actions(id,user_id,device_id,app,expires,run_call,run_backend,run_backend_start,run_generation,run_request)
        VALUES(%s,%s,%s,'computer',now(),%s,1,now(),1,'{}')""", (uuid4(), uuid4(), uuid4(), uuid4()))


def tables(db):
    return {row["name"] for row in db.execute("""SELECT table_name AS name FROM information_schema.tables WHERE table_name IN ('desktop_effects','live_computer_actions')
        UNION SELECT column_name FROM information_schema.columns WHERE table_name='desktop_actions' AND column_name IN ('effect_call','run_call','run_request')""")}


@pytest.mark.parametrize("kept,numbers", [(effect, "desktop_effects: 1, desktop_actions: 0"),
                                          (folder_request, "desktop_effects: 0, desktop_actions: 1")])
def test_it_stops_where_something_is_kept(before_279, kept, numbers):
    with connection() as db:
        db.execute("SET session_replication_role=replica")  # the row alone, without its account, task and device
        kept(db)
    with pytest.raises(psycopg.errors.RaiseException, match=numbers):
        with connection() as db:
            db.execute(SQL)
    with connection() as db:
        assert tables(db) == {"desktop_effects", "live_computer_actions", "effect_call", "run_call", "run_request"}
        assert db.execute("SELECT (SELECT count(*) FROM desktop_effects)+(SELECT count(*) FROM desktop_actions) AS n").fetchone()["n"] == 1


def test_on_empty_tables_it_runs_through(before_279):
    with connection() as db:
        db.execute(SQL)
    with connection() as db:
        assert tables(db) == set()
        db.execute("SET session_replication_role=replica")
        db.execute("INSERT INTO desktop_actions(id,user_id,device_id,app,expires) VALUES(%s,%s,%s,'companion',now())", (uuid4(), uuid4(), uuid4()))
    with pytest.raises(psycopg.errors.CheckViolation):
        with connection() as db:
            db.execute("SET session_replication_role=replica")
            db.execute("INSERT INTO desktop_actions(id,user_id,device_id,app,expires) VALUES(%s,%s,%s,'computer',now())", (uuid4(), uuid4(), uuid4()))
