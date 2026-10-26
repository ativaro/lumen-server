"""Editable private drafts; explicit approval always binds the displayed revision."""
from datetime import datetime, timezone
from email.utils import getaddresses
from typing import Literal
from uuid import UUID, uuid4
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import credentials, email_address, owned, target, task_lock
from .inbox_messages import reference
from . import mail_transport

router = APIRouter(prefix="/api/inbox")
DETAIL_FIELDS = ("cc", "bcc", "source_id", "in_reply_to", "references", "sender_name")
MESSAGE_ID = re.compile(r"<[^\s<>\x00-\x1f]{1,900}>")


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    account_id: UUID
    recipients: list[str] = Field(default_factory=list, max_length=100)
    cc: list[str] = Field(default_factory=list, max_length=100)
    bcc: list[str] = Field(default_factory=list, max_length=100)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=60000)
    source_id: UUID | None = None
    revision: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def valid(self):
        for value in self.recipients + self.cc + self.bcc:
            email_address(value)
        if len(self.recipients + self.cc + self.bcc) > 100:
            raise ValueError("Maximal 100 Empfänger pro Nachricht.")
        if any(c in self.subject for c in "\r\n\0") or "\0" in self.body:
            raise ValueError("Ungültiger Nachrichteninhalt.")
        return self


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    send_at: datetime | None = None

    @field_validator("send_at")
    @classmethod
    def aware(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("Zeitzone erforderlich.")
        return value


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


def public(row):
    return {k: row[k] for k in ("id", "account_id", "recipients", "subject", "body", "state",
                               "revision", "created", "expires", "scheduled_at", "detail")} | {
        "cc": row["details"].get("cc", []), "bcc": row["details"].get("bcc", []),
        "source_id": row["details"].get("source_id"), "sender_name": row["details"].get("sender_name", "")
    }


def record(db, identity):
    row = db.execute("SELECT * FROM mail_drafts WHERE id=%s FOR UPDATE", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Entwurf nicht gefunden.")
    return row


def source_headers(db, body, user):
    if body.source_id is None:
        return {}
    source = reference(db, body.source_id, user)
    headers = source["metadata"]
    msgid = str(headers.get("message_id", ""))
    if not MESSAGE_ID.fullmatch(msgid):
        return {"source_id": str(body.source_id)}
    refs = MESSAGE_ID.findall(str(headers.get("references", ""))) [-19:]
    return {"source_id": str(body.source_id), "in_reply_to": msgid,
            "references": " ".join(refs + [msgid])}


def save(body, user, update=False):
    with connection(user["id"]) as db:
        task_lock(db, user)
        account = owned(db, body.account_id, user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail:" + str(user["id"]),))
        old = db.execute("SELECT * FROM mail_drafts WHERE id=%s FOR UPDATE", (body.id,)).fetchone()
        submitted = {k: getattr(body, k) for k in ("account_id", "recipients", "subject", "body")}
        if old and not update:
            if any(old[k] != value for k, value in submitted.items()) or any(
                old["details"].get(k, [] if k in ("cc", "bcc") else None) != value
                for k, value in (("cc", body.cc), ("bcc", body.bcc),
                                 ("source_id", str(body.source_id) if body.source_id else None))
            ):
                raise HTTPException(409, "Diese Entwurfs-ID wurde bereits anders verwendet.")
            return public(old)
        if update:
            if not old:
                raise HTTPException(404, "Entwurf nicht gefunden.")
            if old["revision"] != body.revision or old["state"] != "pending":
                raise HTTPException(409, "Entwurf inzwischen geändert oder bereits freigegeben. Bitte neu laden.")
            if old["account_id"] != body.account_id:
                raise HTTPException(400, "Für einen anderen Absender einen neuen Entwurf anlegen.")
        details = dict(cc=body.cc, bcc=body.bcc, sender_name=account["preferences"].get("sender_name", ""),
                       **source_headers(db, body, user))
        if update:
            row = db.execute(
                """UPDATE mail_drafts SET recipients=%s,subject=%s,body=%s,details=%s,revision=revision+1,
                   approved_revision=NULL,detail='',expires=now()+interval '24 hours' WHERE id=%s RETURNING *""",
                (Jsonb(body.recipients), body.subject, body.body, Jsonb(details), body.id),
            ).fetchone()
        else:
            if db.execute("SELECT count(*) n FROM mail_drafts WHERE created>now()-interval '1 day'").fetchone()["n"] >= 100:
                raise HTTPException(429, "Maximal 100 Entwürfe pro Tag.")
            row = db.execute(
                """INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body,details)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                (body.id, user["id"], account["data_owner"], body.account_id, Jsonb(body.recipients),
                 body.subject, body.body, Jsonb(details)),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Diese Entwurfs-ID wurde bereits verwendet.")
        return public(row)


@router.post("/drafts")
def draft(body: Draft, user=Depends(current_user)):
    return save(body, user)


@router.put("/drafts/{identity}")
def edit(identity: UUID, body: Draft, user=Depends(current_user)):
    if identity != body.id:
        raise HTTPException(400, "Entwurfskennung stimmt nicht überein.")
    return save(body, user, True)


@router.get("/drafts")
def drafts(user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute("""UPDATE mail_drafts SET state='uncertain',detail='Versand unklar. Im Postfach prüfen.'
                      WHERE state='sending' AND started<now()-interval '2 minutes'""")
        return [public(r) for r in db.execute(
            "SELECT * FROM mail_drafts ORDER BY created DESC LIMIT 100"
        ).fetchall()]


@router.post("/drafts/{identity}/decline")
def decline(identity: UUID, body: Revision, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = record(db, identity)
        if row["revision"] != body.revision or row["state"] != "pending":
            raise HTTPException(409, "Dieser Entwurf ist nicht mehr offen. Bitte neu laden.")
        row = db.execute("""UPDATE mail_drafts SET state='declined',revision=revision+1,
                          approved_revision=NULL WHERE id=%s RETURNING *""", (identity,)).fetchone()
        return public(row)


@router.post("/drafts/{identity}/cancel")
def cancel(identity: UUID, body: Revision, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = record(db, identity)
        if row["revision"] != body.revision or row["state"] != "scheduled":
            raise HTTPException(409, "Dieser Versand wurde inzwischen geändert oder bereits begonnen.")
        row = db.execute("""UPDATE mail_drafts SET state='pending',scheduled_at=NULL,
                          approved_revision=NULL,revision=revision+1 WHERE id=%s RETURNING *""", (identity,)).fetchone()
        return public(row)


def dispatch(identity, user, expected, scheduled=False):
    with connection(user["id"]) as db:
        task_lock(db, user)
        item = record(db, identity)
        if item["revision"] != expected or item["state"] != ("scheduled" if scheduled else "pending"):
            raise HTTPException(409, "Dieser Entwurf wurde inzwischen geändert oder bereits freigegeben.")
        if scheduled and (item["approved_revision"] != expected or item["scheduled_at"] > datetime.now(timezone.utc)):
            raise HTTPException(409, "Der geplante Versand ist noch nicht fällig.")
        if not item["recipients"] or not item["subject"].strip() or not item["body"].strip():
            raise HTTPException(422, "Empfänger, Betreff und Nachricht vor dem Senden ergänzen.")
        if not scheduled and item["expires"] <= datetime.now(timezone.utc):
            raise HTTPException(409, "Entwurf abgelaufen. Zum erneuten Prüfen bearbeiten und speichern.")
        account = owned(db, item["account_id"], user)
        if scheduled and item["account_revision"] != account["revision"]:
            db.execute("""UPDATE mail_drafts SET state='pending',approved_revision=NULL,scheduled_at=NULL,
                          detail='Mailkonto geändert. Versand bitte erneut prüfen.',revision=revision+1 WHERE id=%s""", (identity,))
            return public(record(db, identity))
        cfg, destination = credentials(account), target(account["smtp_target"], "smtp")
        db.execute("UPDATE mail_drafts SET state='sending',started=now(),revision=revision+1 WHERE id=%s", (identity,))
    state, detail = "uncertain", "Versand unklar. Im Postfach prüfen; kein automatischer erneuter Versand."
    try:
        with connection(user["id"]) as db:
            task_lock(db, user)
            current = owned(db, item["account_id"], user)
            if current["revision"] != account["revision"]:
                raise ValueError("Account changed after confirmation")
            target(account["smtp_target"], "smtp")
            mail_transport.send(destination, cfg, {**item, **item["details"]}, account["address"])
        state, detail = "accepted", ""
    except Exception:
        pass  # SMTP may have accepted DATA before the connection failed; never replay.
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET state=%s,detail=%s WHERE id=%s", (state, detail, identity))
        return public(record(db, identity))


@router.post("/drafts/{identity}/approve")
def approve(identity: UUID, body: Approval, user=Depends(current_user)):
    if user.get("task_id"):
        raise HTTPException(403, "Den Versand selbst in Inbox bestätigen.")
    if body.send_at is None:
        return dispatch(identity, user, body.revision)
    seconds = (body.send_at - datetime.now(timezone.utc)).total_seconds()
    if not 5 <= seconds <= 366 * 86400:
        raise HTTPException(422, "Versandzeit muss in der Zukunft und innerhalb eines Jahres liegen.")
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = record(db, identity)
        account = owned(db, row["account_id"], user)
        if row["revision"] != body.revision or row["state"] != "pending":
            raise HTTPException(409, "Entwurf inzwischen geändert oder bereits freigegeben.")
        if not row["recipients"] or not row["subject"].strip() or not row["body"].strip():
            raise HTTPException(422, "Empfänger, Betreff und Nachricht vor dem Senden ergänzen.")
        row = db.execute(
            """UPDATE mail_drafts SET state='scheduled',scheduled_at=%s,revision=revision+1,
               approved_revision=revision+1,account_revision=%s WHERE id=%s RETURNING *""",
            (body.send_at, account["revision"], identity),
        ).fetchone()
        return public(row)


@router.get("/messages/{identity}/compose")
def compose(identity: UUID, mode: Literal["reply", "reply_all", "forward"], user=Depends(current_user)):
    from .inbox_messages import message
    source = message(identity, user)
    with connection(user["id"]) as db:
        account = owned(db, source["account_id"], user)
    def addresses(value):
        result = []
        for _, address in getaddresses([value]):
            try:
                email_address(address)
            except ValueError:
                continue
            if address.casefold() != account["address"].casefold() and address.casefold() not in {a.casefold() for a in result}:
                result.append(address)
        return result
    recipients = addresses(source.get("reply_to") or source.get("sender", "")) if mode != "forward" else []
    cc = addresses(source.get("to", "") + "," + source.get("cc", "")) if mode == "reply_all" else []
    cc = [address for address in cc if address.casefold() not in {a.casefold() for a in recipients}]
    signature = account["preferences"].get("signature", "")
    quote = "\n".join("> " + line for line in source.get("body", "").splitlines())
    return dict(id=str(uuid4()), revision=0, account_id=account["id"], recipients=recipients, cc=cc, bcc=[],
                source_id=str(identity), subject=("Fwd: " if mode == "forward" else "Re: ") + source["subject"],
                body=("\n\n" + signature if signature else "") + "\n\n" + source["sender"] + " · " + source.get("sent", "") + "\n" + quote)
