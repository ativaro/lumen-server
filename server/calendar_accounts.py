"""Private CalDAV settings and read-only connection verification."""

import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .auth import current_user
from .db import connection
from .inbox import target, task_lock
from .calendar import owned, public, credentials
from .service_access import service_cipher
from . import calendar_dav as dav

router = APIRouter(prefix="/api/calendar")


class AccountEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=100)
    target_id: UUID
    path: str = Field(min_length=1, max_length=2000)
    username: str = Field(min_length=1, max_length=300)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=4000)


@router.get("/accounts/{identity}/settings")
def settings(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        account = owned(db, identity, user)
        if account.get('provider'):
            return public(account)
        return dict(public(account), username=credentials(account)["username"])


@router.patch("/accounts/{identity}/settings")
def edit(identity: UUID, body: AccountEdit, user=Depends(current_user)):
    if not body.title.strip() or ":" in body.username or any(c in body.username for c in "\r\n\0"):
        raise HTTPException(422, "Kontoname und Benutzername prüfen.")
    if body.password and any(c in body.password.get_secret_value() for c in "\r\n\0"):
        raise HTTPException(422, "Ungültiges Passwort.")
    destination = target(body.target_id, "caldav")
    try:
        path = dav.safe_path(body.path, destination)
    except ValueError:
        raise HTTPException(422, "Ungültiger Kalenderpfad.") from None
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("calendar-account-edit:" + str(identity),),
        )
        owned(db, identity, user)
        row = db.execute("SELECT * FROM calendar_accounts WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if row.get('provider'):
            raise HTTPException(409,'Kalender-Anbieterzugänge über Anmeldung erneuern.')
        if row["revision"] != body.revision:
            raise HTTPException(409, "Kalenderkonto inzwischen geändert. Bitte neu laden.")
        cfg = credentials(row)
        changed = (
            row["target_id"] != body.target_id or row["path"] != path or cfg["username"] != body.username
        )
        if changed and body.password is None:
            raise HTTPException(422, "Für einen anderen Kalenderzugang das Passwort erneut eingeben.")
        cfg.update(title=body.title.strip(), target_id=str(body.target_id), path=path, username=body.username)
        if body.password:
            cfg["password"] = body.password.get_secret_value()
        row = db.execute(
            """UPDATE calendar_accounts SET title=%s,target_id=%s,path=%s,config_cipher=%s,
                            revision=revision+1,checked_at=NULL,connection_error='' WHERE id=%s RETURNING *""",
            (
                body.title.strip(),
                body.target_id,
                path,
                service_cipher().encrypt(json.dumps(cfg).encode()).decode(),
                identity,
            ),
        ).fetchone()
        if changed:
            db.execute(
                """UPDATE calendar_proposals SET state='declined',
                          detail='Kalenderzugang geändert. Diesen Termin erneut vorbereiten und prüfen.'
                          WHERE account_id=%s AND state='pending'""",
                (identity,),
            )
        return public(row)


@router.post("/accounts/{identity}/check")
def check(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("calendar-account-edit:" + str(identity),),
        )
        account = owned(db, identity, user)
        try:
            if account.get('provider'):
                from .calendar import calendars
                calendars(identity,user)
            else:
                dav.collections(target(account["target_id"], "caldav"), credentials(account))
            ok = True
        except Exception:
            ok = False
        row = db.execute(
            """UPDATE calendar_accounts SET checked_at=now(),connection_error=%s
                            WHERE id=%s RETURNING *""",
            ("" if ok else "Kalenderzugang prüfen.", identity),
        ).fetchone()
        return dict(public(row), connected=ok)
