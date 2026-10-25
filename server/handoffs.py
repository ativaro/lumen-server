"""Checkpoint-only ownership transfers. Generation fences reject obsolete executors."""

import hashlib
import json
from uuid import UUID, uuid4
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException
from .auth import current_user
from .content import access, event
from .context import validate, text, sources
from .db import connection
from .devices import device_user, require
from .jobs import get_task, check_limits, public_task
from .data_ownership import DataOwner

router = APIRouter()


class Handoff(BaseModel):
    revision: int = Field(ge=1)
    target: str = Field(max_length=80)
    checkpoint: str = Field(min_length=1, max_length=20000)
    idempotency_key: str = Field(min_length=1, max_length=128)


@router.post("/api/tasks/{identity}/handoff")
def transfer(identity: UUID, body: Handoff, user=Depends(current_user)):
    task = get_task(identity, user)
    access(user, task["data_owner"], True)
    digest = hashlib.sha256(json.dumps(body.model_dump(), sort_keys=True).encode()).hexdigest()
    with connection(user["id"]) as db:
        from .code_library import check_task_entry
        check_task_entry(db,identity)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("task-owner:" + str(task["data_owner"]),),
        )
        task = db.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        existing = db.execute(
            "SELECT * FROM handoffs WHERE task_id=%s AND idempotency_key=%s", (identity, body.idempotency_key)
        ).fetchone()
        if existing:
            if existing["request_hash"] != digest:
                raise HTTPException(409, "Diese Übergabe-ID wurde anders verwendet.")
            return {k: v for k, v in existing.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}
        check_limits(db, user["id"], task["data_owner"])
        if task["revision"] != body.revision or task["state"] not in ("completed", "paused", "interrupted"):
            raise HTTPException(
                409, "Vor der Übergabe muss der Auftrag an einem bestätigten Checkpoint angehalten sein."
            )
        if task.get("service_refs"):
            raise HTTPException(
                409, "Dienstaufträge bleiben auf dem Server; das Ergebnis kann geteilt werden."
            )
        if task["routine_id"] or task["kind"] != "assistant":
            raise HTTPException(409, "Nur eigenständige Gesprächsaufträge können übergeben werden.")
        if task["handoff_hops"] >= 4:
            raise HTTPException(
                409, "Maximal vier Übergaben pro Auftrag. Für weitere Arbeit einen neuen Auftrag anlegen."
            )
        if task["actor_id"] != user["id"] or body.target == task["target"]:
            raise HTTPException(403, "Nur eigene Aufträge an ein anderes Ziel übergeben.")
        if task['data_owner'] != DataOwner(UUID(str(user['id']))):
            raise HTTPException(403, "Geräteübergaben sind nur für eigene persönliche Aufträge möglich.")
        db.execute('SELECT lumen_lock_data_owner(%s,true)', (task['data_owner'],))
        if body.target != "server":
            try:
                device = UUID(body.target)
            except ValueError:
                raise HTTPException(400, "Ungültiges Zielgerät.") from None
            with connection() as lookup:
                permitted = lookup.execute(
                    "SELECT capabilities FROM devices WHERE id=%s AND user_id=%s AND NOT revoked AND ARRAY['tasks','desktop']::text[] <@ capabilities",
                    (device, user["id"]),
                ).fetchone()
            if (
                permitted
                and any(ref["kind"] == "file" for ref in task["attachments"])
                and "artifacts" not in permitted["capabilities"]
            ):
                raise HTTPException(403, "Dateikontext erfordert die Freigabe für Artefakte.")
            if not permitted:
                raise HTTPException(403, "Zielgerät ist nicht freigegeben.")
        validate(db, task["attachments"], destination=task["data_owner"])
        sources(db, task["context_ids"], destination=task["data_owner"])
        generation = task["generation"] + 1
        row = db.execute(
            "INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,artifact_id,idempotency_key,request_hash) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                uuid4(),
                identity,
                task["data_owner"],
                generation,
                task["target"],
                body.target,
                body.checkpoint,
                task["artifact_id"],
                body.idempotency_key,
                digest,
            ),
        ).fetchone()
        db.execute(
            "UPDATE tasks SET target=%s,generation=%s,handoff_hops=handoff_hops+1,checkpoint=%s,state=%s,result='',error='',artifact_id=NULL,lease_until=NULL,expires=now()+interval '1 hour',revision=revision+1,updated=now() WHERE id=%s",
            (
                body.target,
                generation,
                body.checkpoint,
                "queued" if body.target == "server" else "waiting_device",
                identity,
            ),
        )
        if body.target == "server":
            db.execute(
                "INSERT INTO outbox(task_id) VALUES(%s) ON CONFLICT(task_id) DO UPDATE SET queued=false",
                (identity,),
            )
        event(db, task["data_owner"], "task.handoff", {"id": str(identity), "generation": generation})
        return {k: v for k, v in row.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}


@router.get("/api/tasks/{identity}/handoffs")
def history(identity: UUID, user=Depends(current_user)):
    get_task(identity, user)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT id,generation,source,target,checkpoint,artifact_id,created FROM handoffs WHERE task_id=%s ORDER BY generation",
            (identity,),
        ).fetchall()


@router.post("/api/tasks/{identity}/pause")
def pause(identity: UUID, user=Depends(current_user)):
    task = get_task(identity, user)
    access(user, task["data_owner"], True)
    with connection(user["id"]) as db:
        from . import desktop_app_tasks
        desktop_app_tasks.lock(db, identity)
        desktop_app_tasks.access(db, identity, user)
        desktop_app_tasks.check_reader(db, user)
        db.execute(
            "UPDATE tasks SET state=CASE WHEN state IN ('queued','waiting_device') THEN 'paused' ELSE 'pause_requested' END,revision=revision+1 WHERE id=%s AND state IN ('queued','running','device_running','waiting_device')",
            (identity,),
        )
        event(db, task["data_owner"], "task.changed", {"id": str(identity)})
        response = public_task(get_task(identity, user, transaction=db))
        desktop_app_tasks.check_reader(db, user)
        desktop_app_tasks.lock(db, identity)
        desktop_app_tasks.access(db, identity, user)
    return response


class Generation(BaseModel):
    generation: int = Field(ge=1)
    revision: int = Field(ge=1)


def owned(db, identity, user):
    require(user, "desktop")
    require(user, "tasks")
    task = db.execute(
        "SELECT * FROM tasks WHERE id=%s AND data_owner=%s AND actor_id=%s AND target=%s FOR UPDATE",
        (identity, user["data_owner"], user["id"], str(user["device_id"])),
    ).fetchone()
    if not task:
        raise HTTPException(404, "Übergabe nicht gefunden.")
    if any(ref["kind"] == "file" for ref in task["attachments"]):
        require(user, "artifacts")
    return task


@router.get("/bridge/tasks/{identity}/handoff")
def preview(identity: UUID, user=Depends(device_user)):
    with connection(user["id"]) as db:
        task = owned(db, identity, user)
        return {
            k: task[k]
            for k in ("id", "title", "prompt", "checkpoint", "generation", "revision", "state", "expires")
        }


@router.post("/bridge/tasks/{identity}/claim")
def claim(identity: UUID, body: Generation, user=Depends(device_user)):
    with connection(user["id"]) as db:
        task = owned(db, identity, user)
        if (
            task["generation"] != body.generation
            or task["revision"] != body.revision
            or task["state"] != "waiting_device"
        ):
            raise HTTPException(409, "Diese Übergabe wurde bereits übernommen oder geändert.")
        validate(db, task["attachments"], destination=task["data_owner"])
        context = text(db, task["attachments"], destination=task["data_owner"])
        # Legacy explicit note selection remains explicit, never expand to all notes.
        for note in sources(db, task["context_ids"], destination=task["data_owner"]):
            context += "\n\n" + note["title"] + "\n" + note["body"]
        if len(context) > 60000:
            raise HTTPException(413, "Der freigegebene Kontext überschreitet 60.000 Zeichen.")
        row = db.execute(
            "UPDATE tasks SET state='device_running',lease_until=now()+interval '60 seconds',revision=revision+1 WHERE id=%s AND expires>now() RETURNING *",
            (identity,),
        ).fetchone()
        if not row:
            raise HTTPException(410, "Übergabe abgelaufen.")
        event(db, task["data_owner"], "task.changed", {"id": str(identity)})
        return {
            **{k: row[k] for k in ("id", "prompt", "checkpoint", "generation", "revision")},
            "context": context,
        }


@router.post("/bridge/tasks/{identity}/lease")
def renew(identity: UUID, body: Generation, user=Depends(device_user)):
    with connection(user["id"]) as db:
        task = owned(db, identity, user)
        if (
            task["generation"] != body.generation
            or task["revision"] != body.revision
            or task["state"] != "device_running"
        ):
            raise HTTPException(409, "Die Ausführungszuständigkeit ist nicht mehr gültig.")
        validate(db, task["attachments"], destination=task["data_owner"])
        sources(db, task["context_ids"], destination=task["data_owner"])
        row = db.execute(
            "UPDATE tasks SET lease_until=now()+interval '60 seconds' WHERE id=%s AND lease_until>now() RETURNING id",
            (identity,),
        ).fetchone()
        if not row:
            raise HTTPException(410, "Ausführungsfreigabe abgelaufen.")
    return {"ok": True}


@router.post("/bridge/tasks/{identity}/paused")
def paused(identity: UUID, body: Generation, user=Depends(device_user)):
    with connection(user["id"]) as db:
        task = owned(db, identity, user)
        if task["generation"] != body.generation or not (
            task["revision"] == body.revision
            and task["state"] in ("waiting_device", "device_running")
            or task["revision"] == body.revision + 1
            and task["state"] == "pause_requested"
        ):
            raise HTTPException(409, "Veraltete Ausführung.")
        db.execute(
            "UPDATE tasks SET state='paused',revision=revision+1,lease_until=NULL WHERE id=%s AND state IN ('waiting_device','device_running','pause_requested')",
            (identity,),
        )
        event(db, task["data_owner"], "task.changed", {"id": str(identity)})
    return {"ok": True}
