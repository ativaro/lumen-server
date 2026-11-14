"""Explicitly paired devices only receive their owner's permitted account data."""

from typing import Literal, get_args
from fastapi import HTTPException, Request
from .db import connection
from .identity import digest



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
