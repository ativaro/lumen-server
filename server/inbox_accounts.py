"""Account edits are explicit; saved secrets never leave the server."""

import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import AccountOptions, credentials, owned, public, target, task_lock
from .service_access import service_cipher
from . import mail_transport

router = APIRouter(prefix="/api/inbox")


class AccountEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=100)
    preferences: AccountOptions = Field(default_factory=AccountOptions)
    username: str | None = Field(default=None, min_length=1, max_length=300)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=4000)
    imap_target: UUID | None = None
    smtp_target: UUID | None = None


@router.get("/accounts/{identity}/settings")
def settings(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
        return dict(public(row), username=credentials(row)["username"])


@router.patch("/accounts/{identity}/settings")
def edit(identity: UUID, body: AccountEdit, user=Depends(current_user)):
    if not body.title.strip():
        raise HTTPException(422, "Kontoname erforderlich.")
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-account-edit:" + str(identity),)
        )
        # The exclusive row lock serializes changes with already authorized mail I/O.
        owned(db, identity, user)
        row = db.execute("SELECT * FROM mail_accounts WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if row["revision"] != body.revision:
            raise HTTPException(409, "Konto inzwischen geändert. Bitte neu laden.")
        cfg = credentials(row)
        if row["auth_provider"] and any(value is not None for value in (body.username, body.password, body.imap_target, body.smtp_target)):
            raise HTTPException(422, "Anbieterzugang über Wiederverbinden erneuern. Mailserver und Benutzer bleiben beim Anbieter.")
        new_imap, new_smtp = body.imap_target or row["imap_target"], body.smtp_target or row["smtp_target"]
        username = body.username if body.username is not None else cfg["username"]
        if new_imap != row["imap_target"] or new_smtp != row["smtp_target"] or username != cfg["username"]:
            if body.password is None:
                raise HTTPException(
                    422, "Bei Änderungen von Server oder Benutzername das Passwort neu eingeben."
                )
        if any(c in username for c in "\r\n\0"):
            raise HTTPException(422, "Ungültiger Benutzername.")
        password = body.password.get_secret_value() if body.password is not None else cfg["password"]
        if any(c in password for c in "\r\n\0"):
            raise HTTPException(422, "Ungültiges Passwort.")
        target(new_imap, "imap")
        target(new_smtp, "smtp")
        cfg.update(
            title=body.title.strip(),
            username=username,
            password=password,
            imap_target=str(new_imap),
            smtp_target=str(new_smtp),
        )
        changed = db.execute(
            """UPDATE mail_accounts SET title=%s,preferences=%s,config_cipher=%s,imap_target=%s,smtp_target=%s,
               revision=revision+1,checked_at=NULL,connection_error=false WHERE id=%s RETURNING *""",
            (
                body.title.strip(),
                Jsonb(body.preferences.model_dump(mode="json")),
                service_cipher().encrypt(json.dumps(cfg).encode()).decode(),
                new_imap,
                new_smtp,
                identity,
            ),
        ).fetchone()
        return public(changed)


@router.post("/accounts/{identity}/check")
def check(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("mail-account-edit:" + str(identity),)
        )
        row = owned(db, identity, user)
        cfg = credentials(row)
        result = {"imap": False, "smtp": False}
        for protocol in result:
            try:
                destination = target(row[protocol + "_target"], protocol)
                if protocol == "imap":
                    mail_transport.inbox(destination, cfg, listing=True)
                else:
                    mail_transport.verify_smtp(destination, cfg)
                result[protocol] = True
            except Exception:
                pass  # Provider replies may contain delegated account information.
        db.execute(
            "UPDATE mail_accounts SET checked_at=now(),connection_error=%s WHERE id=%s",
            (not all(result.values()), identity),
        )
        return result
