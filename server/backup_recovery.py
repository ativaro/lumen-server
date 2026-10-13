"""Time-limited recovery delegated to a new device; never permits backup data writes."""

import secrets
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from .auth import current_user
from .db import connection
from .devices import device_user
from .engine import cipher
from .identity import digest

router = APIRouter()


class RecoveryGrant(BaseModel):
    target_device: UUID


@router.post("/api/backups/{source}/recovery")
def grant(source: UUID, body: RecoveryGrant, user=Depends(current_user)):
    if source == body.target_device:
        raise HTTPException(400, "Ein anderes, neu verbundenes Gerät auswählen.")
    with connection() as db:
        devices = db.execute(
            "SELECT id,revoked,backup_disposition FROM devices WHERE user_id=%s AND id=ANY(%s) ORDER BY id FOR UPDATE",
            (user["id"], [source, body.target_device]),
        ).fetchall()
        if len(devices) != 2 or next(d for d in devices if d["id"] == body.target_device)["revoked"]:
            raise HTTPException(404, "Gerät nicht verfügbar.")
        if next(d for d in devices if d["id"] == source)["backup_disposition"] == "delete":
            raise HTTPException(409, "Diese Sicherung wurde zur Löschung bestimmt.")
        db.execute(
            "UPDATE backup_recovery SET revoked=true WHERE user_id=%s AND source_device=%s AND target_device=%s",
            (user["id"], source, body.target_device),
        )
        token = secrets.token_urlsafe(48)
        row = db.execute(
            """INSERT INTO backup_recovery(id,user_id,source_device,target_device,token_hash,token_cipher,expires)
           VALUES (%s,%s,%s,%s,%s,%s,now()+interval '1 hour') RETURNING id,expires""",
            (
                uuid4(),
                user["id"],
                source,
                body.target_device,
                digest(token),
                cipher().encrypt(token.encode()).decode(),
            ),
        ).fetchone()
    return row


@router.get("/api/backups/recovery")
def grants(user=Depends(current_user)):
    with connection() as db:
        return db.execute(
            "SELECT id,source_device,target_device,expires,revoked FROM backup_recovery WHERE user_id=%s ORDER BY created DESC LIMIT 100",
            (user["id"],),
        ).fetchall()


@router.delete("/api/backups/recovery/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        db.execute(
            "UPDATE backup_recovery SET revoked=true WHERE id=%s AND user_id=%s", (identity, user["id"])
        )
    return {"ok": True}


@router.get("/bridge/backup-targets")
def targets(user=Depends(device_user)):
    with connection() as db:
        rows = db.execute(
            """SELECT r.id,r.source_device,r.token_cipher,r.expires,d.name FROM backup_recovery r
          JOIN devices d ON d.id=r.source_device WHERE r.target_device=%s AND r.user_id=%s
          AND NOT r.revoked AND r.expires>now() ORDER BY r.created DESC LIMIT 20""",
            (user["device_id"], user["id"]),
        ).fetchall()
    return [
        dict(
            id=r["id"],
            device_id=r["source_device"],
            name=r["name"],
            expires=r["expires"].timestamp(),
            backup_token=cipher().decrypt(r["token_cipher"].encode()).decode(),
        )
        for r in rows
    ]


def recovery_user(token, source):
    with connection() as db:
        row = db.execute(
            """SELECT r.user_id AS id,r.source_device AS device_id FROM backup_recovery r
          JOIN users u ON u.id=r.user_id JOIN devices d ON d.id=r.target_device
          WHERE r.token_hash=%s AND r.source_device=%s AND NOT r.revoked AND r.expires>now()
          AND u.active AND NOT d.revoked AND d.user_id=r.user_id""",
            (digest(token), source),
        ).fetchone()
    if not row:
        raise HTTPException(401, "Wiederherstellungszugang abgelaufen oder widerrufen.")
    return row
