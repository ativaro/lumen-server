"""Private, understandable rules; activation starts after the current mailbox."""

from uuid import UUID
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import owned, read_mail, task_lock
from .inbox_organization import private_lock
from .mail_transport import folder_name

router = APIRouter(prefix="/api/inbox")


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(default=0, ge=0)
    name: str = Field(min_length=1, max_length=200)
    account_id: UUID
    source_id: UUID | None = None
    field: Literal["sender", "subject", "attachment"] = "sender"
    value: str = Field(min_length=1, max_length=300)
    action: Literal["move", "important", "snooze","label"] = "move"
    label: str | None = Field(default=None,max_length=100)
    destination: str | None = Field(default=None, max_length=1400)
    enabled: bool = True
    position: int = Field(default=0, ge=0, le=1000000)

    @model_validator(mode="after")
    def valid(self):
        self.name, self.value = self.name.strip(), self.value.strip()
        if not self.name or not self.value or "\0" in self.name + self.value:
            raise ValueError("Regelname und Suchtext erforderlich.")
        if self.action=='label':
            if not self.label or not self.label.strip() or any(ord(c)<32 for c in self.label):
                raise ValueError('Ein gültiges Label angeben.')
            self.label=self.label.strip()
        elif self.label is not None:
            raise ValueError('Label nur bei der Labelaktion angeben.')
        if self.action == "move":
            folder_name(self.destination)
        elif self.destination is not None:
            raise ValueError("Zielordner nur beim Verschieben angeben.")
        return self


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[UUID] = Field(min_length=1, max_length=1000)


def record(row):
    return dict(
        row["payload"],
        id=row["id"],
        account_id=row["account_id"],
        enabled=row["enabled"],
        position=row["position"],
        revision=row["revision"],
        last_error=row["last_error"],
        checked_at=row["checked_at"],
    )


def config(body):
    return body.model_dump(mode="json", exclude={"id", "revision", "account_id", "enabled", "position"})


def matches(rule, message):
    value = str(message.get("sender" if rule["field"] == "sender" else "subject", ""))
    if rule["field"] == "attachment":
        value = " ".join(str(a["name"]) for a in message.get("attachments", []))
    return rule["value"].casefold() in value.casefold()


@router.get("/rules")
def rules(user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        return [
            record(r)
            for r in db.execute(
                "SELECT r.* FROM inbox_rules r JOIN mail_accounts a ON a.id=r.account_id WHERE NOT a.revoked ORDER BY r.position,r.created,r.id"
            ).fetchall()
        ]


@router.post("/rules/preview")
def preview(body: Rule, user=Depends(current_user)):
    mailbox = read_mail(body.account_id, user)
    items = []
    for message in mailbox["messages"]:
        candidate = message
        if body.field == "attachment":
            candidate = read_mail(body.account_id, user, uid=message["uid"], validity=message["validity"])
        if matches(config(body), candidate):
            items.append({key: message.get(key) for key in ("reference_id", "subject", "sender")})
    return dict(items=items, inspected=len(mailbox["messages"]), has_more=mailbox["before"] is not None)


def save(body, user, update):
    baseline = read_mail(body.account_id, user) if body.enabled else None
    with connection(user["id"]) as db:
        private_lock(db, user)
        owned(db, body.account_id, user)
        if body.source_id:
            from .inbox_messages import reference
            source=reference(db,body.source_id,user,available=False)
            if source['account_id']!=body.account_id:
                raise HTTPException(422,'Die Originalmail gehört zu einem anderen Konto.')
        previous = db.execute("SELECT * FROM inbox_rules WHERE id=%s FOR UPDATE", (body.id,)).fetchone()
        if update and not previous:
            raise HTTPException(404, "Regel nicht gefunden.")
        if update and (body.revision < 1 or previous["revision"] != body.revision):
            raise HTTPException(409, "Regel inzwischen geändert. Bitte neu laden.")
        if previous and not update:
            if jsonable_encoder({k: v for k, v in record(previous).items() if k not in ("last_error", "checked_at")}) != jsonable_encoder({
                **body.model_dump(mode="python"),
                "revision": previous["revision"],
            }):
                raise HTTPException(409, "Diese Regelkennung wurde bereits verwendet.")
            return record(previous)
        validity = (
            int(baseline["validity"]) if baseline else previous["baseline_validity"] if previous else None
        )
        uid = (
            max((m["uid"] for m in baseline["messages"]), default=0)
            if baseline
            else previous["baseline_uid"]
            if previous
            else None
        )
        if update:
            if previous["account_id"] != body.account_id:
                raise HTTPException(400, "Für ein anderes Konto eine neue Regel anlegen.")
            row = db.execute(
                """UPDATE inbox_rules SET payload=%s,enabled=%s,position=%s,baseline_validity=%s,
                   baseline_uid=%s,last_error='',revision=revision+1,updated=now() WHERE id=%s RETURNING *""",
                (Jsonb(config(body)), body.enabled, body.position, validity, uid, body.id),
            ).fetchone()
        else:
            row = db.execute(
                """INSERT INTO inbox_rules(id,owner_id,account_id,payload,enabled,position,baseline_validity,baseline_uid)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                (
                    body.id,
                    user["id"],
                    body.account_id,
                    Jsonb(config(body)),
                    body.enabled,
                    body.position,
                    validity,
                    uid,
                ),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Diese Regelkennung wurde bereits verwendet.")
        return record(row)


@router.post("/rules")
def create(body: Rule, user=Depends(current_user)):
    return save(body, user, False)


@router.put("/rules/{identity}")
def edit(identity: UUID, body: Rule, user=Depends(current_user)):
    if identity != body.id:
        raise HTTPException(400, "Regelkennung stimmt nicht überein.")
    return save(body, user, True)


@router.post("/rules/order")
def reorder(body: Order, user=Depends(current_user)):
    if len(set(body.ids)) != len(body.ids):
        raise HTTPException(422, "Doppelte Regelkennung.")
    with connection(user["id"]) as db:
        private_lock(db, user)
        known = db.execute(
            "SELECT r.id FROM inbox_rules r JOIN mail_accounts a ON a.id=r.account_id WHERE NOT a.revoked ORDER BY r.position,r.id FOR UPDATE OF r"
        ).fetchall()
        if {r["id"] for r in known} != set(body.ids):
            raise HTTPException(409, "Regelliste inzwischen geändert. Bitte neu laden.")
        for position, identity in enumerate(body.ids):
            db.execute(
                "UPDATE inbox_rules SET position=%s,revision=revision+1,updated=now() WHERE id=%s",
                (position, identity),
            )


@router.delete("/rules/{identity}")
def remove(identity: UUID, revision: int, user=Depends(current_user)):
    with connection(user["id"]) as db:
        private_lock(db, user)
        if not db.execute(
            "DELETE FROM inbox_rules WHERE id=%s AND revision=%s RETURNING id", (identity, revision)
        ).fetchone():
            raise HTTPException(409, "Regel inzwischen geändert. Bitte neu laden.")
    return {"ok": True}
