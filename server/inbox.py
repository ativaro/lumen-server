"""Private mail accounts and immutable, browser-approved SMTP drafts."""

import json
import re
import hashlib
import io
from datetime import date
from email.utils import parseaddr
from typing import Literal
from uuid import UUID, uuid4, uuid5
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from urllib.parse import quote
from pathlib import PurePosixPath
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb
from .auth import current_user, admin_user
from .content import access, personal_owner
from .db import connection
from .data_ownership import DataOwner
from .service_access import service_cipher, resolve
from . import mail_transport
from types import SimpleNamespace

router = APIRouter(prefix="/api/inbox")


class InboxTaskCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation_id: UUID
    title: str = Field(min_length=1,max_length=300)
    body: str = Field(default='',max_length=12000)
    due: date | None = None

    @model_validator(mode='after')
    def valid(self):
        self.title=self.title.strip()
        if not self.title or '\0' in self.title+self.body or len(self.body.encode())>48000:
            raise ValueError('Ungültiger Aufgabeninhalt.')
        return self


class InboxTaskEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    done: bool
    trashed: bool


def task_lock(db,user):
    scoped(user,db)
    try:db.execute('SELECT lumen_lock_inbox_task(%s)',(user.get('device_id'),))
    except InsufficientPrivilege:
        raise HTTPException(403,'Die Inbox-Freigabe wurde entzogen.') from None


def task_metadata(row):
    return {k:row[k] for k in ('id','operation_id','title','due','done','trashed','state','revision','created','updated')}


def task_record(db,identity):
    row=db.execute('SELECT * FROM inbox_tasks WHERE id=%s FOR UPDATE',(identity,)).fetchone()
    if not row:raise HTTPException(404,'Inbox-Aufgabe nicht gefunden.')
    return row


@router.post('/tasks')
def create_inbox_task(body:InboxTaskCreate,user=Depends(current_user)):
    from . import storage
    content=body.body.encode()
    signature=hashlib.sha256(json.dumps(body.model_dump(mode='json',exclude={'operation_id'}),sort_keys=True).encode()).hexdigest()
    identity=uuid5(user['id'],'inbox-task:'+str(body.operation_id))
    with connection(user['id']) as db:
        task_lock(db,user)
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('inbox-tasks:'+str(user['id']),))
        row=db.execute('SELECT * FROM inbox_tasks WHERE id=%s FOR UPDATE',(identity,)).fetchone()
        if row:
            if row['fingerprint']!=signature:raise HTTPException(409,'Diese Aufgabenkennung wurde bereits anders verwendet.')
            if row['state']=='ready':return task_metadata(row)
        else:
            if db.execute('SELECT count(*) n FROM inbox_tasks').fetchone()['n']>=500:
                raise HTTPException(507,'Maximal 500 Inbox-Aufgaben einschließlich Papierkorb und begonnener Anlagen.')
            with storage.storage_errors():destination=storage.dedicated(storage.target(category='app_data'))
            row=db.execute('''INSERT INTO inbox_tasks(id,owner_id,operation_id,fingerprint,title,due,body_target,body_key,body_size,body_sha256)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *''',
                (identity,user['id'],body.operation_id,signature,body.title,body.due,destination['id'],'inbox-'+identity.hex,len(content),hashlib.sha256(content).hexdigest())).fetchone()
    # Commit the original target/hash before object I/O, as with existing object reservations.
    with storage.storage_errors():
        destination=storage.dedicated(storage.target(row['body_target']))
        storage.Objects(destination).put(row['body_key'],io.BytesIO(content))
    with connection(user['id']) as db:
        task_lock(db,user)
        current=task_record(db,identity)
        if current['state']=='pending':
            current=db.execute("UPDATE inbox_tasks SET state='ready',updated=now() WHERE id=%s RETURNING *",(identity,)).fetchone()
        return task_metadata(current)


@router.get('/tasks')
def inbox_tasks(trash:bool=False,offset:int=Query(0,ge=0,le=500),user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db,user)
        rows=db.execute('SELECT * FROM inbox_tasks WHERE trashed=%s ORDER BY created DESC,id LIMIT 101 OFFSET %s',(trash,offset)).fetchall()
        return dict(items=[task_metadata(r) for r in rows[:100]],next=offset+100 if len(rows)>100 else None)


@router.get('/tasks/{identity}')
def inbox_task(identity:UUID,user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db,user)
        return task_metadata(task_record(db,identity))


@router.get('/tasks/{identity}/content')
def inbox_task_content(identity:UUID,user=Depends(current_user)):
    from . import storage
    with connection(user['id']) as db:
        task_lock(db,user)
        row=task_record(db,identity)
        if row['state']!='ready':raise HTTPException(409,'Die Anlage ist unvollständig. Mit dem ursprünglichen Inhalt erneut versuchen.')
    with storage.storage_errors(),storage.Objects(storage.target(row['body_target'])).open(row['body_key']) as stream:
        raw=stream.read(row['body_size']+1)
        if len(raw)!=row['body_size'] or hashlib.sha256(raw).hexdigest()!=row['body_sha256']:
            raise HTTPException(503,'Der Aufgabeninhalt konnte nicht geprüft werden.')
        body=raw.decode()
    with connection(user['id']) as db:task_lock(db,user)
    return {'body':body}


@router.patch('/tasks/{identity}')
def edit_inbox_task(identity:UUID,body:InboxTaskEdit,user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db,user)
        row=task_record(db,identity)
        if row['revision']!=body.revision:raise HTTPException(409,'Die Aufgabe wurde inzwischen geändert. Bitte neu laden.')
        if row['state']!='ready' and body.done:raise HTTPException(409,'Die Anlage ist noch nicht abgeschlossen.')
        row=db.execute('UPDATE inbox_tasks SET done=%s,trashed=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *',(body.done,body.trashed,identity)).fetchone()
        return task_metadata(row)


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
    scoped(user)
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


class AccountOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_name: str = Field(default="", max_length=200)
    signature: str = Field(default="", max_length=10000)
    archive_folder: str | None = Field(default=None, max_length=1400)
    trash_folder: str | None = Field(default=None, max_length=1400)
    sent_folder: str | None = Field(default=None, max_length=1400)
    drafts_folder: str | None = Field(default=None, max_length=1400)
    spam_folder: str | None = Field(default=None, max_length=1400)

    @model_validator(mode="after")
    def valid(self):
        if any(c in self.sender_name for c in "\r\n\0") or "\0" in self.signature:
            raise ValueError("Ungültige Absenderangaben.")
        for key in ("archive_folder", "trash_folder", "sent_folder", "drafts_folder", "spam_folder"):
            value = getattr(self, key)
            if value is not None:
                mail_transport.folder_name(value)
        return self


class Account(BaseModel):
    id: UUID
    title: str = Field(min_length=1, max_length=100)
    address: str = Field(max_length=254)
    username: str = Field(min_length=1, max_length=300)
    password: SecretStr = Field(min_length=1, max_length=4000)
    imap_target: UUID
    smtp_target: UUID
    store_credentials: Literal[True]
    preferences: AccountOptions = Field(default_factory=AccountOptions)

    @model_validator(mode="after")
    def valid(self):
        email_address(self.address)
        if any(c in self.username + self.password.get_secret_value() for c in "\r\n\0"):
            raise ValueError("Invalid login")
        return self


def scoped(user, db=None):
    if "device_id" in user:
        from .devices import require

        require(user, "inbox")
        if user.get('device_kind') == 'desktop' or 'desktop_app' in user:
            from .desktop_app_session import lock
            if db is None:
                with connection(user['id']) as guard:
                    lock(guard, user, 'inbox')
            else:
                lock(db, user, 'inbox')
    with connection() as db:
        if not db.execute("SELECT 1 FROM users WHERE id=%s AND active", (user["id"],)).fetchone():
            raise HTTPException(403, "Dieses Konto ist nicht aktiv.")


def owned(db, identity, user):
    scoped(user, db)
    row = db.execute(
        "SELECT * FROM mail_accounts WHERE id=%s AND user_id=%s AND NOT revoked FOR SHARE",
        (identity, user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Mailkonto nicht gefunden.")
    return row


def public(row):
    return {key: row[key] for key in ("id", "title", "address", "imap_target", "smtp_target", "preferences", "revision", "checked_at", "connection_error")}


def credentials(row):
    try:
        cfg = json.loads(service_cipher().decrypt(row["config_cipher"].encode()))
    except InvalidToken:
        raise HTTPException(
            423, "Der Dienstschlüssel fehlt. Bitte die vollständige Serversicherung wiederherstellen."
        ) from None
    if any(
        str(cfg[k]) != str(row[k])
        for k in ("id", "user_id", "data_owner", "imap_target", "smtp_target", "address")
    ):
        raise HTTPException(409, "Die Zuordnung dieses Mailkontos ist ungültig.")
    return cfg


@router.post("/accounts")
def create(body: Account, user=Depends(current_user)):
    scoped(user)
    owner = personal_owner(user)
    target(body.imap_target, "imap")
    target(body.smtp_target, "smtp")
    cfg = {
        **body.model_dump(mode="json", exclude={"password", "store_credentials", "preferences"}),
        "user_id": str(user["id"]),
        "data_owner": str(owner),
        "password": body.password.get_secret_value(),
    }
    encrypted = service_cipher().encrypt(json.dumps(cfg).encode()).decode()
    with connection(user["id"]) as db:
        scoped(user, db)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail:" + str(user["id"]),))
        if owner != DataOwner(UUID(str(user['id']))):
            raise HTTPException(403, "Mailkonten gehören in deinen privaten Bereich.")
        db.execute('SELECT lumen_lock_data_owner(%s,true)', (owner,))
        existing = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (body.id,)).fetchone()
        if existing:
            if existing["revoked"] or credentials(existing) != cfg or AccountOptions(**existing["preferences"]) != body.preferences:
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
            "INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,imap_target,smtp_target,preferences) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                body.id,
                user["id"],
                owner,
                body.title,
                body.address,
                encrypted,
                body.imap_target,
                body.smtp_target,
                Jsonb(body.preferences.model_dump(mode="json")),
            ),
        ).fetchone()
    return public(row)


@router.get("/accounts")
def accounts(user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
        return [
            public(row)
            for row in db.execute(
                "SELECT * FROM mail_accounts WHERE user_id=%s AND NOT revoked ORDER BY created",
                (user["id"],),
            ).fetchall()
        ]


@router.delete("/accounts/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-account-edit:" + str(identity),))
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
        from .inbox_messages import remember_result
        result = remember_result(db, row, user, result)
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
            return {k: v for k, v in existing.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}
        if (
            db.execute(
                "SELECT count(*) AS n FROM mail_drafts WHERE user_id=%s AND created>now()-interval '1 day'",
                (user["id"],),
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Maximal 100 Entwürfe pro Tag.")
        created = db.execute(
            "INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                body.id,
                user["id"],
                row["data_owner"],
                body.account_id,
                Jsonb(body.recipients),
                body.subject,
                body.body,
            ),
        ).fetchone()
        return {k: v for k, v in created.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")}


@router.get("/drafts")
def drafts(user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
        db.execute(
            "UPDATE mail_drafts SET state='uncertain' WHERE user_id=%s AND state='sending' AND started<now()-interval '2 minutes'",
            (user["id"],),
        )
        rows = db.execute(
            "SELECT * FROM mail_drafts WHERE user_id=%s ORDER BY created DESC LIMIT 100",
            (user["id"],),
        ).fetchall()


    return [{k: v for k, v in row.items() if k not in ("data_owner", "owner_user_id", "owner_project_id")} for row in rows]


@router.post("/drafts/{identity}/decline")
def decline(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        scoped(user, db)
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
        scoped(user, db)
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


from .inbox_organization import router as organization_router

router.include_router(organization_router)


from .inbox_messages import router as message_router

router.include_router(message_router)



from .inbox_actions import router as action_router

router.include_router(action_router)


from .inbox_rules import router as rule_router

router.include_router(rule_router)


from .inbox_accounts import router as account_settings_router

router.include_router(account_settings_router)
