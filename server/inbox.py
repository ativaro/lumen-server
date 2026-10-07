"""Private mail accounts and immutable, browser-approved SMTP drafts."""

import json
import re
from email.utils import parseaddr
from typing import Literal
from uuid import UUID, uuid4
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from urllib.parse import quote
from pathlib import PurePosixPath
from pydantic import BaseModel, Field, SecretStr, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user, admin_user
from .content import access
from .db import connection
from .service_access import service_cipher, resolve
from . import mail_transport
from types import SimpleNamespace

router = APIRouter(prefix="/api/inbox")


class Target(BaseModel):
    host: str = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9.:-]+$")
    port: int = Field(ge=1, le=65535)
    protocol: Literal["imap", "smtp", "caldav"]
    tls: Literal["ssl", "starttls"] = "ssl"

    @model_validator(mode="after")
    def valid_tls(self):
        if self.protocol == "caldav" and self.tls != "ssl":
            raise ValueError("CalDAV requires HTTPS")
        return self


@router.get("/targets")
def targets(user=Depends(current_user)):
    with connection() as db:
        return db.execute(
            "SELECT * FROM mail_targets WHERE NOT revoked ORDER BY protocol,host,port"
        ).fetchall()


@router.post("/targets")
def allow_target(body: Target, user=Depends(admin_user)):
    host = body.host.lower().rstrip(".")
    try:
        resolve(SimpleNamespace(hostname=host, port=body.port))
    except (OSError, ValueError):
        raise HTTPException(400, "Dieses Mailziel ist nicht erreichbar oder nicht erlaubt.") from None
    with connection() as db:
        return db.execute(
            "INSERT INTO mail_targets(id,host,port,protocol,tls) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(host,port,protocol,tls) DO UPDATE SET revoked=false RETURNING *",
            (uuid4(), host, body.port, body.protocol, body.tls),
        ).fetchone()


@router.delete("/targets/{identity}")
def revoke_target(identity: UUID, user=Depends(admin_user)):
    with connection() as db:
        db.execute("UPDATE mail_targets SET revoked=true WHERE id=%s", (identity,))
    return {"ok": True}


def target(identity, protocol):
    with connection() as db:
        row = db.execute(
            "SELECT * FROM mail_targets WHERE id=%s AND protocol=%s AND NOT revoked", (identity, protocol)
        ).fetchone()
    if not row:
        raise HTTPException(403, "Dieses Mailziel ist nicht freigegeben.")
    return row


def email_address(value):
    if len(value) > 254 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError("Use an email address without display name")
    if parseaddr(value, strict=True)[1] != value or not re.fullmatch(
        r'[^<>@,;:"\\]+@[^<>@,;:"\\]+\.[^<>@,;:"\\]+', value
    ):
        raise ValueError("Invalid email address")
    return value


class Account(BaseModel):
    id: UUID
    workspace_id: UUID
    title: str = Field(min_length=1, max_length=100)
    address: str = Field(max_length=254)
    username: str = Field(min_length=1, max_length=300)
    password: SecretStr = Field(min_length=1, max_length=4000)
    imap_target: UUID
    smtp_target: UUID
    store_credentials: Literal[True]

    @model_validator(mode="after")
    def valid(self):
        email_address(self.address)
        if any(c in self.username + self.password.get_secret_value() for c in "\r\n\0"):
            raise ValueError("Invalid login")
        return self


def scoped(user, workspace=None):
    if "device_id" in user:
        from .devices import require

        require(user, "inbox")
        if workspace is not None and workspace != user["workspace_id"]:
            raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    with connection() as db:
        if not db.execute("SELECT 1 FROM users WHERE id=%s AND active", (user["id"],)).fetchone():
            raise HTTPException(403, "Dieses Konto ist nicht aktiv.")


def owned(db, identity, user):
    scoped(user)
    row = db.execute(
        "SELECT * FROM mail_accounts WHERE id=%s AND user_id=%s AND NOT revoked FOR SHARE",
        (identity, user["id"]),
    ).fetchone()
    if not row or ("device_id" in user and row["workspace_id"] != user["workspace_id"]):
        raise HTTPException(404, "Mailkonto nicht gefunden.")
    return row


def public(row):
    return {key: row[key] for key in ("id", "title", "address", "workspace_id", "imap_target", "smtp_target")}


def credentials(row):
    try:
        cfg = json.loads(service_cipher().decrypt(row["config_cipher"].encode()))
    except InvalidToken:
        raise HTTPException(
            423, "Der Dienstschlüssel fehlt. Bitte die vollständige Serversicherung wiederherstellen."
        ) from None
    if any(
        str(cfg[k]) != str(row[k])
        for k in ("id", "user_id", "workspace_id", "imap_target", "smtp_target", "address")
    ):
        raise HTTPException(409, "Die Zuordnung dieses Mailkontos ist ungültig.")
    return cfg


@router.post("/accounts")
def create(body: Account, user=Depends(current_user)):
    access(user, body.workspace_id, True)
    target(body.imap_target, "imap")
    target(body.smtp_target, "smtp")
    cfg = {
        **body.model_dump(mode="json", exclude={"password", "store_credentials"}),
        "user_id": str(user["id"]),
        "password": body.password.get_secret_value(),
    }
    encrypted = service_cipher().encrypt(json.dumps(cfg).encode()).decode()
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail:" + str(user["id"]),))
        if not db.execute(
            "SELECT 1 FROM workspaces WHERE id=%s AND owner_id=%s AND private",
            (body.workspace_id, user["id"]),
        ).fetchone():
            raise HTTPException(403, "Mailkonten gehören in deinen privaten Bereich.")
        existing = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (body.id,)).fetchone()
        if existing:
            if existing["revoked"] or credentials(existing) != cfg:
                raise HTTPException(409, "Diese Konto-ID wurde bereits anders verwendet.")
            return public(existing)
        if (
            db.execute(
                "SELECT count(*) AS n FROM mail_accounts WHERE user_id=%s AND NOT revoked", (user["id"],)
            ).fetchone()["n"]
            >= 10
        ):
            raise HTTPException(409, "Maximal zehn Mailkonten.")
        row = db.execute(
            "INSERT INTO mail_accounts(id,user_id,workspace_id,title,address,config_cipher,imap_target,smtp_target) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                body.id,
                user["id"],
                body.workspace_id,
                body.title,
                body.address,
                encrypted,
                body.imap_target,
                body.smtp_target,
            ),
        ).fetchone()
    return public(row)


@router.get("/accounts")
def accounts(workspace: UUID, user=Depends(current_user)):
    scoped(user, workspace)
    access(user, workspace)
    with connection(user["id"]) as db:
        return [
            public(row)
            for row in db.execute(
                "SELECT * FROM mail_accounts WHERE user_id=%s AND workspace_id=%s AND NOT revoked ORDER BY created",
                (user["id"], workspace),
            ).fetchall()
        ]


@router.delete("/accounts/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        owned(db, identity, user)
        db.execute("UPDATE mail_accounts SET revoked=true,config_cipher='' WHERE id=%s", (identity,))
        db.execute(
            "UPDATE mail_drafts SET state='declined' WHERE account_id=%s AND state='pending'", (identity,)
        )
    return {"ok": True}


def read_mail(
    identity, user, before=None, uid=None, validity=None, attachment=None, folder="INBOX", listing=False
):
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
        cfg = credentials(row)
    try:
        with connection() as limit:
            if not limit.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                ("mail-read:" + str(user["id"]),),
            ).fetchone()["ok"]:
                raise HTTPException(429, "Eine Postfachanfrage läuft bereits.")
            result = mail_transport.inbox(
                target(row["imap_target"], "imap"), cfg, before, uid, validity, attachment, folder, listing
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            502, "Das Postfach konnte nicht gelesen werden. Prüfe Anmeldedaten, TLS und Erreichbarkeit."
        ) from None
    with connection(user["id"]) as db:
        owned(db, identity, user)
        target(row["imap_target"], "imap")
    return result


@router.get("/accounts/{identity}/messages")
def messages(
    identity: UUID,
    before: int | None = Query(None, ge=2, le=4294967295),
    user=Depends(current_user),
    folder: str = Query("INBOX", max_length=1400),
):
    return read_mail(identity, user, before=before, folder=folder)


@router.get("/accounts/{identity}/folders")
def folders(identity: UUID, user=Depends(current_user)):
    return read_mail(identity, user, listing=True)


@router.get("/accounts/{identity}/messages/{uid}")
def message(
    identity: UUID,
    uid: int,
    validity: int = Query(ge=1, le=4294967295),
    user=Depends(current_user),
    folder: str = Query("INBOX", max_length=1400),
):
    if not 1 <= uid <= 4294967295:
        raise HTTPException(400, "Ungültige Nachrichtenkennung.")
    return read_mail(identity, user, uid=uid, validity=validity, folder=folder)


@router.get("/accounts/{identity}/messages/{uid}/attachments/{part}")
def attachment(
    identity: UUID,
    uid: int,
    part: int,
    validity: int = Query(ge=1, le=4294967295),
    user=Depends(current_user),
    folder: str = Query("INBOX", max_length=1400),
):
    if not 1 <= uid <= 4294967295 or not 0 <= part <= 1000:
        raise HTTPException(400, "Ungültige Anhangkennung.")
    value = read_mail(identity, user, uid=uid, validity=validity, attachment=part, folder=folder)
    name = PurePosixPath(value["name"].replace("\\", "/")).name or "attachment"
    return Response(
        value["data"],
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


class Draft(BaseModel):
    id: UUID
    account_id: UUID
    recipients: list[str] = Field(min_length=1, max_length=10)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=60000)

    @model_validator(mode="after")
    def valid(self):
        for value in self.recipients:
            email_address(value)
        if any(c in self.subject for c in "\r\n\0") or "\0" in self.body:
            raise ValueError("Invalid message")
        return self


@router.post("/drafts")
def draft(body: Draft, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = owned(db, body.account_id, user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail:" + str(user["id"]),))
        existing = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (body.id,)).fetchone()
        if existing:
            if any(existing[k] != getattr(body, k) for k in ("account_id", "recipients", "subject", "body")):
                raise HTTPException(409, "Diese Entwurfs-ID wurde bereits anders verwendet.")
            return existing
        if (
            db.execute(
                "SELECT count(*) AS n FROM mail_drafts WHERE user_id=%s AND created>now()-interval '1 day'",
                (user["id"],),
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Maximal 100 Entwürfe pro Tag.")
        return db.execute(
            "INSERT INTO mail_drafts(id,user_id,workspace_id,account_id,recipients,subject,body) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                body.id,
                user["id"],
                row["workspace_id"],
                body.account_id,
                Jsonb(body.recipients),
                body.subject,
                body.body,
            ),
        ).fetchone()


@router.get("/drafts")
def drafts(workspace: UUID, user=Depends(current_user)):
    scoped(user, workspace)
    access(user, workspace)
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET state='uncertain' WHERE user_id=%s AND state='sending' AND started<now()-interval '2 minutes'",
            (user["id"],),
        )
        return db.execute(
            "SELECT * FROM mail_drafts WHERE user_id=%s AND workspace_id=%s ORDER BY created DESC LIMIT 100",
            (user["id"], workspace),
        ).fetchall()


@router.post("/drafts/{identity}/decline")
def decline(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute(
            "UPDATE mail_drafts SET state='declined' WHERE id=%s AND user_id=%s AND state='pending' RETURNING id",
            (identity, user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(409, "Dieser Entwurf ist nicht mehr offen.")
    return {"ok": True}


@router.post("/drafts/{identity}/approve")
def approve(identity: UUID, user=Depends(current_user)):
    # No MCP approval route: only the authenticated browser may confirm this immutable message.
    with connection(user["id"]) as db:
        item = db.execute(
            "SELECT * FROM mail_drafts WHERE id=%s AND user_id=%s AND state='pending' AND expires>now() FOR UPDATE",
            (identity, user["id"]),
        ).fetchone()
        if not item:
            raise HTTPException(409, "Dieser Entwurf wurde bereits bestätigt, abgelehnt oder ist abgelaufen.")
        row = owned(db, item["account_id"], user)
        cfg = credentials(row)
        destination = target(row["smtp_target"], "smtp")
        db.execute("UPDATE mail_drafts SET state='sending',started=now() WHERE id=%s", (identity,))
    state = "uncertain"
    try:
        with connection(user["id"]) as db:
            owned(db, item["account_id"], user)
        target(row["smtp_target"], "smtp")
        mail_transport.send(destination, cfg, item, row["address"])
        state = "accepted"
    except Exception:
        pass  # Never echo server replies/credentials or automatically replay a possibly sent email.
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET state=%s WHERE id=%s", (state, identity))
    return {"id": identity, "state": state}
