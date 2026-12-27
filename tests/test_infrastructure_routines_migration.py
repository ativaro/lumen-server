"""Migration 434: schedules of the Infrastructure app become ordinary routines. It converts nothing: where schedules exist,
it aborts and changes nothing."""
import json
import os
from pathlib import Path
import subprocess

import psycopg
import pytest

import database
from accounts import create_user
from database import connection, database_url
from native_worker import binary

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


def refused():
    """The migration run of the program itself, and the one sentence it says for the updates page: the update service
    and the release tool read that line from its log."""
    result = subprocess.run([str(binary()), "migrate"], capture_output=True, text=True, timeout=600,
                            env={**os.environ, "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"])})
    assert result.returncode != 0
    said, = [line for line in result.stdout.splitlines() if line.startswith("Lumen-Update-Reason: ")]
    return json.loads(said.removeprefix("Lumen-Update-Reason: "))


def test_a_schedule_is_named_for_the_updates_page(before_434):
    with connection() as db:
        user = create_user("a@test.invalid", "A", "a sufficiently long test phrase", db=db)
        db.execute("INSERT INTO infrastructure_schedules(id,user_id,guide,systems,every,timezone,next_run) "
                   "VALUES(gen_random_uuid(),%s,'Stand lesen',ARRAY[gen_random_uuid()],'daily','UTC',now())", (user["id"],))
    reason = refused()
    assert reason["de"].startswith("In der Infrastruktur steht noch ein Rhythmus an einer Aufgabe.")
    assert reason["en"].startswith("A task in Infrastructure still has a schedule.")
    assert table()


def test_any_other_refusal_says_only_that_the_database_stayed(before_434):
    with connection() as db:
        db.execute("DROP TABLE infrastructure_schedules")
    reason = refused()
    assert reason["de"].startswith("Die neue Version konnte die Datenbank nicht umbauen")
    assert "infrastructure" not in json.dumps(reason)  # nothing PostgreSQL said
