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
from .backup_status import Report
from .backup_catalogue import CatalogueReport, store_catalogue
from typing import Literal

router = APIRouter()


@router.get('/api/backups/devices')
def recovery_devices(user=Depends(current_user)):
    from .mobile_devices import lock
    # Device administration intentionally has no broad RLS table grant. Keep its
    # explicit owner filter, holding current mobile consent for the entire read.
    with connection(user['id']) as permission_db:
        lock(permission_db, user, 'backup')
        with connection() as db:
            return db.execute(
                """SELECT id,name,kind,revoked,backup_disposition,last_backup,last_check,last_restore,
                backup_operation,backup_error,
                NOT revoked AND 'backup'=ANY(capabilities) AS can_restore,
                CASE WHEN backup_state='running' AND backup_seen<now()-interval '15 minutes'
                     THEN 'interrupted' ELSE backup_state END AS backup_state
                FROM devices WHERE user_id=%s AND kind!='mobile' ORDER BY name,id""",
                (user['id'],),
            ).fetchall()


class RecoveryReport(Report):
    operation: Literal["check", "restore"]


@router.post("/bridge/backup-recovery/{identity}/catalogue")
def recovery_catalogue(identity: UUID, body: CatalogueReport, user=Depends(device_user)):
    with connection() as db:
        grant = db.execute(
            """SELECT source_device FROM backup_recovery WHERE id=%s AND user_id=%s
            AND target_device=%s AND NOT revoked AND expires>now() FOR SHARE""",
            (identity, user["id"], user["device_id"]),
        ).fetchone()
        if not grant:
            raise HTTPException(404, "Wiederherstellungsfreigabe nicht verfügbar.")
        store_catalogue(db, user["id"], grant["source_device"], user["device_id"], body)
    return {"ok": True, "reported": len(body.snapshots), "source": "recovery-device-reported"}


@router.post("/bridge/backup-recovery/{identity}/status")
def recovery_status(identity: UUID, body: RecoveryReport, user=Depends(device_user)):
    if body.phase and not (body.operation == "check" and body.full_check and body.state == "running"):
        raise HTTPException(400, "Ungültige Prüfphase.")
    with connection() as db:
        grant = db.execute(
            """SELECT r.source_device,r.target_device FROM backup_recovery r
            JOIN devices d ON d.id=r.source_device
            WHERE r.id=%s AND r.user_id=%s AND r.target_device=%s
            AND NOT r.revoked AND r.expires>now() AND d.backup_disposition!='delete' FOR SHARE OF r""",
            (identity, user["id"], user["device_id"]),
        ).fetchone()
        if not grant:
            raise HTTPException(404, "Wiederherstellungsfreigabe nicht verfügbar.")
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("backup-activity:" + str(body.run),))
        existing = db.execute("SELECT * FROM backup_activity WHERE run=%s", (body.run,)).fetchone()
        if existing:
            if existing["device_id"] != grant["source_device"] or existing["target_device"] != grant["target_device"] or existing["operation"] != body.operation:
                raise HTTPException(409, "Veraltete Statusmeldung.")
            if existing["state"] != "running":
                if existing["state"] == body.state:
                    return {"ok": True, "source": "device-reported"}
                raise HTTPException(409, "Dieser Wiederherstellungslauf ist bereits abgeschlossen.")
            db.execute("UPDATE backup_activity SET state=%s,error=%s,full_check=%s,updated=now() WHERE run=%s", (body.state, body.error, body.full_check, body.run))
        else:
            if body.state != "running":
                raise HTTPException(409, "Wiederherstellungslauf zuerst starten.")
            db.execute(
                "INSERT INTO backup_activity(run,device_id,target_device,operation,state,full_check,error) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                (body.run, grant["source_device"], grant["target_device"], body.operation, body.state, body.full_check, body.error),
            )
        if body.phase == "verify":
            db.execute("UPDATE backup_activity SET verification_started=coalesce(verification_started,clock_timestamp()) WHERE run=%s", (body.run,))
        if body.state == "completed" and body.operation == "restore":
            db.execute("UPDATE devices SET last_restore=now() WHERE id=%s", (grant["target_device"],))
        if body.state == "completed" and body.operation == "check" and body.full_check:
            db.execute("UPDATE devices SET last_check=now() WHERE id=%s", (grant["source_device"],))
            db.execute("""UPDATE backup_snapshots SET checked_at=now() WHERE device_id=%s
                       AND reported_at <= (SELECT verification_started FROM backup_activity WHERE run=%s)""", (grant["source_device"], body.run))
    return {"ok": True, "source": "device-reported"}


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
