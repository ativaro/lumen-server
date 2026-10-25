"""Account household records and explicit deadline checks; no implicit actions."""

from datetime import date, datetime, time, timezone
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .auth import current_user
from .content import access, event, personal_owner
from .db import connection

router = APIRouter(prefix="/api/household")


def check_device(user):
    if "device_id" in user:
        from .devices import require

        require(user, "household")


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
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
    user=Depends(current_user),
    archived: bool = False,
    offset: int = Query(default=0, ge=0, le=1000000),
):
    return list_entries(user, archived, offset)


def list_entries(user, archived=False, offset=0, *, destination=None):
    from .context import audience_storages

    check_device(user)
    with connection(user["id"]) as db:
        allowed = audience_storages(db, destination)
        rows = db.execute(
            """SELECT h.*,lumen_data_role(h.data_owner) IN ('manager','editor') AS can_write,COALESCE((SELECT jsonb_agg(jsonb_build_object('id',f.id,'name',f.name,'version',f.version))
            FROM files f WHERE f.id=ANY(h.file_ids) AND (%(allowed)s::lumen_data_owner[] IS NULL OR f.data_owner=ANY(%(allowed)s::lumen_data_owner[]))),'[]'::jsonb) linked_files
            FROM household h WHERE archived=%(archived)s AND (%(allowed)s::lumen_data_owner[] IS NULL OR h.data_owner=ANY(%(allowed)s::lumen_data_owner[]))
            ORDER BY due NULLS LAST,title,id LIMIT 500 OFFSET %(offset)s""",
            dict(archived=archived, offset=offset, allowed=allowed),
        ).fetchall()
    if destination is not None:
        for row in rows:
            row["file_ids"] = [item["id"] for item in row["linked_files"]]
    return [{k: v for k, v in row.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")} for row in rows]

@router.put("/{identity}")
def save(identity: UUID, body: Entry, user=Depends(current_user)):
    if identity != body.id:
        raise HTTPException(400, "Eintrag und Adresse stimmen nicht überein.")
    check_device(user)
    if body.file_ids and "device_id" in user:
        from .devices import require

        require(user, "artifacts")
    values = body.model_dump()
    with connection(user["id"]) as db:
        found = db.execute("SELECT * FROM household WHERE id=%s", (identity,)).fetchone()
        owner = found["data_owner"] if found else personal_owner(user)
        access(user, owner, True)
        values["data_owner"] = owner
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
        if found:
            found = db.execute("SELECT * FROM household WHERE id=%s FOR UPDATE", (identity,)).fetchone()
            if not found:
                raise HTTPException(404, "Eintrag nicht mehr zum Bearbeiten freigegeben.")
            # A lost successful response may be retried with the identical previous revision.
            if all(found[key] == value for key, value in values.items() if key != "revision"):
                return {**{k: v for k, v in found.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}, "can_write": True}
            if found["revision"] != body.revision:
                raise HTTPException(409, "Dieser Eintrag wurde inzwischen geändert. Bitte neu laden.")
        elif body.revision:
            raise HTTPException(404, "Eintrag nicht gefunden.")
        if len(set(body.file_ids)) != len(body.file_ids):
            raise HTTPException(400, "Belege nur einmal auswählen.")
        if body.file_ids:
            count = db.execute(
                "SELECT count(*) n FROM files WHERE id=ANY(%s::uuid[])",
                (body.file_ids,),
            ).fetchone()["n"]
            if count != len(body.file_ids):
                raise HTTPException(403, "Ein Beleg ist nicht für dein Konto freigegeben.")
        if not body.archived and (not found or found["archived"]):
            if (
                db.execute(
                    "SELECT count(*) n FROM household WHERE data_owner=%s AND NOT archived",
                    (owner,),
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
                WHERE id=%(id)s AND data_owner=%(data_owner)s RETURNING *""",
                values,
            ).fetchone()
        else:
            row = db.execute(
                """INSERT INTO household(id,data_owner,kind,title,provider,reference,starts,due,remind_days,notes,file_ids,archived)
                VALUES(%(id)s,%(data_owner)s,%(kind)s,%(title)s,%(provider)s,%(reference)s,%(starts)s,%(due)s,%(remind_days)s,%(notes)s,%(file_ids)s,%(archived)s) ON CONFLICT(id) DO NOTHING RETURNING *""",
                values,
            ).fetchone()
            if not row:
                raise HTTPException(409, "Diese Eintrags-ID ist bereits vergeben.")
        event(db, owner, "household.changed", {"id": str(identity)})
        return {**{k: v for k, v in row.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}, "can_write": True}


def deadlines(task, now=None):
    from .findings import Evaluation, Finding

    now = now or datetime.now(timezone.utc)
    with connection(task["actor_id"]) as db:
        routine = db.execute(
            "SELECT timezone FROM routines WHERE id=%s", (task.get("routine_id"),)
        ).fetchone()
        zone = ZoneInfo(routine["timezone"] if routine else "UTC")
        today = now.astimezone(zone).date()
        from .context import audience_storages
        allowed = audience_storages(db, task["data_owner"])
        rows = db.execute(
            """SELECT id,title,due FROM household WHERE NOT archived
            AND data_owner=ANY(%s::lumen_data_owner[]) AND due IS NOT NULL AND due - remind_days <= %s
            ORDER BY due,id LIMIT 500""",
            (allowed, today),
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
