"""Device-reported activity separate from server transport failures and verified checks."""

from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from .devices import device_user, require
from .db import connection

router = APIRouter(prefix="/bridge")


class Report(BaseModel):
    run: UUID
    operation: Literal["backup", "check", "restore"]
    state: Literal["running", "completed", "failed", "cancelled"]
    error: Literal["", "unavailable", "quota", "storage", "client"] = ""
    full_check: bool = False
    phase: Literal["", "verify"] = ""


@router.post("/backup-status")
def report(body: Report, user=Depends(device_user)):
    require(user, "backup")
    if body.phase and not (body.operation == "check" and body.full_check and body.state == "running"):
        raise HTTPException(400, "Ungültige Prüfphase.")
    with connection() as db:
        device = db.execute(
            "SELECT backup_run,backup_state,backup_seen,backup_operation,backup_error FROM devices WHERE id=%s FOR UPDATE",
            (user["device_id"],),
        ).fetchone()
        if body.state == "running":
            if device["backup_run"] == body.run and device["backup_state"] != "running":
                raise HTTPException(409, "Dieser Sicherungslauf ist bereits abgeschlossen.")
            if device["backup_run"] != body.run and device["backup_state"] == "running":
                active = db.execute(
                    "SELECT backup_seen>now()-interval '15 minutes' AS active FROM devices WHERE id=%s",
                    (user["device_id"],),
                ).fetchone()["active"]
                if active:
                    raise HTTPException(409, "Eine Sicherungsaktion läuft bereits.")
            db.execute(
                "UPDATE devices SET backup_run=%s,backup_state='running',backup_operation=%s,backup_seen=now(),backup_error='' WHERE id=%s",
                (body.run, body.operation, user["device_id"]),
            )
        else:
            if device["backup_run"] != body.run or device["backup_operation"] != body.operation:
                raise HTTPException(409, "Veraltete Statusmeldung.")
            if device["backup_state"] != "running":
                if device["backup_state"] == body.state:
                    return {"ok": True, "source": "device-reported"}
                raise HTTPException(409, "Dieser Sicherungslauf ist bereits abgeschlossen.")
            db.execute(
                """UPDATE devices SET backup_state=%s,backup_seen=now(),backup_error=%s,
              last_backup=CASE WHEN %s AND %s='backup' THEN now() ELSE last_backup END,
              last_check=CASE WHEN %s AND %s='check' AND %s THEN now() ELSE last_check END,
              last_restore=CASE WHEN %s AND %s='restore' THEN now() ELSE last_restore END WHERE id=%s""",
                (
                    body.state,
                    device["backup_error"]
                    if body.error == "client" and device["backup_error"]
                    else body.error,
                    body.state == "completed",
                    body.operation,
                    body.state == "completed",
                    body.operation,
                    body.full_check,
                    body.state == "completed",
                    body.operation,
                    user["device_id"],
                ),
            )
        recorded = db.execute(
            """INSERT INTO backup_activity(run,device_id,operation,state,full_check,error)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(run) DO UPDATE
            SET state=excluded.state,error=excluded.error,full_check=excluded.full_check,updated=now()
            WHERE backup_activity.device_id=excluded.device_id
            AND backup_activity.operation=excluded.operation AND backup_activity.target_device IS NULL""",
            (body.run, user["device_id"], body.operation, body.state, body.full_check, body.error),
        )
        if not recorded.rowcount:
            raise HTTPException(409, "Veraltete Statusmeldung.")
        if body.phase == "verify":
            db.execute("UPDATE backup_activity SET verification_started=coalesce(verification_started,clock_timestamp()) WHERE run=%s", (body.run,))
        if body.state == "completed" and body.operation == "check" and body.full_check:
            db.execute("""UPDATE backup_snapshots SET checked_at=now() WHERE device_id=%s
                       AND reported_at <= (SELECT verification_started FROM backup_activity WHERE run=%s)""", (user["device_id"], body.run))
    return {"ok": True, "source": "device-reported"}


def transfer_status(device, error):
    with connection() as db:
        db.execute(
            "UPDATE devices SET backup_seen=now(),backup_error=CASE WHEN %s='' THEN backup_error ELSE %s END WHERE id=%s AND backup_state='running'",
            (error, error, device),
        )
