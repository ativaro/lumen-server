"""One user's Lumen inbox, shared by web and paired devices. No foreign-app ingestion."""

from datetime import datetime, timezone, timedelta
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ConfigDict
from .auth import current_user
from .db import connection
from .content import personal_storage
from .devices import device_user, require

router = APIRouter()


class Reminder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300)
    due: datetime
    idempotency_key: UUID


def remind(body, user):
    authorize(user)
    if body.due.tzinfo is None or not datetime.now(timezone.utc) < body.due <= datetime.now(
        timezone.utc
    ) + timedelta(days=366):
        raise HTTPException(
            422, "Bitte einen zukünftigen Zeitpunkt mit Zeitzone innerhalb eines Jahres wählen."
        )
    with connection(user["id"]) as db:
        storage = personal_storage(user)
        existing = db.execute(
            "SELECT * FROM notifications WHERE user_id=%s AND reminder_key=%s",
            (user["id"], body.idempotency_key),
        ).fetchone()
        if existing:
            return {k: v for k, v in existing.items() if k != "workspace_id"}
        created = db.execute(
            """INSERT INTO notifications(user_id,workspace_id,title,snoozed_until,reminder_key)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(user_id,reminder_key) DO UPDATE SET reminder_key=EXCLUDED.reminder_key RETURNING *""",
            (user["id"], storage, body.title, body.due, body.idempotency_key),
        ).fetchone()
        return {k: v for k, v in created.items() if k != "workspace_id"}


@router.post("/api/notifications/reminders")
def web_remind(body: Reminder, user=Depends(current_user)):
    return remind(body, user)


@router.post("/bridge/notifications/reminders")
def device_remind(body: Reminder, user=Depends(device_user)):
    return remind(body, user)


def authorize(user):
    if "device_id" in user:
        require(user, "notifications")


def page(user, after, descending=False):
    authorize(user)
    if not 0 <= after <= 9223372036854775807:
        raise HTTPException(422, "Ungültiger Meldungscursor.")
    with connection(user["id"]) as db:
        # Pages are rescanned: future reminders cannot block ready higher IDs,
        # and read/archive changes below a device's delivery cursor are still seen.
        rows = db.execute(
            """SELECT id,task_id,left(title,300) AS title,
            left(body,2000) AS body,created,read,archived,snoozed_until,state_revision,attention
            FROM notifications WHERE user_id=%s AND id"""
            + ("<" if descending else ">")
            + """%s AND visible_after<=now()
            ORDER BY id """
            + ("DESC" if descending else "ASC")
            + " LIMIT 100",
            (user["id"], after or (9223372036854775807 if descending else 0)),
        ).fetchall()
        unread = db.execute(
            """SELECT count(*) AS n FROM notifications WHERE user_id=%s
            AND visible_after<=now() AND NOT read AND NOT archived
            AND (snoozed_until IS NULL OR snoozed_until<=now())""",
            (user["id"],),
        ).fetchone()["n"]
    return {"items": rows, "next": rows[-1]["id"] if len(rows) == 100 else None, "unread": unread}


@router.get("/api/notifications")
def web_page(after: int = Query(0, ge=0), user=Depends(current_user)):
    return page(user, after, descending=True)


@router.get("/bridge/notifications")
def device_page(after: int = Query(0, ge=0), user=Depends(device_user)):
    return page(user, after)


class State(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    read: bool | None = None
    archived: bool | None = None
    snoozed_until: datetime | None = None


def update(identity, body, user):
    authorize(user)
    if not 1 <= identity <= 9223372036854775807:
        raise HTTPException(422, "Ungültige Meldungskennung.")
    fields = body.model_dump(exclude_unset=True)
    fields.pop("revision")
    if not fields or any(fields.get(key) is None for key in ("read", "archived") if key in fields):
        raise HTTPException(422, "Bitte einen Meldungszustand wählen.")
    due = fields.get("snoozed_until")
    if due is not None and due.tzinfo is not None and due > datetime.now(timezone.utc):
        fields.setdefault("read", False)
    if due is not None and (due.tzinfo is None or due > datetime.now(timezone.utc) + timedelta(days=366)):
        raise HTTPException(422, "Bitte einen Zeitpunkt mit Zeitzone innerhalb eines Jahres wählen.")
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT * FROM notifications WHERE id=%s AND user_id=%s FOR UPDATE", (identity, user["id"])
        ).fetchone()
        if not row:
            raise HTTPException(404, "Meldung nicht gefunden.")
        if all(row[key] == value for key, value in fields.items()):
            return {k: v for k, v in row.items() if k != "workspace_id"}  # Retry after a lost response is harmless.
        if row["state_revision"] != body.revision:
            raise HTTPException(
                409, "Der Meldungszustand wurde auf einem anderen Gerät geändert. Bitte erneut wählen."
            )
        updated = db.execute(
            "UPDATE notifications SET "
            + ",".join(key + "=%s" for key in fields)
            + " WHERE id=%s RETURNING *",
            (*fields.values(), identity),
        ).fetchone()
        return {k: v for k, v in updated.items() if k != "workspace_id"}


@router.post("/api/notifications/{identity}")
def web_update(identity: int, body: State, user=Depends(current_user)):
    return update(identity, body, user)


@router.post("/bridge/notifications/{identity}")
def device_update(identity: int, body: State, user=Depends(device_user)):
    return update(identity, body, user)
