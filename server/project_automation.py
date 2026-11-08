"""Project automation uses the existing routine clock, queue and project run contract."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4
from fastapi import HTTPException
from .content import personal_owner
from .project_collections import project as collection, changed
from .context import prepare
from .db import connection
from .projects import (
    active,
    idle,
    item_in,
    latest_runs,
    locked_items,
    revision,
    run_context,
)


def pause_related(db, project_id, identity):
    db.execute(
        """UPDATE routines SET enabled=false,revision=revision+1
        WHERE enabled AND project_id=%s AND project_item_id IN
        (SELECT id FROM project_items WHERE project_id=%s AND
         (id=%s OR parent_id=%s OR %s=%s))""",
        (project_id, project_id, identity, identity, identity, project_id),
    )


def configure(project_id, identity, body, user):
    with connection(user["id"]) as db:
        collection(db, project_id, write=True)
        items = locked_items(db, project_id)
        item = item_in(items, identity)
        revision(item, body.revision)
        if item["kind"] not in ("automation", "analysis", "research"):
            raise HTTPException(400, "Nur Recherche-, Analyse- und Automation-Aufgaben haben einen Zeitplan.")
        routine = db.execute(
            "SELECT * FROM routines WHERE project_item_id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if (routine["revision"] if routine else 0) != body.routine_revision:
            raise HTTPException(409, "Zeitplan inzwischen geändert. Bitte neu laden.")
        if body.enabled:
            active(item, items)
            idle(identity, latest_runs(db, project_id))
            if not item["goal"].strip():
                raise HTTPException(400, "Bitte zuerst das gewünschte Ergebnis beschreiben.")
            _, attachments, _ = run_context(db, project_id, item, items)
            prepare(db, attachments, destination=personal_owner(user))
        if not routine and not body.enabled:
            return None
        if not routine:
            routine = db.execute(
                """INSERT INTO routines(id,data_owner,project_id,user_id,name,kind,prompt,trigger,
                interval_minutes,cron,timezone,quiet_start,quiet_end,project_item_id)
                VALUES(%s,%s,%s,%s,%s,'assistant','','interval',%s,'0 9 * * *','Europe/Zurich',0,0,%s)
                RETURNING *""",
                (uuid4(), personal_owner(user), project_id, user["id"], item["title"][:100], item["interval_minutes"], identity),
            ).fetchone()
        result = db.execute(
            """UPDATE routines SET enabled=%s,user_id=%s,data_owner=%s,name=%s,interval_minutes=%s,
            next_run=%s,revision=revision+1,project_error=''
            WHERE id=%s RETURNING project_item_id,enabled,next_run,revision,user_id,project_error""",
            (
                body.enabled,
                user["id"] if body.enabled else routine["user_id"],
                personal_owner(user) if body.enabled else routine["data_owner"],
                item["title"][:100],
                item["interval_minutes"],
                datetime.now(timezone.utc) + timedelta(minutes=item["interval_minutes"]),
                routine["id"],
            ),
        ).fetchone()
        changed(db, project_id, {"id": str(identity)})
        return result
