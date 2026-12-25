"""Migration 434: schedules of the Infrastructure app become ordinary routines. It converts nothing: where schedules exist,
it aborts and changes nothing."""
from pathlib import Path

import psycopg
import pytest

import database
from accounts import create_user
from database import connection

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
SQL = next(MIGRATIONS.glob("434_*.sql")).read_text()


@pytest.fixture
def before_434(monkeypatch, request):
    """The schema as it stood before migration 434, from the migrations themselves."""

    def schema():
        with connection() as db:
            db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name >= "434":
                    break
                db.execute(path.read_text())
                db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))

    with monkeypatch.context() as setup:
        setup.setattr(database, "migrate", schema)
        request.getfixturevalue("isolated_database")


def table():
    with connection() as db:
        return db.execute("SELECT to_regclass('infrastructure_schedules') AS t").fetchone()["t"]


def test_without_schedules_the_table_goes(before_434):
    assert table()
    with connection() as db:
        db.execute(SQL)
    assert table() is None


def test_a_schedule_stops_the_migration_which_changes_nothing(before_434):
    with connection() as db:
        user = create_user("a@test.invalid", "A", "a sufficiently long test phrase", db=db)
        db.execute("INSERT INTO infrastructure_schedules(id,user_id,guide,systems,every,timezone,next_run) "
                   "VALUES(gen_random_uuid(),%s,'Stand lesen',ARRAY[gen_random_uuid()],'daily','UTC',now())", (user["id"],))
    with connection() as db:
        with pytest.raises(psycopg.errors.RaiseException) as stopped:
            db.execute(SQL)
    said = str(stopped.value)
    assert "Zeitpläne werden Routinen" in said and "noch 1 Zeitpläne" in said and "Nichts wurde geändert" in said
    assert table()
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM infrastructure_schedules").fetchone()["n"] == 1


def test_the_command_the_message_names_clears_orphaned_schedules(before_434):
    """A schedule of a deactivated account whose task is gone cannot be removed in the app."""
    with connection() as db:
        user = create_user("a@test.invalid", "A", "a sufficiently long test phrase", db=db)
        db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        db.execute("INSERT INTO infrastructure_schedules(id,user_id,guide,systems,every,timezone,next_run) "
                   "VALUES(gen_random_uuid(),%s,'Gelöschte Aufgabe',ARRAY[gen_random_uuid()],'daily','UTC',now())", (user["id"],))
    with connection() as db:
        with pytest.raises(psycopg.errors.RaiseException) as stopped:
            db.execute(SQL)
    said = str(stopped.value)
    command = "psql -U lumen -d lumen -c 'DELETE FROM infrastructure_schedules'"
    assert "docker exec lumen-server-db-1 " + command in said, said
    assert "exec statefulset/<Name>-db -- " + command in said
    with connection() as db:
        db.execute("DELETE FROM infrastructure_schedules")
        db.execute(SQL)
    assert table() is None
