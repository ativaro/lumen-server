"""Stable, private mail references; message bodies remain at the mail provider."""
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import owned, read_mail, task_lock

router = APIRouter(prefix="/api/inbox")


def metadata(row):
    return dict(row["metadata"], reference_id=row["id"], account_id=row["account_id"],
                folder=row["folder"], uid=row["uid"], validity=str(row["validity"]),
                favorite=row["favorite"], snoozed_until=row["snoozed_until"], followup_at=row["followup_at"],
                wait_for_reply=row["wait_for_reply"], reference_revision=row["revision"])


def remember_result(db, account, user, result):
    candidates = result.get("messages", []) if "messages" in result else [result] if "uid" in result else []
    for item in candidates:
        identity = uuid5(account["id"], item.get("folder", "INBOX") + ":" + str(item["validity"]) + ":" + str(item["uid"]))
        headers = {key: item[key] for key in ("subject", "sender", "sent", "to", "cc", "reply_to", "message_id", "in_reply_to", "references", "unread") if key in item}
        row = db.execute(
            """INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(account_id,folder,validity,uid) DO UPDATE
               SET metadata=excluded.metadata,favorite=CASE WHEN %s THEN excluded.favorite ELSE inbox_message_states.favorite END,updated=now(),
                   revision=inbox_message_states.revision+CASE WHEN (inbox_message_states.metadata<>excluded.metadata OR (%s AND inbox_message_states.favorite<>excluded.favorite)) THEN 1 ELSE 0 END
               RETURNING *""",
            (identity, user["id"], account["id"], item.get("folder", "INBOX"), int(item["validity"]), item["uid"], Jsonb(headers), item.get("favorite", False), "favorite" in item, "favorite" in item),
        ).fetchone()
        item.update({k: v for k, v in metadata(row).items() if k not in ("subject", "sender", "sent", "to", "cc", "reply_to", "message_id", "in_reply_to", "references", "unread")})
    return result


def reference(db, identity, user):
    task_lock(db, user)
    row = db.execute("SELECT * FROM inbox_message_states WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Originalnachricht nicht gefunden.")
    owned(db, row["account_id"], user)
    return row


class OrganizationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    favorite: bool | None = None
    snoozed_until: datetime | None = None
    followup_at: datetime | None = None
    wait_for_reply: bool | None = None

    @field_validator("snoozed_until", "followup_at")
    @classmethod
    def aware(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("Zeitzone erforderlich.")
        return value


@router.get("/messages/{identity}")
def message(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = reference(db, identity, user)
    return read_mail(row["account_id"], user, uid=row["uid"], validity=row["validity"], folder=row["folder"])


@router.patch("/messages/{identity}")
def organize(identity: UUID, body: OrganizationEdit, user=Depends(current_user)):
    fields = body.model_fields_set - {"revision"}
    if not fields or any(getattr(body, key) is None for key in fields & {"favorite", "wait_for_reply"}):
        raise HTTPException(422, "Wähle eine gültige Nachrichtenaktion.")
    with connection(user["id"]) as db:
        row = reference(db, identity, user)
        values = {key: getattr(body, key) if key in fields else row[key]
                  for key in ("favorite", "snoozed_until", "followup_at", "wait_for_reply")}
        changed = db.execute(
            """UPDATE inbox_message_states SET favorite=%s,snoozed_until=%s,followup_at=%s,wait_for_reply=%s,
               revision=revision+1,updated=now() WHERE id=%s AND revision=%s RETURNING *""",
            (*values.values(), identity, body.revision),
        ).fetchone()
        if not changed:
            raise HTTPException(409, "Nachricht inzwischen geändert. Bitte neu laden.")
        return metadata(changed)


@router.get("/organized")
def organized(view: Literal["favorites", "later", "waiting"], after: UUID | None = None, user=Depends(current_user)):
    predicate = {"favorites": "m.favorite", "later": "m.snoozed_until IS NOT NULL", "waiting": "m.wait_for_reply"}[view]
    with connection(user["id"]) as db:
        task_lock(db, user)
        rows = db.execute(
            """SELECT m.* FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id
               WHERE NOT a.revoked AND """ + predicate + """
               AND (%s::uuid IS NULL OR m.id>%s) ORDER BY m.id LIMIT 201""", (after, after),
        ).fetchall()
        return dict(items=[metadata(r) for r in rows[:200]], next=rows[199]["id"] if len(rows) > 200 else None)
