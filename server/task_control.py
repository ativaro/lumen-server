"""Explicit execution controls. Reruns are new tasks; earlier results remain intact."""

import json
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access, event
from .context import ContextRef, validate
from .db import connection
from .desktop_app_tasks import check_reader
from .jobs import NewTask, get_task, history, submit, public_task, _control_access

router = APIRouter(prefix="/api/tasks")
TERMINAL = ("completed", "failed", "cancelled", "interrupted")


class Rerun(BaseModel):
    revision: int = Field(ge=1)
    request_id: UUID


@router.post("/{identity}/rerun")
def rerun(identity: UUID, body: Rerun, user=Depends(current_user)):
    old = get_task(identity, user)
    access(user, old["workspace_id"], True)
    key = f"rerun:{identity}:{body.request_id}"
    with connection(user["id"]) as db:
        _control_access(db, identity, user)
        check_reader(db, user)
        from . import project_chat
        project_scope=project_chat.lookup(db,identity)
        if project_scope:project_chat.lock(db,project_scope)
        from .code_library import check_task_entry
        check_task_entry(db,identity)
        if old["project_item_id"]:
            from .projects import locked_items

            project = db.execute("SELECT project_id FROM project_items WHERE id=%s", (old["project_item_id"],)).fetchone()
            if not project:
                raise HTTPException(404, "Projektaufgabe nicht mehr freigegeben.")
            locked_items(db, project["project_id"])
        else:
            if old["actor_id"] != user["id"]:
                raise HTTPException(403, "Nur eigene Aufträge können erneut ausgeführt werden.")
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),)
            )
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                ("task-space:" + str(old["workspace_id"]),),
            )
        replay = db.execute(
            "SELECT * FROM tasks WHERE actor_id=%s AND rerun_of=%s AND idempotency_key IN (%s,%s)",
            (user["id"], identity, key, "project:" + str(body.request_id)),
        ).fetchone()
        if replay:
            from .desktop_app_tasks import access as replay_access
            replay_access(db, replay['id'], user)
            result = public_task(get_task(replay['id'], user, transaction=db))
            check_reader(db, user)
            _control_access(db, identity, user)
            return result
        current = db.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        allowed = current["state"] in TERMINAL or (
            current["state"] == "paused" and not current["routine_id"] and not old["project_item_id"]
        )
        if current["revision"] != body.revision or not allowed:
            raise HTTPException(409, "Zuerst den laufenden Auftrag stoppen und den aktuellen Stand laden.")
        if db.execute(
            "SELECT 1 FROM tasks WHERE rerun_of=%s AND state NOT IN ('completed','failed','cancelled','interrupted')",
            (identity,),
        ).fetchone():
            raise HTTPException(409, "Ein neuer Durchlauf dieses Auftrags ist bereits aktiv.")
        if old["project_item_id"]:
            from .projects import StartItem, start_run

            item = db.execute(
                "SELECT revision FROM project_items WHERE id=%s", (old["project_item_id"],)
            ).fetchone()
            result = start_run(
                db,
                project["project_id"],
                old["project_item_id"],
                StartItem(revision=item["revision"], request_id=body.request_id),
                user,
            )
            routine = db.execute(
                "SELECT * FROM routines WHERE project_item_id=%s FOR SHARE", (old["project_item_id"],)
            ).fetchone()
            if routine:
                db.execute(
                    "UPDATE tasks SET routine_id=%s,routine_revision=%s,manual_run=true WHERE id=%s",
                    (routine["id"], routine["revision"], result["id"]),
                )
        else:
            routine = None
            if current["routine_id"]:
                routine = db.execute(
                    "SELECT * FROM routines WHERE id=%s FOR SHARE", (current["routine_id"],)
                ).fetchone()
                if not routine:
                    raise HTTPException(404, "Die Automation ist nicht mehr verfügbar.")
                if routine["watch_project"]:
                    raise HTTPException(
                        409,
                        "Bitte Mitdenken im Projekt erneut aktivieren. Dabei werden die aktuellen Quellen geprüft.",
                    )
                if db.execute(
                    "SELECT 1 FROM tasks WHERE routine_id=%s AND state NOT IN ('completed','failed','cancelled','interrupted')",
                    (routine["id"],),
                ).fetchone():
                    raise HTTPException(409, "Ein Durchlauf dieser Automation ist bereits aktiv.")
            refs = routine["service_refs"] if routine else current["service_refs"]
            snapshots = [] if routine else current["attachments"]
            validate(db, snapshots, destination=current["workspace_id"])
            from .service_tasks import references

            if references(db, [UUID(ref["id"]) for ref in refs], user, current["workspace_id"]) != refs:
                raise HTTPException(409, "Dienstfreigabe geändert. Bitte die Quellen erneut prüfen.")
            result = submit(
                NewTask(
                    workspace_id=current["workspace_id"],
                    kind=routine["kind"] if routine else current["kind"],
                    prompt=(routine["prompt"] or routine["name"]) if routine else current["prompt"],
                    target=current["target"],
                    model=current["model"],
                    persona_choice=current["persona_choice"],
                    context_ids=routine["source_ids"] if routine else current["context_ids"],
                    attachments=[ContextRef(**ref) for ref in snapshots],
                    service_ids=[UUID(ref["id"]) for ref in refs],
                    media_file=current["media_file"],
                    photo_import_id=current["photo_import_id"],
                    photo_recipe=current["photo_recipe"],
                    speech_language=current["speech_language"],
                    idempotency_key=key,
                ),
                user,
                transaction=db,
                snapshots=snapshots,
            )
            previous = history(db, identity)[:-1]
            db.execute(
                """UPDATE tasks SET title=%s,checkpoint=%s,history_snapshot=%s,
                       routine_id=%s,routine_revision=%s,manual_run=%s WHERE id=%s""",
                (
                    routine["name"] if routine else current["title"],
                    current["checkpoint"],
                    Jsonb(json.loads(json.dumps(previous, default=str))),
                    routine["id"] if routine else None,
                    routine["revision"] if routine else None,
                    bool(routine),
                    result["id"],
                ),
            )
        if project_scope:project_chat.inherit(db,result,project_scope,user)
        db.execute("UPDATE tasks SET rerun_of=%s WHERE id=%s", (identity, result["id"]))
        event(db, old["workspace_id"], "task.rerun", {"id": str(result["id"]), "previous": str(identity)})
        response = public_task(get_task(result['id'], user, transaction=db))
        check_reader(db, user)
        _control_access(db, identity, user)
    return response


class AutomationRevision(BaseModel):
    revision: int = Field(ge=1)


@router.post("/{identity}/disable-automation")
def disable_automation(identity: UUID, body: AutomationRevision, user=Depends(current_user)):
    task = get_task(identity, user)
    access(user, task["workspace_id"], True)
    with connection(user["id"]) as db:
        _control_access(db, identity, user)
        check_reader(db, user)
        row = db.execute("SELECT * FROM routines WHERE id=%s FOR UPDATE", (task["routine_id"],)).fetchone()
        if not row:
            raise HTTPException(404, "Automation nicht gefunden.")
        if row["revision"] != body.revision:
            raise HTTPException(409, "Automation inzwischen geändert. Bitte neu laden.")
        db.execute("UPDATE routines SET enabled=false,revision=revision+1 WHERE id=%s", (row["id"],))
        stopped = db.execute(
            """UPDATE tasks SET state='cancelled',revision=revision+1,updated=now()
                             WHERE routine_id=%s AND state NOT IN ('completed','failed','cancelled','interrupted')
                             RETURNING id""",
            (row["id"],),
        ).fetchall()
        for item in stopped:
            event(db, task["workspace_id"], "task.changed", {"id": str(item["id"]), "state": "cancelled"})
        event(db, task["workspace_id"], "routine.changed", {"id": str(row["id"])})
        response = public_task(get_task(identity, user, transaction=db))
        check_reader(db, user)
        _control_access(db, identity, user)
    return response


@router.get("/{identity}/events")
def activity(identity: UUID, user=Depends(current_user)):
    task = get_task(identity, user)
    with connection(user["id"]) as db:
        return db.execute(
            """SELECT id,kind,created,payload FROM events
                          WHERE workspace_id=%s AND payload->>'id'=%s AND kind LIKE 'task.%%'
                          ORDER BY id DESC LIMIT 30""",
            (task["workspace_id"], str(identity)),
        ).fetchall()
