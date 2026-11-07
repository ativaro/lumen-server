"""Explicit execution controls. Reruns are new tasks; earlier results remain intact."""

import json
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from psycopg.errors import LockNotAvailable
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


def _check_rerun(db, current, body, project_item_id):
    allowed = current["state"] in TERMINAL or (
        current["state"] == "paused" and not current["routine_id"] and not project_item_id
    )
    if current["revision"] != body.revision or not allowed:
        raise HTTPException(409, "Zuerst den laufenden Auftrag stoppen und den aktuellen Stand laden.")
    if db.execute(
        "SELECT 1 FROM tasks WHERE rerun_of=%s AND state NOT IN ('completed','failed','cancelled','interrupted')",
        (current["id"],),
    ).fetchone():
        raise HTTPException(409, "Ein neuer Durchlauf dieses Auftrags ist bereits aktiv.")


@router.post("/{identity}/rerun")
def rerun(identity: UUID, body: Rerun, user=Depends(current_user)):
    old = get_task(identity, user)
    if old['kind']=='compose_pdf':
        raise HTTPException(409,'PDF-Aufträge in Lumen Compose mit der gewünschten Bearbeitung erneut anlegen.')
    access(user, old["data_owner"], True)
    key = f"rerun:{identity}:{body.request_id}"
    with connection(user["id"]) as db:
        _control_access(db, identity, user)
        check_reader(db, user)
        from .code_project_access import task_origin
        if task_origin(db,identity,executing=False):
            raise HTTPException(409,'Coding-Aufträge in Lumen Code mit dem aktuellen Dateistand erneut starten.')
        from . import project_chat
        project_scope=project_chat.lookup(db,identity)
        if project_scope:project_chat.lock(db,project_scope)
        from .code_library import check_task_entry
        check_task_entry(db,identity)
        if old["project_item_id"]:
            from .projects import collection, locked_items

            project = db.execute("SELECT project_id FROM project_items WHERE id=%s", (old["project_item_id"],)).fetchone()
            if not project:
                raise HTTPException(404, "Projektaufgabe nicht mehr freigegeben.")
            collection(db, project["project_id"], write=True)
            items = locked_items(db, project["project_id"])
        else:
            if old["actor_id"] != user["id"]:
                raise HTTPException(403, "Nur eigene Aufträge können erneut ausgeführt werden.")
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),)
            )
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                ("task-space:" + str(old["data_owner"]),),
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
        candidate = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
        association = db.execute("SELECT item_id FROM project_runs WHERE task_id=%s", (identity,)).fetchone()
        if (not candidate or candidate["data_owner"] != old["data_owner"]
            or (association["item_id"] if association else None) != old["project_item_id"]):
            raise HTTPException(409, "Auftrag oder Quellen inzwischen geändert. Bitte neu laden.")
        _check_rerun(db, candidate, body, old["project_item_id"])
        from .jobs import lock_photo_source
        lock_photo_source(db, candidate["kind"], candidate["media_file"], candidate["data_owner"])
        if old["project_item_id"]:
            from .projects import StartItem, _prepare_run

            routine = db.execute(
                "SELECT * FROM routines WHERE project_item_id=%s FOR SHARE", (old["project_item_id"],)
            ).fetchone()
            start = StartItem(revision=items[old["project_item_id"]]["revision"], request_id=body.request_id)
            prepared = _prepare_run(db, project["project_id"], old["project_item_id"], start, user)
        else:
            selected_routine = None
            if candidate["routine_id"]:
                try:
                    with db.transaction():
                        selected_routine = db.execute(
                            "SELECT * FROM routines WHERE id=%s FOR SHARE NOWAIT", (candidate["routine_id"],)
                        ).fetchone()
                except LockNotAvailable:
                    raise HTTPException(503, "Die Automation wird gerade bearbeitet. Bitte gleich erneut versuchen.",
                                        headers={"Retry-After": "1"}) from None
            snapshots = [] if candidate["routine_id"] else candidate["attachments"]
            validate(db, snapshots, destination=candidate["data_owner"])
        current = db.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        _check_rerun(db, current, body, old["project_item_id"])
        if old["project_item_id"]:
            from .projects import _publish_run

            result = _publish_run(db, project["project_id"], old["project_item_id"], start, user, prepared)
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
            selected_fields = (
                "data_owner", "actor_id", "routine_id", "attachments", "service_refs",
                "kind", "prompt", "target", "model", "persona_choice", "context_ids",
                "media_file", "photo_import_id", "photo_recipe", "speech_language",
            )
            if routine != selected_routine or any(current[field] != candidate[field] for field in selected_fields):
                raise HTTPException(409, "Auftrag oder Quellen inzwischen geändert. Bitte neu laden.")
            # Recheck only the same fixed references after the task wait; copies stay untouched.
            validate(db, snapshots, destination=current["data_owner"])
            refs = routine["service_refs"] if routine else current["service_refs"]
            from .service_tasks import references

            if references(db, [UUID(ref["id"]) for ref in refs], user, current["data_owner"]) != refs:
                raise HTTPException(409, "Dienstfreigabe geändert. Bitte die Quellen erneut prüfen.")
            result = submit(
                NewTask(
                    data_owner=current["data_owner"],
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
        event(db, old["data_owner"], "task.rerun", {"id": str(result["id"]), "previous": str(identity)})
        response = public_task(get_task(result['id'], user, transaction=db))
        check_reader(db, user)
        _control_access(db, identity, user)
    return response


class AutomationRevision(BaseModel):
    revision: int = Field(ge=1)


@router.post("/{identity}/disable-automation")
def disable_automation(identity: UUID, body: AutomationRevision, user=Depends(current_user)):
    task = get_task(identity, user)
    access(user, task["data_owner"], True)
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
            event(db, task["data_owner"], "task.changed", {"id": str(item["id"]), "state": "cancelled"})
        event(db, task["data_owner"], "routine.changed", {"id": str(row["id"])})
        response = public_task(get_task(identity, user, transaction=db))
        check_reader(db, user)
        _control_access(db, identity, user)
    return response


@router.get("/{identity}/events")
def activity(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task = get_task(identity, user, transaction=db)
        rows = db.execute(
            """SELECT id,kind,created,payload FROM events
                          WHERE data_owner=%s AND payload->>'id'=%s AND kind LIKE 'task.%%'
                          ORDER BY id DESC LIMIT 30""",
            (task["data_owner"], str(identity)),
        ).fetchall()
        get_task(identity, user, transaction=db)
        return rows
