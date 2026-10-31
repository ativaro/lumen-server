"""Editable private drafts; explicit approval always binds the displayed revision."""

from datetime import datetime, timedelta, timezone
from contextlib import nullcontext
import time
from psycopg.errors import InsufficientPrivilege
from email.utils import getaddresses
from typing import Literal
from uuid import UUID, uuid4
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import credentials, email_address, owned, target, task_lock
from .inbox_messages import reference
from . import mail_transport

router = APIRouter(prefix="/api/inbox")
DETAIL_FIELDS = ("cc", "bcc", "source_id", "in_reply_to", "references", "sender_name")
MESSAGE_ID = re.compile(r"<[^\s<>\x00-\x1f]{1,900}>")


class RecipientText(BaseModel):
    model_config = ConfigDict(extra='forbid')
    to: str = Field(default='', max_length=25500)
    cc: str = Field(default='', max_length=25500)
    bcc: str = Field(default='', max_length=25500)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    account_id: UUID
    recipients: list[str] = Field(default_factory=list, max_length=100)
    cc: list[str] = Field(default_factory=list, max_length=100)
    bcc: list[str] = Field(default_factory=list, max_length=100)
    subject: str = Field(default="", max_length=200)
    body: str = Field(default="", max_length=60000)
    body_html: str | None = Field(default=None, max_length=180000)
    recipient_text: RecipientText | None = None
    _recipients_valid: bool = PrivateAttr(default=True)
    source_id: UUID | None = None
    forward: bool = False
    revision: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def valid(self):
        if self.forward and not self.source_id:
            raise ValueError("Zum Weiterleiten fehlt die Originalnachricht.")
        if self.recipient_text is not None:
            for key, name in (('to', 'recipients'), ('cc', 'cc'), ('bcc', 'bcc')):
                raw = getattr(self.recipient_text, key).strip(' ,;\t\r\n')
                addresses = []
                for _, address in (getaddresses([raw.replace(';', ',').replace('\n', ',')]) if raw.strip() else []):
                    try:
                        email_address(address)
                    except ValueError:
                        self._recipients_valid = False
                    else:
                        addresses.append(address)
                if raw.strip() and not addresses:
                    self._recipients_valid = False
                setattr(self, name, addresses)
        if self.body_html is not None:
            from .mail_document import document
            self.body_html, self.body = document(self.body_html)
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


def public(row, include_body=True):
    return {
        k: row[k]
        for k in (
            "id",
            "account_id",
            "recipients",
            "subject",
            "body",
            "state",
            "revision",
            "created",
            "expires",
            "scheduled_at",
            "detail",
        )
        if include_body or k != "body"
    } | {
        "cc": row["details"].get("cc", []),
        "bcc": row["details"].get("bcc", []),
        "source_id": row["details"].get("source_id"),
        "attachments": [dict(item, content_type=row["details"].get("image_types",{}).get(item["id"]), inline=bool(row["details"].get("inline_images",{}).get(item["id"])), **({"source": row["details"]["attachment_sources"][item["id"]]}
                         if item["id"] in row["details"].get("attachment_sources", {}) else {}))
                        for item in row["details"].get("attachments", [])],
        "sender_name": row["details"].get("sender_name", ""),
    } | ({"body_html": row["details"].get("body_html"),
          "forward": bool(row["details"].get("forwarded")), "forwarded": row["details"].get("forwarded"),
          "recipient_text": row['details'].get('recipient_text')} if include_body else {})


def record(db, identity):
    row = db.execute("SELECT * FROM mail_drafts WHERE id=%s FOR UPDATE", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Entwurf nicht gefunden.")
    return row


def source_headers(db, body, user):
    if body.source_id is None:
        return {}
    # Reply headers are retained private metadata, independent of provider UID availability.
    source = reference(db, body.source_id, user,available=False)
    headers = source["metadata"]
    msgid = str(headers.get("message_id", ""))
    if not MESSAGE_ID.fullmatch(msgid):
        return {"source_id": str(body.source_id)}
    refs = MESSAGE_ID.findall(str(headers.get("references", "")))[-19:]
    return {"source_id": str(body.source_id), "in_reply_to": msgid, "references": " ".join(refs + [msgid])}


def save(body, user, update=False, *, calendar=None, transaction=None):
    with (nullcontext(transaction) if transaction is not None else connection(user["id"])) as db:
        task_lock(db, user)
        account = owned(db, body.account_id, user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail:" + str(user["id"]),))
        old = db.execute("SELECT * FROM mail_drafts WHERE id=%s FOR UPDATE", (body.id,)).fetchone()
        submitted = {k: getattr(body, k) for k in ("account_id", "recipients", "subject", "body")}
        if old and (not update or (old["state"] == "pending" and old["revision"] == body.revision + 1)):
            if any(old[k] != value for k, value in submitted.items()) or any(
                (bool(old["details"].get("forwarded")) if k=="forward" else old["details"].get(k, [] if k in ("cc", "bcc") else None)) != value
                for k, value in (
                    ("cc", body.cc),
                    ("bcc", body.bcc),
                    ("source_id", str(body.source_id) if body.source_id else None),
                    ("body_html", body.body_html),
                    ("forward", body.forward),
                    ("recipient_text", body.recipient_text.model_dump() if body.recipient_text else None),
                )
            ):
                raise HTTPException(409, "Diese Entwurfs-ID wurde bereits anders verwendet.")
            return public(old)
        if update:
            if not old:
                raise HTTPException(404, "Entwurf nicht gefunden.")
            if old["revision"] != body.revision or old["state"] != "pending":
                raise HTTPException(
                    409, "Entwurf inzwischen geändert oder bereits freigegeben. Bitte neu laden."
                )
            if old['data_owner'] != account['data_owner']:
                raise HTTPException(403, "Dieser Absender gehört nicht zu diesem Entwurf.")
        headers = ({key: old['details'][key] for key in ('source_id', 'in_reply_to', 'references')
                    if key in old['details']} if old and body.source_id and
                   str(body.source_id) == old['details'].get('source_id') else source_headers(db, body, user))
        from .mail_document import image_ids
        referenced=image_ids(body.body_html)
        allowed=(old['details'].get('image_types',{}) if old else {})
        attached={item['id'] for item in old['details'].get('attachments',[])} if old else set()
        if referenced-(set(allowed)&attached):
            raise HTTPException(422,"Bilder im Text müssen zuerst in diesen Entwurf hochgeladen werden.")
        forwarded=None
        if body.forward:
            if old and old['details'].get('source_id')==str(body.source_id) and old['details'].get('forwarded'):
                forwarded=old['details']['forwarded']
            else:
                from .inbox_messages import message
                from .mail_forward import snapshot
                forwarded=snapshot(message(body.source_id,user))
        details = dict(
            forwarded=forwarded,
            attachments=old["details"].get("attachments", []) if old else [],
            attachment_sources=old["details"].get("attachment_sources", {}) if old else {},
            image_types=old["details"].get("image_types",{}) if old else {},
            inline_images=old["details"].get("inline_images",{}) if old else {},
            cc=body.cc,
            bcc=body.bcc,
            body_html=body.body_html,
            recipient_text=body.recipient_text.model_dump() if body.recipient_text else None,
            recipients_valid=body._recipients_valid,
            sender_name=account["preferences"].get("sender_name", ""),
            **headers,
        )
        if old and old['details'].get('calendar'):
            if old['account_id']!=body.account_id:
                raise HTTPException(409,'Den Einladungsabsender im Kalender neu wählen.')
            details['calendar']=old['details']['calendar']
        elif calendar is not None:
            details['calendar']=calendar
        if update:
            row = db.execute(
                """UPDATE mail_drafts SET account_id=%s,recipients=%s,subject=%s,body=%s,details=%s,revision=revision+1,
                   approved_revision=NULL,detail='',expires=now()+interval '24 hours' WHERE id=%s RETURNING *""",
                (body.account_id, Jsonb(body.recipients), body.subject, body.body, Jsonb(details), body.id),
            ).fetchone()
        else:
            if (
                db.execute(
                    "SELECT count(*) n FROM mail_drafts WHERE created>now()-interval '1 day'"
                ).fetchone()["n"]
                >= 100
            ):
                raise HTTPException(429, "Maximal 100 Entwürfe pro Tag.")
            row = db.execute(
                """INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body,details)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                (
                    body.id,
                    user["id"],
                    account["data_owner"],
                    body.account_id,
                    Jsonb(body.recipients),
                    body.subject,
                    body.body,
                    Jsonb(details),
                ),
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
def drafts(before: UUID | None = None, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute("""UPDATE mail_drafts SET state='uncertain',detail='Versand unklar. Im Postfach prüfen.'
                      WHERE state='sending' AND started<now()-interval '2 minutes'""")
        cursor = None
        if before:
            cursor = db.execute("SELECT created,id FROM mail_drafts WHERE id=%s", (before,)).fetchone()
            if not cursor:
                raise HTTPException(404, "Entwurfsseite nicht gefunden.")
        rows = db.execute(
            """SELECT * FROM mail_drafts WHERE (%s::uuid IS NULL OR (created,id)<(%s,%s))
                         ORDER BY created DESC,id DESC LIMIT 100""",
            (before, cursor["created"] if cursor else None, before),
        ).fetchall()
        return [public(r, include_body=False) for r in rows]


@router.get("/drafts/{identity}")
def draft_details(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Entwurf nicht gefunden.")
        return public(row)


@router.post("/drafts/{identity}/decline")
def decline(identity: UUID, body: Revision, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = record(db, identity)
        if row["revision"] != body.revision or row["state"] != "pending":
            raise HTTPException(409, "Dieser Entwurf ist nicht mehr offen. Bitte neu laden.")
        row = db.execute(
            """UPDATE mail_drafts SET state='declined',revision=revision+1,
                          approved_revision=NULL WHERE id=%s RETURNING *""",
            (identity,),
        ).fetchone()
        return public(row)


@router.post("/drafts/{identity}/restore")
def restore(identity: UUID, body: Revision, user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db, user)
        row = record(db, identity)
        owned(db, row['account_id'], user)
        if row['revision'] != body.revision or row['state'] != 'declined':
            raise HTTPException(409, 'Dieser Entwurf ist nicht im Papierkorb oder wurde geändert.')
        row = db.execute("""UPDATE mail_drafts SET state='pending',revision=revision+1,
                            approved_revision=NULL,expires=now()+interval '24 hours'
                            WHERE id=%s RETURNING *""", (identity,)).fetchone()
        return public(row)


@router.post("/drafts/{identity}/cancel")
def cancel(identity: UUID, body: Revision, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = record(db, identity)
        if row["revision"] != body.revision or row["state"] not in ("scheduled", "queued"):
            raise HTTPException(409, "Dieser Versand wurde inzwischen geändert oder bereits begonnen.")
        row = db.execute(
            """UPDATE mail_drafts SET state='pending',scheduled_at=NULL,
                          approved_revision=NULL,revision=revision+1 WHERE id=%s RETURNING *""",
            (identity,),
        ).fetchone()
        return public(row)


def dispatch(identity, user, expected):
    with connection(user["id"]) as db:
        task_lock(db, user)
        item = record(db, identity)
        if item["revision"] != expected or item["state"] not in ("queued", "scheduled"):
            raise HTTPException(409, "Dieser Entwurf wurde inzwischen geändert oder bereits freigegeben.")
        if item["approved_revision"] != expected or item["scheduled_at"] > datetime.now(timezone.utc):
            raise HTTPException(409, "Der geplante Versand ist noch nicht fällig.")
        if not item['details'].get('recipients_valid', True) or not item["recipients"] or not item["subject"].strip() or not (item["body"].strip() or item["details"].get("forwarded")):
            raise HTTPException(422, "Empfänger, Betreff und Nachricht vor dem Senden ergänzen.")
        account = owned(db, item["account_id"], user)
        from .calendar_invitations import check_draft
        try:
            check_draft(db,item,user)
        except HTTPException as error:
            if error.status_code not in (403,404,409):
                raise
            db.execute("UPDATE mail_drafts SET state='pending',approved_revision=NULL,scheduled_at=NULL,detail='Termin oder Freigabe geändert. Einladung im Kalender neu vorbereiten.',revision=revision+1 WHERE id=%s",(identity,))
            return public(record(db,identity))
        if item["account_revision"] != account["revision"] or not device_valid(db, item):
            db.execute(
                """UPDATE mail_drafts SET state='pending',approved_revision=NULL,scheduled_at=NULL,
                          detail='Mailkonto oder Gerätefreigabe geändert. Versand bitte erneut prüfen.',revision=revision+1 WHERE id=%s""",
                (identity,),
            )
            return public(record(db, identity))
        from .inbox_attachments import selected

        item["_attachments"] = selected(db, item)
        cfg, destination = credentials(account), target(account["smtp_target"], "smtp")
        db.execute(
            "UPDATE mail_drafts SET state='sending',started=now(),revision=revision+1 WHERE id=%s",
            (identity,),
        )
    state, detail = "uncertain", "Versand unklar. Im Postfach prüfen; kein automatischer erneuter Versand."
    try:
        with connection(user["id"]) as db:
            task_lock(db, user)
            current = owned(db, item["account_id"], user)
            try:
                check_draft(db,item,user)
            except HTTPException:
                raise mail_transport.DeliveryRefused('Termin oder Freigabe geändert. Einladung im Kalender neu vorbereiten.') from None
            if current["revision"] != account["revision"]:
                raise ValueError("Account changed after confirmation")
            target(account["smtp_target"], "smtp")
            heartbeat = [0.0]

            def progress():
                if time.monotonic() - heartbeat[0] < 15:
                    return
                heartbeat[0] = time.monotonic()
                with connection(user["id"]) as beat:
                    beat.execute(
                        "UPDATE mail_drafts SET started=now() WHERE id=%s AND state='sending'", (identity,)
                    )

            mail_transport.send(
                destination, cfg, {**item, **item["details"], "_progress": progress}, account["address"]
            )
        state, detail = "accepted", ""
    except mail_transport.DeliveryRefused as failure:
        state, detail = "pending", str(failure)
    except Exception:
        pass  # SMTP may have accepted DATA before the connection failed; never replay.
    with connection(user["id"]) as db:
        db.execute(
            """UPDATE mail_drafts SET state=%s,detail=%s,
                    approved_revision=CASE WHEN %s='pending' THEN NULL ELSE approved_revision END,
                    scheduled_at=CASE WHEN %s='pending' THEN NULL ELSE scheduled_at END WHERE id=%s""",
            (state, detail, state, state, identity),
        )
        return public(record(db, identity))


def device_valid(db, item):
    if not item["approved_device"]:
        return True
    try:
        with db.transaction():
            db.execute(
                "SELECT lumen_inbox_analysis_device(%s,%s)",
                (item["approved_device"], item["approved_device_revision"]),
            )
        return True
    except InsufficientPrivilege:
        return False


@router.post("/drafts/{identity}/approve")
def approve(identity: UUID, body: Approval, user=Depends(current_user)):
    if user.get("task_id"):
        raise HTTPException(403, "Den Versand selbst in Inbox bestätigen.")
    now = datetime.now(timezone.utc)
    when = body.send_at or now + timedelta(seconds=8)
    if body.send_at and not 5 <= (when - now).total_seconds() <= 366 * 86400:
        raise HTTPException(422, "Versandzeit muss in der Zukunft und innerhalb eines Jahres liegen.")
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = record(db, identity)
        account = owned(db, row["account_id"], user)
        if row["revision"] != body.revision or row["state"] != "pending":
            raise HTTPException(409, "Entwurf inzwischen geändert oder bereits freigegeben.")
        if row["expires"] <= now:
            raise HTTPException(409, "Entwurf abgelaufen. Zum erneuten Prüfen bearbeiten und speichern.")
        if not row['details'].get('recipients_valid', True) or not row["recipients"] or not row["subject"].strip() or not (row["body"].strip() or row["details"].get("forwarded")):
            raise HTTPException(422, "Empfänger, Betreff und Nachricht vor dem Senden ergänzen.")
        from .inbox_attachments import selected

        selected(db, row)
        from .calendar_invitations import check_draft
        check_draft(db,row,user)
        device_revision = None
        if user.get("device_id"):
            device_revision = db.execute(
                "SELECT lumen_inbox_analysis_device(%s,NULL) AS revision", (user["device_id"],)
            ).fetchone()["revision"]
        row = db.execute(
            """UPDATE mail_drafts SET state=%s,scheduled_at=%s,revision=revision+1,
             approved_revision=revision+1,account_revision=%s,approved_device=%s,approved_device_revision=%s
             WHERE id=%s RETURNING *""",
            (
                "scheduled" if body.send_at else "queued",
                when,
                account["revision"],
                user.get("device_id"),
                device_revision,
                identity,
            ),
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
            if address.casefold() != account["address"].casefold() and address.casefold() not in {
                a.casefold() for a in result
            }:
                result.append(address)
        return result

    recipients = addresses(source.get("reply_to") or source.get("sender", "")) if mode != "forward" else []
    cc = addresses(source.get("to", "") + "," + source.get("cc", "")) if mode == "reply_all" else []
    cc = [address for address in cc if address.casefold() not in {a.casefold() for a in recipients}]
    signature = account["preferences"].get("signature", "")
    from .mail_forward import snapshot
    forwarded=snapshot(source) if mode=="forward" else None
    return dict(
        id=str(uuid4()),
        revision=0,
        account_id=account["id"],
        recipients=recipients,
        cc=cc,
        bcc=[],
        source_id=str(identity),
        source_attachments=source.get("attachments", []) if mode == "forward" else [],
        subject=("Fwd: " if mode == "forward" else "Re: ") + source["subject"],
        body=("\n\n" + signature if signature else ""),
        forward=mode=="forward",**({"forwarded":forwarded} if forwarded else {}),
    )
