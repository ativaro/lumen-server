"""Private Inbox accounts, messages and personal tasks."""

import json
import re
import hashlib
from datetime import date, timedelta
from email.utils import parseaddr
from typing import Literal
from uuid import UUID
from cryptography.fernet import InvalidToken
from fastapi import Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from urllib.parse import quote
from pathlib import PurePosixPath
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.errors import InsufficientPrivilege
from .auth import current_user
from .db import connection
from .service_access import service_cipher
from . import mail_transport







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


def inbox_task(identity:UUID,user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db,user)
        return task_metadata(task_record(db,identity))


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






def folders(identity: UUID, user=Depends(current_user)):
    return read_mail(identity, user, listing=True)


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
