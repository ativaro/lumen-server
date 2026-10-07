"""Workspace-owned household records and explicit deadline checks; no implicit actions."""

from datetime import date, datetime, time, timezone
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from .auth import current_user
from .content import access, event
from .db import connection

router = APIRouter(prefix="/api/household")


def check_device(user):
    if "device_id" in user:
        from .devices import require

        require(user, "household")


class Entry(BaseModel):
    id: UUID
    workspace_id: UUID
    kind: Literal["device", "contract", "event"] = "contract"
    title: str = Field(min_length=1, max_length=160)
    provider: str = Field(default="", max_length=160)
    reference: str = Field(default="", max_length=160)
    starts: date | None = None
    due: date | None = None
    remind_days: int = Field(default=30, ge=0, le=365)
    notes: str = Field(default="", max_length=8000)
    file_ids: list[UUID] = Field(default_factory=list, max_length=20)
    archived: bool = False
    revision: int = Field(default=0, ge=0)

    @field_validator("starts", "due", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if value is not None and (not isinstance(value, str) or len(value) != 10):
            raise ValueError("Use an ISO calendar date")
        return value


@router.get("")
def entries(
    workspace: UUID,
    user=Depends(current_user),
    archived: bool = False,
    offset: int = Query(default=0, ge=0, le=1000000),
):
    check_device(user)
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            """SELECT h.*,COALESCE((SELECT jsonb_agg(jsonb_build_object('id',f.id,'name',f.name,'version',f.version))
            FROM files f WHERE f.workspace_id=h.workspace_id AND f.id=ANY(h.file_ids)),'[]'::jsonb) linked_files
            FROM household h WHERE workspace_id=%s AND archived=%s ORDER BY due NULLS LAST,title,id LIMIT 500 OFFSET %s""",
            (workspace, archived, offset),
        ).fetchall()


@router.put("/{identity}")
def save(identity: UUID, body: Entry, user=Depends(current_user)):
    if identity != body.id:
        raise HTTPException(400, "Eintrag und Adresse stimmen nicht überein.")
    check_device(user)
    if body.file_ids and "device_id" in user:
        from .devices import require

        require(user, "artifacts")
    access(user, body.workspace_id, True)
    values = body.model_dump()
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(body.workspace_id),))
        found = db.execute("SELECT * FROM household WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if found:
            if found["workspace_id"] != body.workspace_id:
                raise HTTPException(403, "Dieser Eintrag gehört zu einem anderen Bereich.")
            # A lost successful response may be retried with the identical previous revision.
            if all(found[key] == value for key, value in values.items() if key != "revision"):
                return found
            if found["revision"] != body.revision:
                raise HTTPException(409, "Dieser Eintrag wurde inzwischen geändert. Bitte neu laden.")
        elif body.revision:
            raise HTTPException(404, "Eintrag nicht gefunden.")
        if len(set(body.file_ids)) != len(body.file_ids):
            raise HTTPException(400, "Belege nur einmal auswählen.")
        if body.file_ids:
            count = db.execute(
                "SELECT count(*) n FROM files WHERE workspace_id=%s AND id=ANY(%s::uuid[])",
                (body.workspace_id, body.file_ids),
            ).fetchone()["n"]
            if count != len(body.file_ids):
                raise HTTPException(403, "Ein Beleg ist nicht in diesem Arbeitsraum freigegeben.")
        if not body.archived and (not found or found["archived"]):
            if (
                db.execute(
                    "SELECT count(*) n FROM household WHERE workspace_id=%s AND NOT archived",
                    (body.workspace_id,),
                ).fetchone()["n"]
                >= 500
            ):
                raise HTTPException(
                    409, "Maximal 500 aktive Haushaltseinträge. Bitte alte Einträge archivieren."
                )
        if found:
            row = db.execute(
                """UPDATE household SET kind=%(kind)s,title=%(title)s,provider=%(provider)s,
                reference=%(reference)s,starts=%(starts)s,due=%(due)s,remind_days=%(remind_days)s,
                notes=%(notes)s,file_ids=%(file_ids)s,archived=%(archived)s,revision=revision+1,updated=now()
                WHERE id=%(id)s AND workspace_id=%(workspace_id)s RETURNING *""",
                values,
            ).fetchone()
        else:
            row = db.execute(
                """INSERT INTO household(id,workspace_id,kind,title,provider,reference,starts,due,remind_days,notes,file_ids,archived)
                VALUES(%(id)s,%(workspace_id)s,%(kind)s,%(title)s,%(provider)s,%(reference)s,%(starts)s,%(due)s,%(remind_days)s,%(notes)s,%(file_ids)s,%(archived)s) ON CONFLICT(id) DO NOTHING RETURNING *""",
                values,
            ).fetchone()
            if not row:
                raise HTTPException(409, "Diese Eintrags-ID ist bereits vergeben.")
        event(db, body.workspace_id, "household.changed", {"id": str(identity)})
        return row


def deadlines(task, now=None):
    from .findings import Evaluation, Finding

    now = now or datetime.now(timezone.utc)
    with connection(task["actor_id"]) as db:
        routine = db.execute(
            "SELECT timezone FROM routines WHERE id=%s", (task.get("routine_id"),)
        ).fetchone()
        zone = ZoneInfo(routine["timezone"] if routine else "UTC")
        today = now.astimezone(zone).date()
        rows = db.execute(
            """SELECT id,title,due FROM household WHERE workspace_id=%s AND NOT archived
            AND due IS NOT NULL AND due - remind_days <= %s ORDER BY due,id LIMIT 500""",
            (task["workspace_id"], today),
        ).fetchall()
    summary = "\n".join(f"{r['due'].isoformat()} · {r['title']}" for r in rows)
    # Trusted DB records are bounded at 500; the model's ten-finding schema stays unchanged.
    return Evaluation.model_construct(
        summary=(summary[:15900] + ("\n…" if len(summary) > 15900 else "")) or "Keine anstehenden Fristen.",
        findings=[
            Finding(
                key="household:" + str(r["id"]),
                title=r["title"],
                detail=r["due"].isoformat(),
                due=datetime.combine(r["due"], time.min, zone),
            )
            for r in rows
        ],
    )
