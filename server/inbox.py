"""Private Inbox accounts, messages and personal tasks."""

import json
import re
import hashlib
import io
from datetime import date, timedelta
from email.utils import parseaddr
from typing import Literal, Annotated
from uuid import UUID, uuid4, uuid5
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from urllib.parse import quote
from pathlib import PurePosixPath
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from psycopg.errors import InsufficientPrivilege
from psycopg.types.json import Jsonb
from .auth import current_user, admin_user
from .content import personal_owner
from .db import connection
from .data_ownership import DataOwner
from .service_access import service_cipher, resolve
from . import mail_transport
from .mail_search import MailSearch
from types import SimpleNamespace

router = APIRouter(prefix="/api/inbox")


class InboxTaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    title: str = Field(min_length=1, max_length=300)
    body: str = Field(default="", max_length=12000)
    due: date | None = None
    source_id: UUID | None = None

    @model_validator(mode="after")
    def valid(self):
        self.title = self.title.strip()
        if not self.title or "\0" in self.title + self.body or len(self.body.encode()) > 48000:
            raise ValueError("Ungültiger Aufgabeninhalt.")
        return self


class InboxTaskEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    done: bool
    trashed: bool


def task_lock(db,user):
    _device_scope(user,db)
    try:db.execute('SELECT lumen_lock_inbox_task(%s)',(user.get('device_id'),))
    except InsufficientPrivilege:
        raise HTTPException(403,'Die Inbox-Freigabe wurde entzogen.') from None


def task_metadata(row):
    return {
        k: row[k]
        for k in (
            "id",
            "operation_id",
            "title",
            "due",
            "done",
            "trashed",
            "state",
            "revision",
            "source_id",
            "created",
            "updated",
        )
    }


def task_record(db,identity):
    row=db.execute('SELECT * FROM inbox_tasks WHERE id=%s FOR UPDATE',(identity,)).fetchone()
    if not row:raise HTTPException(404,'Inbox-Aufgabe nicht gefunden.')
    return row


@router.post("/tasks")
def create_inbox_task(body: InboxTaskCreate, user=Depends(current_user)):
    from . import storage

    content = body.body.encode()
    submitted = body.model_dump(mode="json", exclude={"operation_id"})
    if submitted["source_id"] is None:
        submitted.pop("source_id")
    signature = hashlib.sha256(json.dumps(submitted, sort_keys=True).encode()).hexdigest()
    identity = uuid5(user["id"], "inbox-task:" + str(body.operation_id))
    with connection(user["id"]) as db:
        task_lock(db, user)
        if body.source_id:
            from .inbox_messages import reference

            reference(db, body.source_id, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("inbox-tasks:" + str(user["id"]),)
        )
        row = db.execute("SELECT * FROM inbox_tasks WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if row:
            if row["fingerprint"] != signature:
                raise HTTPException(409, "Diese Aufgabenkennung wurde bereits anders verwendet.")
            if row["state"] == "ready":
                return task_metadata(row)
        else:
            if db.execute("SELECT count(*) n FROM inbox_tasks").fetchone()["n"] >= 500:
                raise HTTPException(
                    507, "Maximal 500 Inbox-Aufgaben einschließlich Papierkorb und begonnener Anlagen."
                )
            with storage.storage_errors():
                destination = storage.dedicated(storage.target(category="app_data"))
            row = db.execute(
                """INSERT INTO inbox_tasks(id,owner_id,operation_id,fingerprint,title,due,body_target,body_key,body_size,body_sha256,source_id)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    identity,
                    user["id"],
                    body.operation_id,
                    signature,
                    body.title,
                    body.due,
                    destination["id"],
                    "inbox-" + identity.hex,
                    len(content),
                    hashlib.sha256(content).hexdigest(),
                    body.source_id,
                ),
            ).fetchone()
    # Commit the original target/hash before object I/O, as with existing object reservations.
    with storage.storage_errors():
        destination = storage.dedicated(storage.target(row["body_target"]))
        storage.Objects(destination).put(row["body_key"], io.BytesIO(content))
    with connection(user["id"]) as db:
        task_lock(db, user)
        current = task_record(db, identity)
        if current["state"] == "pending":
            current = db.execute(
                "UPDATE inbox_tasks SET state='ready',updated=now() WHERE id=%s RETURNING *", (identity,)
            ).fetchone()
        return task_metadata(current)


@router.get('/tasks')
def inbox_tasks(trash:bool=False,offset:int=Query(0,ge=0,le=500),user=Depends(current_user),
                status:Literal['all','open','due','upcoming','done']='all',search:str=Query('',max_length=200),on:date|None=None):
    search=search if isinstance(search,str) else ''
    today=on or date.today()
    with connection(user['id']) as db:
        task_lock(db,user)
        rows=db.execute('''SELECT * FROM inbox_tasks WHERE trashed=%s
            AND (%s='all' OR (%s='done' AND done) OR (%s='open' AND NOT done)
                 OR (%s='due' AND NOT done AND due<=%s)
                 OR (%s='upcoming' AND NOT done AND due<=%s))
            AND (%s='' OR title ILIKE %s ESCAPE '\\')
            ORDER BY done,due NULLS LAST,created DESC,id LIMIT 101 OFFSET %s''',
            (trash,status,status,status,status,today,status,today+timedelta(days=7),search,'%'+search.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%',offset)).fetchall()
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


class InboxTaskContentEdit(InboxTaskCreate):
    revision: int = Field(ge=1)


@router.put("/tasks/{identity}")
def edit_inbox_task_content(identity: UUID, body: InboxTaskContentEdit, user=Depends(current_user)):
    from . import storage
    from .inbox_messages import reference

    content = body.body.encode()
    signature = hashlib.sha256(json.dumps(body.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("inbox-task-edit:" + str(identity),)
        )
        task = task_record(db, identity)
        prior = db.execute("SELECT * FROM inbox_task_edits WHERE id=%s", (body.operation_id,)).fetchone()
        if prior:
            if prior["fingerprint"] != signature or prior["task_id"] != identity:
                raise HTTPException(409, "Diese Bearbeitungskennung wurde bereits anders verwendet.")
            if prior["state"] == "published":
                return task_metadata(task)
        if task["revision"] != body.revision or task["state"] != "ready":
            raise HTTPException(409, "Aufgabe inzwischen geändert. Bitte neu laden.")
        if body.source_id:
            reference(db, body.source_id, user)
        if not prior:
            with storage.storage_errors():
                destination = storage.dedicated(storage.target(category="app_data"))
            prior = db.execute(
                """INSERT INTO inbox_task_edits(id,owner_id,task_id,expected_revision,fingerprint,target_id,object_key,body_size,body_sha256)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                (
                    body.operation_id,
                    user["id"],
                    identity,
                    body.revision,
                    signature,
                    destination["id"],
                    "inbox-edit-" + body.operation_id.hex,
                    len(content),
                    hashlib.sha256(content).hexdigest(),
                ),
            ).fetchone()
            if not prior:
                raise HTTPException(409, "Diese Bearbeitungskennung wurde bereits verwendet.")
        storage._register_publication(db, prior["target_id"], prior["object_key"])
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("inbox-task-edit:" + str(identity),)
        )
        task = task_record(db, identity)
        prior = db.execute(
            "SELECT * FROM inbox_task_edits WHERE id=%s FOR UPDATE", (body.operation_id,)
        ).fetchone()
        if prior["state"] == "published":
            return task_metadata(task)
        if task["revision"] != body.revision:
            raise HTTPException(409, "Aufgabe inzwischen geändert. Bitte neu laden.")
        if body.source_id:
            reference(db, body.source_id, user)
        with storage._publication_lock(db, prior["target_id"], prior["object_key"]):
            with storage.storage_errors():
                destination = storage.dedicated(storage.target(prior["target_id"]))
                storage.Objects(destination).put(prior["object_key"], io.BytesIO(content))
            row = db.execute(
                """UPDATE inbox_tasks SET title=%s,due=%s,source_id=%s,
                body_target=%s,body_key=%s,body_size=%s,body_sha256=%s,revision=revision+1,updated=now()
                WHERE id=%s RETURNING *""",
                (
                    body.title,
                    body.due,
                    body.source_id,
                    prior["target_id"],
                    prior["object_key"],
                    prior["body_size"],
                    prior["body_sha256"],
                    identity,
                ),
            ).fetchone()
            db.execute("UPDATE inbox_task_edits SET state='published' WHERE id=%s", (body.operation_id,))
            db.execute("RESET ROLE")
            db.execute(
                "DELETE FROM storage_gc WHERE target_id=%s AND key=%s",
                (prior["target_id"], prior["object_key"]),
            )
            storage._register_publication(db, task["body_target"], task["body_key"])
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


def _device_scope(user, db=None):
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


def scoped(user, db=None):
    _device_scope(user, db)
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
    return {
        key: row[key]
        for key in (
            "id",
            "title",
            "address",
            "imap_target",
            "smtp_target",
            "preferences",
            "revision",
            "checked_at",
            "connection_error",
            "auth_provider",
        )
    }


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
    if cfg.get("auth_provider", "") != row.get("auth_provider", ""):
        raise HTTPException(409, "Ungültige Anmeldemethode des Mailkontos.")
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
        if owner != DataOwner(UUID(str(user["id"]))):
            raise HTTPException(403, "Mailkonten gehören in deinen privaten Bereich.")
        db.execute("SELECT lumen_lock_data_owner(%s,true)", (owner,))
        existing = db.execute("SELECT * FROM mail_accounts WHERE id=%s", (body.id,)).fetchone()
        if existing:
            if (
                existing["revoked"]
                or credentials(existing) != cfg
                or AccountOptions(**existing["preferences"]) != body.preferences
            ):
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
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-account-edit:" + str(identity),)
        )
        owned(db, identity, user)
        db.execute("UPDATE mail_accounts SET revoked=true,config_cipher='' WHERE id=%s", (identity,))
        db.execute("DELETE FROM inbox_oauth_tokens WHERE account_id=%s", (identity,))
        db.execute(
            "UPDATE mail_drafts SET state='declined',approved_revision=NULL,scheduled_at=NULL,revision=revision+1,detail='Mailkonto entfernt. Diese Nachricht wird nicht versendet.' WHERE account_id=%s AND state IN ('pending','queued','scheduled')",
            (identity,),
        )
    return {"ok": True}


def read_mail(
    identity,
    user,
    before=None,
    uid=None,
    validity=None,
    attachment=None,
    folder="INBOX",
    listing=False,
    search="",
    include_folders=False,
    scan=None,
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
            if scan is not None:
                from .mail_search import search as search_mail
                result=search_mail(target(row["imap_target"],"imap"),cfg,scan)
            else:
                result = mail_transport.inbox(
                    target(row["imap_target"], "imap"),
                    cfg,
                    before,
                    uid,
                    validity,
                    attachment,
                    folder,
                    listing,
                    **({"search": search} if search else {}),
                    **({"include_folders":True} if include_folders else {}),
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
    search: str = Query("", max_length=300),
    include_folders: bool = False,
):
    return read_mail(identity, user, before=before, folder=folder, search=search,include_folders=include_folders)


@router.get("/accounts/{identity}/search")
def search_messages(identity: UUID, options: Annotated[MailSearch, Query()], user=Depends(current_user)):
    return read_mail(identity,user,scan=options)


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
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
        cfg = credentials(row)

    def check():
        with connection(user["id"]) as db:
            owned(db, identity, user)
            target(row["imap_target"], "imap")

    stream = mail_transport.stream_attachment(
        target(row["imap_target"], "imap"), cfg, uid, validity, folder, value, check
    )
    try:
        first = next(stream, b"")
    except HTTPException:
        raise
    except Exception:
        stream.close()
        raise HTTPException(502, "Der Anhang konnte nicht geladen werden.") from None

    def content():
        try:
            yield first
            yield from stream
        finally:
            stream.close()

    return StreamingResponse(
        content(),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
