"""Project automation uses the existing routine clock, queue and project run contract."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4, uuid5
from fastapi import HTTPException
from .content import access, event
from .context import prepare
from .db import connection
from .projects import (
    StartItem,
    active,
    check_dependencies,
    idle,
    item_in,
    latest_runs,
    locked_items,
    revision,
    run_context,
    start_run,
)


def pause_related(db, workspace, identity):
    db.execute(
        """UPDATE routines SET enabled=false,revision=revision+1
        WHERE enabled AND workspace_id=%s AND project_item_id IN
        (SELECT id FROM project_items WHERE workspace_id=%s AND
         (id=%s OR parent_id=%s OR %s=%s))""",
        (workspace, workspace, identity, identity, identity, workspace),
    )


def configure(workspace, identity, body, user):
    access(user, workspace, True)
    with connection(user["id"]) as db:
        items = locked_items(db, workspace)
        item = item_in(items, identity)
        revision(item, body.revision)
        if item["kind"] != "automation":
            raise HTTPException(400, "Nur Automation-Aufgaben haben einen Zeitplan.")
        routine = db.execute(
            "SELECT * FROM routines WHERE project_item_id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if (routine["revision"] if routine else 0) != body.routine_revision:
            raise HTTPException(409, "Zeitplan inzwischen geändert. Bitte neu laden.")
        if body.enabled:
            active(item, items)
            idle(identity, latest_runs(db, workspace))
            if not item["goal"].strip():
                raise HTTPException(400, "Bitte zuerst das gewünschte Ergebnis beschreiben.")
            _, attachments, _ = run_context(db, workspace, item, items)
            prepare(db, attachments, workspace)
        if not routine and not body.enabled:
            return None
        if not routine:
            routine = db.execute(
                """INSERT INTO routines(id,workspace_id,user_id,name,kind,prompt,trigger,
                interval_minutes,cron,timezone,quiet_start,quiet_end,project_item_id)
                VALUES(%s,%s,%s,%s,'assistant','','interval',%s,'0 9 * * *','Europe/Zurich',0,0,%s)
                RETURNING *""",
                (uuid4(), workspace, user["id"], item["title"][:100], item["interval_minutes"], identity),
            ).fetchone()
        result = db.execute(
            """UPDATE routines SET enabled=%s,user_id=%s,name=%s,interval_minutes=%s,
            next_run=%s,revision=revision+1,project_error=''
            WHERE id=%s RETURNING project_item_id,enabled,next_run,revision,user_id,project_error""",
            (
                body.enabled,
                user["id"] if body.enabled else routine["user_id"],
                item["title"][:100],
                item["interval_minutes"],
                datetime.now(timezone.utc) + timedelta(minutes=item["interval_minutes"]),
                routine["id"],
            ),
        ).fetchone()
        event(db, workspace, "project.changed", {"id": str(identity)})
        return result


def dispatch(db, routine, now):
    # tick owns the routine row first. Never wait for a project editor holding the inverse lock order.
    acquired = db.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
        ("project:" + str(routine["workspace_id"]),),
    ).fetchone()["ok"]
    if not acquired:
        db.execute(
            "UPDATE routines SET next_run=%s WHERE id=%s", (now + timedelta(seconds=15), routine["id"])
        )
        return
    try:
        with db.transaction():
            db.execute("SET LOCAL ROLE lumen_app")
            db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(routine["user_id"]),))
            items = locked_items(db, routine["workspace_id"])
            item = item_in(items, routine["project_item_id"])
            active(item, items)
            runs = latest_runs(db, routine["workspace_id"])
            try:
                idle(item["id"], runs)
                check_dependencies(item, items, runs)
            except HTTPException as error:
                db.execute("UPDATE routines SET project_error=%s WHERE id=%s", (error.detail, routine["id"]))
            else:
                request = StartItem(
                    revision=item["revision"],
                    request_id=uuid5(routine["id"], routine["next_run"].isoformat()),
                )
                task = start_run(db, routine["workspace_id"], item["id"], request, {"id": routine["user_id"]})
                db.execute(
                    "UPDATE tasks SET routine_id=%s,routine_revision=%s WHERE id=%s",
                    (routine["id"], routine["revision"], task["id"]),
                )
                db.execute("UPDATE routines SET project_error='' WHERE id=%s", (routine["id"],))
            db.execute("RESET ROLE")
            db.execute("SELECT set_config('lumen.user_id','',true)")
    except HTTPException as error:
        # The savepoint also rolls back queue insertion and SET LOCAL ROLE on rejection.
        db.execute(
            "UPDATE routines SET enabled=false,revision=revision+1,project_error=%s WHERE id=%s",
            (str(error.detail)[:300], routine["id"]),
        )
