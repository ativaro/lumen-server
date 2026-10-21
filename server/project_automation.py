"""Project automation uses the existing routine clock, queue and project run contract."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4, uuid5
from fastapi import HTTPException
from psycopg.errors import LockNotAvailable
from .content import personal_storage
from .project_collections import project as collection, changed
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


class _CollectionBusy(Exception):
    pass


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
            prepare(db, attachments, destination=personal_storage(user))
        if not routine and not body.enabled:
            return None
        if not routine:
            routine = db.execute(
                """INSERT INTO routines(id,workspace_id,project_id,user_id,name,kind,prompt,trigger,
                interval_minutes,cron,timezone,quiet_start,quiet_end,project_item_id)
                VALUES(%s,%s,%s,%s,%s,'assistant','','interval',%s,'0 9 * * *','Europe/Zurich',0,0,%s)
                RETURNING *""",
                (uuid4(), personal_storage(user), project_id, user["id"], item["title"][:100], item["interval_minutes"], identity),
            ).fetchone()
        result = db.execute(
            """UPDATE routines SET enabled=%s,user_id=%s,workspace_id=%s,name=%s,interval_minutes=%s,
            next_run=%s,revision=revision+1,project_error=''
            WHERE id=%s RETURNING project_item_id,enabled,next_run,revision,user_id,project_error""",
            (
                body.enabled,
                user["id"] if body.enabled else routine["user_id"],
                personal_storage(user) if body.enabled else routine["workspace_id"],
                item["title"][:100],
                item["interval_minutes"],
                datetime.now(timezone.utc) + timedelta(minutes=item["interval_minutes"]),
                routine["id"],
            ),
        ).fetchone()
        changed(db, project_id, {"id": str(identity)})
        return result


def dispatch(db, routine, now):
    # tick owns the routine row first. Never wait for a project editor holding the inverse lock order.
    acquired = db.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
        ("project:" + str(routine["project_id"]),),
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
            items = locked_items(db, routine["project_id"])
            item = item_in(items, routine["project_item_id"])
            active(item, items)
            runs = latest_runs(db, routine["project_id"])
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
                try:
                    with db.transaction():
                        db.execute(
                            "SELECT id FROM project_collections WHERE id=%s FOR UPDATE NOWAIT",
                            (routine["project_id"],),
                        )
                except LockNotAvailable:
                    raise _CollectionBusy from None
                task = start_run(db, routine["project_id"], item["id"], request, {"id": routine["user_id"]})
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
