import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb


def test_existing_roots_runs_routines_and_acl_survive_identity_migration(monkeypatch):
    from server.db import connection
    from server.identity import create_user

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_project_migration_" + uuid4().hex
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=name))
    try:
        migrations = Path(__file__).parents[1] / "server/migrations"
        with connection() as db:
            for path in sorted(migrations.glob("*.sql")):
                if path.name >= "102_project_collections.sql":
                    break
                db.execute(path.read_text())
            owner = create_user(uuid4().hex + "@test.invalid", "Owner", "synthetic test password", db=db)
            reader = create_user(uuid4().hex + "@test.invalid", "Reader", "synthetic test password", db=db)
            scope, plan, task, run, routine = (uuid4() for _ in range(5))
            db.execute("INSERT INTO workspaces(id,owner_id,title,private) VALUES(%s,%s,'Old project',false)", (scope, owner["id"]))
            for actor, role in [(owner["id"], "manager"), (reader["id"], "reader")]:
                db.execute("INSERT INTO memberships VALUES(%s,%s,%s)", (scope, actor, role))
            db.execute("INSERT INTO project_items(id,workspace_id,kind,title,notes,goal) VALUES(%s,%s,'project','Old root','Preserved notes','Preserved goal')", (scope, scope))
            db.execute("INSERT INTO project_items(id,workspace_id,parent_id,kind,title) VALUES(%s,%s,%s,'initiative','Plan')", (plan, scope, scope))
            db.execute("INSERT INTO project_items(id,workspace_id,parent_id,kind,title,goal) VALUES(%s,%s,%s,'analysis','Analyse','Goal')", (task, scope, plan))
            db.execute("INSERT INTO tasks(id,workspace_id,actor_id,title,prompt,kind,state,idempotency_key,request_hash,conversation_id) VALUES(%s,%s,%s,'Existing run','Prompt','assistant','completed','migration-fixture','migration-fixture',%s)", (run, scope, owner["id"], run))
            db.execute("INSERT INTO project_runs VALUES(%s,%s,%s,%s,%s)", (run, scope, task, uuid4(), Jsonb([{"id": str(task), "revision": 1}])))
            db.execute("INSERT INTO routines(id,workspace_id,user_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,project_item_id) VALUES(%s,%s,%s,'Scheduled','assistant','','interval',1440,'0 9 * * *','Europe/Zurich',%s)", (routine, scope, owner["id"], task))
            for path in sorted(migrations.glob("*.sql")):
                if "102_" <= path.name <= "105_project_identity.sql":
                    db.execute(path.read_text())
            assert db.execute("SELECT notes,goal FROM project_items WHERE id=%s", (scope,)).fetchone() == {"notes": "Preserved notes", "goal": "Preserved goal"}
            assert db.execute("SELECT project_id FROM project_runs WHERE task_id=%s", (run,)).fetchone()["project_id"] == scope
            saved = db.execute("SELECT project_id,workspace_id,project_item_id FROM routines WHERE id=%s", (routine,)).fetchone()
            assert saved == {"project_id": scope, "workspace_id": scope, "project_item_id": task}
            assert db.execute("SELECT workspace_id FROM tasks WHERE id=%s", (run,)).fetchone()["workspace_id"] == scope
        with connection(reader["id"]) as db:
            assert db.execute("SELECT id FROM project_items WHERE id=%s", (task,)).fetchone()
            assert not db.execute("UPDATE project_items SET title='Denied' WHERE id=%s RETURNING id", (task,)).fetchone()
        with connection() as db:
            db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s", (scope, reader["id"]))
        with connection(reader["id"]) as db:
            assert not db.execute("SELECT id FROM project_items WHERE id=%s", (task,)).fetchone()
            assert db.execute("SELECT id FROM tasks WHERE id=%s", (run,)).fetchone()
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
