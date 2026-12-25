"""Migration 322 (project runs removed): where a row of a removed way is kept, it stops, names it and changes nothing.
What stays (to-dos, block flows, a hand-linked routine) does not stop it."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

MIGRATIONS = Path(__file__).parents[1] / "server/migrations"
LAST = "322_project_runs_removed.sql"
ID = "gen_random_uuid()"
ROUTINE = ("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,{column})"
           f" VALUES({ID},{ID},ROW({ID},NULL)::lumen_data_owner,'x','assistant','x','interval',60,'','UTC',{{value}})")
ITEM = f"INSERT INTO project_items(id,project_id,parent_id,kind,title) VALUES({ID},{ID},{ID},'{{kind}}','x')"
ENTRY = f"INSERT INTO code_library(owner_id,kind,title,definition) VALUES({ID},'automation','x',jsonb_build_object({{pairs}}))"
STOPS = {
    "project_runs": f"INSERT INTO project_runs VALUES({ID},{ID},{ID},{ID},'{{}}')",
    "project_items": ITEM.format(kind="analysis"),
    "routines (project_item_id": ROUTINE.format(column="code_plan", value="""'{"steps":[]}'"""),
    "code_flow_receipts": f"INSERT INTO code_flow_receipts VALUES({ID})",
    "code_library": ENTRY.format(pairs="""'flow','{"steps":[]}'"""),
}
STAYS = [ITEM.format(kind="manual"),
         ENTRY.format(pairs="""'flow','{"version":3,"nodes":[]}'"""),
         ENTRY.format(pairs=f"'routine_id',{ID}::text,'flow',''")]


@pytest.fixture
def before(monkeypatch):
    """A database migrated up to the migration before 322; rows go in without their parents."""
    from database import connection

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_runs_migration_" + uuid4().hex
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=name))
    try:
        with connection() as db:
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name < LAST:
                    db.execute(path.read_text())

        def keep(*rows):
            with connection() as db:
                db.execute("SET LOCAL session_replication_role=replica")
                for row in rows:
                    db.execute(row)

        yield keep
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def migrate():
    from database import connection

    with connection() as db:
        db.execute((MIGRATIONS / LAST).read_text())


def kept():
    from database import connection

    with connection() as db:
        return db.execute("SELECT to_regclass('public.project_runs') IS NOT NULL AS runs,count(*) AS columns FROM information_schema.columns"
                          " WHERE table_name='routines' AND column_name IN ('project_item_id','project_id','code_plan','last_fingerprint')").fetchone()


@pytest.mark.parametrize("named", STOPS)
def test_a_row_of_a_removed_way_stops_the_migration_and_nothing_changes(before, named):
    before(STOPS[named])
    with pytest.raises(psycopg.errors.RaiseException) as stopped:
        migrate()
    message = str(stopped.value)
    assert "Migration 322" in message and named in message and "Nichts wurde geändert" in message, message
    assert kept() == dict(runs=True, columns=4)


def test_what_stays_does_not_stop_it(before):
    before(*STAYS)
    migrate()
    assert kept() == dict(runs=False, columns=0)


def test_no_function_and_no_policy_names_what_it_dropped(before):
    from database import connection

    migrate()
    with connection() as db:
        bodies = db.execute("SELECT p.proname||' '||p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public'"
                            " UNION ALL SELECT policyname||' '||coalesce(qual,'')||' '||coalesce(with_check,'') FROM pg_policies").fetchall()
    named = [body for (body,) in bodies if any(word in body for word in ("project_runs", "code_flow_receipts", "last_fingerprint", "project_item_id"))]
    assert named == []
