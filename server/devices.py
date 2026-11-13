"""Explicitly paired devices only receive their owner's permitted account data."""

import secrets
from uuid import uuid4
from typing import Literal, get_args
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from .auth import current_user
from .db import connection
from .identity import digest

router = APIRouter(prefix="/api")


Capability = Literal[
    "backup",
    "tasks",
    "artifacts",
    "memory",
    "memory_sync",
    "preferences_sync",
    "notifications",
    "desktop",
    "services",
    "inbox",
    "household",
    "notes",
    "projects",
    "code",
    "translate",
    "media",
    "drive",
    "drive_sharing",
    "photos",
    "vault_sync",
    "wake",
    "manage",
    "approvals",
    "system_read",
    "device_control",
    "browser",
]
CAPABILITIES = list(get_args(Capability))


class Permissions(BaseModel):
    capabilities: list[Capability] = Field(default_factory=lambda: CAPABILITIES.copy(), max_length=len(CAPABILITIES))
    protocol: Literal[1] = 1


class Device(Permissions):
    name: str = Field(min_length=1, max_length=90)


@router.post("/devices")
def pair(body: Device, user=Depends(current_user)):
    with connection() as db:
        return issue_device(db, user["id"], body.name, body.capabilities)


def issue_device(db, user_id, name, capabilities=None, target_device_id=None, target_revision=None):
    identity = target_device_id or uuid4()
    token = secrets.token_urlsafe(48)
    backup_token = secrets.token_urlsafe(48)
    user = db.execute("SELECT active FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
    if not user or not user["active"]:
        raise HTTPException(403, "Dieses Konto ist nicht aktiv.")
    if target_device_id:
        from .device_lifecycle import reconnect_target
        reconnect_target(db, identity, user_id, 'desktop', target_revision)
    if (
        db.execute(
            "SELECT count(*) AS n FROM devices WHERE user_id=%s AND NOT revoked AND id!=%s", (user_id, identity)
        ).fetchone()["n"]
        >= 20
    ):
        raise HTTPException(409, "Maximal 20 aktive Geräte pro Konto.")
    if target_device_id:
        db.execute('DELETE FROM sessions WHERE device_id=%s', (identity,))
        db.execute('''UPDATE devices SET name=%s,token_hash=%s,backup_hash=%s,capabilities=%s,
            revoked=false,disconnected_at=NULL,last_seen=NULL,permissions_revision=permissions_revision+1
            WHERE id=%s''', (name, digest(token), digest(backup_token), capabilities, identity))
        return {'id': identity, 'token': token, 'backup_token': backup_token}
    db.execute(
        "INSERT INTO devices(id,user_id,name,token_hash,backup_hash,capabilities,backup_target) VALUES (%s,%s,%s,%s,%s,%s,(SELECT target_id FROM storage_classes WHERE name='backup'))",
        (
            identity,
            user_id,
            name,
            digest(token),
            digest(backup_token),
            CAPABILITIES if capabilities is None else capabilities,
        ),
    )
    return {"id": identity, "token": token, "backup_token": backup_token}


def require(user, capability):
    # Recheck at every tool call; a long-lived transport does not retain revoked rights.
    with connection() as db:
        valid = db.execute(
            "SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=%s AND d.user_id=%s AND NOT d.revoked AND u.active AND %s=ANY(d.capabilities) AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now()))",
            (user["device_id"], user["id"], capability),
        ).fetchone()
    if not valid:
        raise HTTPException(403, "Diese Gerätefähigkeit ist nicht freigegeben.")


def token_user(token, backup=False):
    if not token or len(token) > 200:
        raise HTTPException(401, "Gerät nicht verbunden.")
    with connection() as db:
        row = db.execute(
            """SELECT u.id,u.name FROM users u WHERE u.active AND EXISTS(
          SELECT 1 FROM devices d WHERE d.user_id=u.id AND NOT d.revoked
          AND CASE WHEN %s THEN d.backup_hash ELSE d.token_hash END =%s) FOR SHARE OF u""",
            (backup, digest(token)),
        ).fetchone()
        if not row:
            raise HTTPException(401, "Gerät nicht verbunden oder Zugriff beendet.")
        device = db.execute(
            """SELECT id AS device_id,notification_cursor,capabilities,protocol,permissions_revision FROM devices
            WHERE user_id=%s AND NOT revoked AND CASE WHEN %s THEN backup_hash ELSE token_hash END=%s FOR UPDATE""",
            (row['id'], backup, digest(token)),
        ).fetchone()
        if not device:
            raise HTTPException(401, "Gerät nicht verbunden oder Zugriff beendet.")
        row.update(device)
        if backup and "backup" not in row["capabilities"]:
            raise HTTPException(403, "Sicherungszugriff ist nicht freigegeben.")
        db.execute("UPDATE devices SET last_seen=now() WHERE id=%s", (row["device_id"],))
    from .data_ownership import DataOwner
    row['data_owner'] = DataOwner(row['id'])
    return row


def device_user(request: Request):
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        raise HTTPException(401, "Geräteschlüssel fehlt.")
    return token_user(token)
