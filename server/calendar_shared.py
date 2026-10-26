"""Lumen calendars: explicit invitations and revocable per-calendar roles."""
from datetime import date, datetime, time, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import task_lock, email_address

router = APIRouter(prefix="/local")


class CalendarBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    title: str = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def title_text(cls, text):
        if not text.strip() or "\0" in text:
            raise ValueError("Kalendername erforderlich.")
        return text.strip()


class CalendarEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=100)
    archived: bool = False

    @field_validator("title")
    @classmethod
    def title_text(cls, text):
        return CalendarBody.title_text(text)


class MailSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: UUID
    uid: int = Field(ge=1, le=4294967295)
    validity: int = Field(ge=1, le=4294967295)
    folder: str = Field(default="INBOX", max_length=1400)


class EventBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(default=1, ge=1)
    title: str = Field(min_length=1, max_length=200)
    start: datetime | date
    end: datetime | date
    description: str = Field(default="", max_length=12000)
    location: str = Field(default="", max_length=500)
    source: MailSource | None = None

    @field_validator("start", "end", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def valid(self):
        self.title = self.title.strip()
        if not self.title or "\0" in self.title + self.description + self.location:
            raise ValueError("Ungültiger Termininhalt.")
        if type(self.start) is not type(self.end):
            raise ValueError("Das Ende muss nach dem Beginn liegen.")
        if isinstance(self.start, datetime) and (self.start.tzinfo is None or self.end.tzinfo is None):
            raise ValueError("Zeitzone erforderlich.")
        if self.end <= self.start:
            raise ValueError("Das Ende muss nach dem Beginn liegen.")
        return self


class ShareBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    role: Literal["reader", "editor"] = "reader"
    revision: int = Field(ge=1)


class ShareEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["reader", "editor"]
    revision: int = Field(ge=1)


class Membership(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grant_id: UUID
    action: Literal["accept", "decline", "leave"]


def guard(db, identity, user, *, owner=False, write=False, membership=False):
    task_lock(db, user)
    if (owner or membership) and user.get("task_id"):
        raise HTTPException(403, "Kalenderfreigaben nur persönlich verwalten.")
    exclusive = owner or membership
    fn = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    db.execute("SELECT " + fn + "(hashtextextended(%s,0))", ("shared-calendar:" + str(identity),))
    row = db.execute(
        "SELECT *,lumen_calendar_role(id) AS role FROM inbox_calendars WHERE id=%s", (identity,)
    ).fetchone()
    if not row or row["archived"]:
        raise HTTPException(404, "Kalender nicht verfügbar.")
    if owner and row["role"] != "owner":
        raise HTTPException(403, "Nur der Eigentümer kann diesen Kalender verwalten.")
    if not membership and row["role"] == "invited":
        raise HTTPException(403, "Bitte die Kalendereinladung zuerst annehmen.")
    if write and row["role"] not in ("owner", "editor"):
        raise HTTPException(403, "Dieser Kalender ist nur zum Ansehen freigegeben.")
    return row


def calendar_record(row):
    return {k: row[k] for k in ("id", "owner_id", "title", "revision", "created", "updated")}


def event_record(row, user):
    payload = dict(row["payload"])
    if row["creator_id"] != user["id"]:
        payload.pop("source", None)
    return dict(payload, **{k: row[k] for k in ("id", "calendar_id", "revision", "created", "updated")})


def timestamp(value):
    return value if isinstance(value, datetime) else datetime.combine(value, time(), timezone.utc)


@router.get("")
def calendars(user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        rows = db.execute(
            "SELECT *,lumen_calendar_role(id) AS role FROM inbox_calendars WHERE NOT archived ORDER BY created,id"
        ).fetchall()
        invitations = {r["calendar_id"]: r["id"] for r in db.execute(
            "SELECT id,calendar_id FROM inbox_calendar_members WHERE recipient_id=%s", (user["id"],)
        ).fetchall()}
    with connection() as lookup:
        names = {r["id"]: r["name"] for r in lookup.execute(
            "SELECT id,name FROM users WHERE id=ANY(%s::uuid[])", (list({r["owner_id"] for r in rows}),)
        ).fetchall()}
    return [dict(calendar_record(r), role=r["role"], owner_name=names.get(r["owner_id"], ""),
                 grant_id=invitations.get(r["id"])) for r in rows]


@router.post("")
def create(body: CalendarBody, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        old = db.execute("SELECT * FROM inbox_calendars WHERE id=%s", (body.id,)).fetchone()
        if old:
            if old["owner_id"] != user["id"] or old["title"] != body.title or old["archived"]:
                raise HTTPException(409, "Diese Kalenderkennung wird bereits verwendet.")
            return dict(calendar_record(old), role="owner")
        row = db.execute(
            "INSERT INTO inbox_calendars(id,owner_id,title) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *",
            (body.id, user["id"], body.title),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Diese Kalenderkennung wird bereits verwendet.")
        return dict(calendar_record(row), role="owner")


@router.put("/{identity}")
def edit(identity: UUID, body: CalendarEdit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = guard(db, identity, user, owner=True)
        if row["revision"] != body.revision:
            raise HTTPException(409, "Kalender inzwischen geändert. Bitte neu laden.")
        result = db.execute(
            "UPDATE inbox_calendars SET title=%s,archived=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
            (body.title, body.archived, identity),
        ).fetchone()
        return calendar_record(result)


@router.get("/{identity}/events")
def events(identity: UUID, start: date, end: date, after: UUID | None = None, user=Depends(current_user)):
    if not 0 < (end - start).days <= 366:
        raise HTTPException(400, "Bitte einen Zeitraum von höchstens einem Jahr wählen.")
    with connection(user["id"]) as db:
        guard(db, identity, user)
        rows = db.execute(
            """SELECT * FROM inbox_calendar_events WHERE calendar_id=%s AND starts_at<%s AND ends_at>%s
               AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 201""",
            (identity, timestamp(end), timestamp(start), after, after),
        ).fetchall()
        return dict(items=[event_record(r, user) for r in rows[:200]],
                    next=rows[199]["id"] if len(rows) > 200 else None)


def save_event(db, identity, body, user, update):
    guard(db, identity, user, write=True)
    if body.source:
        from .inbox import owned
        owned(db, body.source.account_id, user)
    values = body.model_dump(mode="json", exclude={"id", "revision"})
    if update:
        previous = db.execute("SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s",
                              (body.id, identity)).fetchone()
        if previous and previous["creator_id"] != user["id"]:
            if body.source is not None:
                raise HTTPException(403, "Die private Originalquelle bleibt beim Ersteller des Termins.")
            values["source"] = previous["payload"].get("source")
        row = db.execute(
            """UPDATE inbox_calendar_events SET payload=%s,starts_at=%s,ends_at=%s,revision=revision+1,updated=now()
               WHERE calendar_id=%s AND id=%s AND revision=%s RETURNING *""",
            (Jsonb(values), timestamp(body.start), timestamp(body.end), identity, body.id, body.revision),
        ).fetchone()
    else:
        row = db.execute(
            """INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at)
               VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
            (body.id, identity, user["id"], Jsonb(values), timestamp(body.start), timestamp(body.end)),
        ).fetchone()
        if not row:
            old = db.execute("SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s",
                             (body.id, identity)).fetchone()
            if old and old["creator_id"] == user["id"] and old["payload"] == values:
                return event_record(old, user)
    if not row:
        raise HTTPException(409, "Termin inzwischen geändert. Bitte neu laden.")
    return event_record(row, user)


@router.post("/{identity}/events")
def create_event(identity: UUID, body: EventBody, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return save_event(db, identity, body, user, False)


@router.put("/{identity}/events/{event_id}")
def edit_event(identity: UUID, event_id: UUID, body: EventBody, user=Depends(current_user)):
    if event_id != body.id:
        raise HTTPException(400, "Die Terminkennung stimmt nicht überein.")
    with connection(user["id"]) as db:
        return save_event(db, identity, body, user, True)


@router.delete("/{identity}/events/{event_id}")
def remove_event(identity: UUID, event_id: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, write=True)
        if not db.execute(
            "DELETE FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s AND revision=%s RETURNING id",
            (event_id, identity, revision),
        ).fetchone():
            raise HTTPException(409, "Termin inzwischen geändert. Bitte neu laden.")
    return {"ok": True}


def share_record(row):
    return {k: row[k] for k in ("id", "recipient_id", "role", "state", "revision")}


@router.get("/{identity}/shares")
def shares(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, owner=True)
        rows = db.execute("SELECT * FROM inbox_calendar_members WHERE calendar_id=%s ORDER BY created,id",
                          (identity,)).fetchall()
    with connection() as lookup:
        people = {r["id"]: dict(r) for r in lookup.execute(
            "SELECT id,name,email FROM users WHERE id=ANY(%s::uuid[])", ([r["recipient_id"] for r in rows],)
        ).fetchall()}
    return [dict(share_record(r), person=people.get(r["recipient_id"])) for r in rows]


@router.post("/{identity}/shares")
def invite(identity: UUID, body: ShareBody, user=Depends(current_user)):
    from uuid import uuid4
    email_address(body.email)
    with connection(user["id"]) as db:
        row = guard(db, identity, user, owner=True)
        if row["revision"] != body.revision:
            raise HTTPException(409, "Kalender inzwischen geändert. Bitte neu laden.")
        with connection() as lookup:
            person = lookup.execute("SELECT id FROM users WHERE lower(email)=%s AND active",
                                    (body.email.strip().lower(),)).fetchone()
        if not person or person["id"] == user["id"]:
            raise HTTPException(400, "Aktives anderes Lumen-Konto auf diesem Server erforderlich.")
        old = db.execute("SELECT * FROM inbox_calendar_members WHERE calendar_id=%s AND recipient_id=%s",
                         (identity, person["id"])).fetchone()
        if old:
            if old["role"] != body.role:
                raise HTTPException(409, "Diese Person wurde bereits eingeladen. Bearbeite die bestehende Freigabe.")
            return share_record(old)
        result = db.execute(
            "INSERT INTO inbox_calendar_members(id,calendar_id,recipient_id,role) VALUES(%s,%s,%s,%s) RETURNING *",
            (uuid4(), identity, person["id"], body.role),
        ).fetchone()
        return share_record(result)


@router.put("/{identity}/shares/{grant_id}")
def edit_share(identity: UUID, grant_id: UUID, body: ShareEdit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, owner=True)
        row = db.execute(
            """UPDATE inbox_calendar_members SET role=%s,revision=revision+1,updated=now()
               WHERE id=%s AND calendar_id=%s AND revision=%s RETURNING *""",
            (body.role, grant_id, identity, body.revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
        return share_record(row)


@router.delete("/{identity}/shares/{grant_id}")
def remove_share(identity: UUID, grant_id: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, owner=True)
        if not db.execute(
            "DELETE FROM inbox_calendar_members WHERE calendar_id=%s AND id=%s AND revision=%s RETURNING id",
            (identity, grant_id, revision),
        ).fetchone():
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
    return {"ok": True}


@router.post("/{identity}/membership")
def membership(identity: UUID, body: Membership, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, membership=True)
        if body.action == "accept":
            result = db.execute("SELECT lumen_calendar_accept(%s,%s) AS accepted",
                                (identity, body.grant_id)).fetchone()["accepted"]
        else:
            result = bool(db.execute(
                "DELETE FROM inbox_calendar_members WHERE calendar_id=%s AND id=%s AND recipient_id=%s RETURNING id",
                (identity, body.grant_id, user["id"]),
            ).fetchone())
        if not result:
            raise HTTPException(409, "Diese Einladung ist nicht mehr aktuell.")
    return {"ok": True}
