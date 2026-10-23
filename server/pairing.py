"""Short-lived browser-to-desktop requests; durable credentials only reach the confirming desktop."""

import os
import secrets
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .auth import current_user
from .db import connection
from .devices import Device, Capability, CAPABILITIES, issue_device
from .identity import digest

router = APIRouter()


class Confirmation(BaseModel):
    capabilities: list[Capability] | None = Field(default=None, max_length=len(CAPABILITIES))
    id: UUID
    code: str = Field(min_length=40, max_length=100)


class PairingRequest(Device):
    target_device_id: UUID | None = None


@router.post("/api/device-pairings")
def start(body: PairingRequest, user=Depends(current_user)):
    identity, code = uuid4(), secrets.token_urlsafe(32)
    with connection() as db:
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        target = None
        if body.target_device_id:
            from .device_lifecycle import reconnect_target
            target = reconnect_target(db, body.target_device_id, user['id'], 'desktop')
            if 'capabilities' not in body.model_fields_set:
                body.capabilities = target['capabilities']
            if user.get('device_kind') == 'mobile' and not set(body.capabilities) <= set(target['capabilities']):
                raise HTTPException(403, 'Zusätzliche Gerätefreigaben bitte mit deinem persönlichen Browserkonto bestätigen.')
            db.execute("UPDATE device_pairings SET state='declined' WHERE target_device_id=%s AND state='pending'", (target['id'],))
        elif user.get('device_kind') == 'mobile':
            raise HTTPException(403, 'Neue Geräte bitte mit deinem persönlichen Browserkonto verbinden. Bestehende Verbindungen kannst du hier wiederherstellen.')
        db.execute("DELETE FROM device_pairings WHERE expires<now()-interval '1 day'")
        pending = db.execute(
            "SELECT count(*) AS n FROM device_pairings WHERE user_id=%s AND state='pending' AND expires>now()",
            (user["id"],),
        ).fetchone()["n"]
        if pending >= 5:
            raise HTTPException(429, "Es sind bereits fünf Verbindungsanfragen offen. Bitte kurz warten.")
        db.execute(
            "INSERT INTO device_pairings(id,user_id,name,code_hash,capabilities,target_device_id,target_revision) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (identity, user["id"], body.name, digest(code), body.capabilities,
             body.target_device_id, target['permissions_revision'] if target else None),
        )
    return {"id": identity, "code": code, "expires_seconds": 300}


@router.get("/api/device-pairings/{identity}")
def status(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            "SELECT device_id, CASE WHEN state='pending' AND expires<=now() THEN 'expired' ELSE state END AS state FROM device_pairings WHERE id=%s AND user_id=%s",
            (identity, user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Anfrage nicht gefunden.")
    return row


@router.delete("/api/device-pairings/{identity}")
def cancel(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            "UPDATE device_pairings SET state='declined' WHERE id=%s AND user_id=%s AND state='pending' RETURNING id",
            (identity, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(
                409, "Diese Anfrage ist bereits abgeschlossen. Geräteübersicht aktualisieren."
            )
    return {"ok": True}


def pending(db, body):
    # Pairing creation and confirmation take the owner lock before the ticket lock.
    db.execute('SELECT id FROM users WHERE id=(SELECT user_id FROM device_pairings WHERE id=%s) FOR UPDATE', (body.id,))
    row = db.execute(
        """SELECT p.*,u.name AS account,u.email FROM device_pairings p JOIN users u ON u.id=p.user_id
        WHERE p.id=%s AND p.code_hash=%s AND p.state='pending' AND p.expires>now() AND u.active FOR UPDATE OF p""",
        (body.id, digest(body.code)),
    ).fetchone()
    if not row:
        raise HTTPException(
            410, "Diese Anfrage ist abgelaufen oder bereits abgeschlossen. Bitte im Server erneut starten."
        )
    return row


@router.post("/bridge/pairings/preview")
def preview(body: Confirmation):
    with connection() as db:
        row = pending(db, body)
    return {
        "server": os.environ["LUMEN_ORIGIN"],
        "name": row["name"],
        "capabilities": row["capabilities"],
        "protocol": 1,
        "pairing_features": ["capabilities_v1"],
        "account": row["account"],
        "email": row["email"],
    }


@router.post("/bridge/pairings/approve")
def approve(body: Confirmation):
    with connection() as db:
        row = pending(db, body)
        rights = row["capabilities"] if body.capabilities is None else list(dict.fromkeys(body.capabilities))
        if not set(rights) <= set(row["capabilities"]):
            raise HTTPException(403, "Nicht angefragte Fähigkeiten können nicht freigegeben werden.")
        row["capabilities"] = rights
        device = issue_device(db, row["user_id"], row["name"], rights, row['target_device_id'], row['target_revision'])
        db.execute(
            "UPDATE device_pairings SET state='connected',device_id=%s WHERE id=%s", (device["id"], body.id)
        )
    return {
        "server": os.environ["LUMEN_ORIGIN"],
        "device_id": device["id"],
        "token": device["token"],
        "backup_token": device["backup_token"],
        "name": row["name"],
        "capabilities": row["capabilities"],
        "protocol": 1,
        "pairing_features": ["capabilities_v1"],
        "account": row["account"],
        "email": row["email"],
    }


@router.post("/bridge/pairings/decline")
def decline(body: Confirmation):
    with connection() as db:
        pending(db, body)
        db.execute("UPDATE device_pairings SET state='declined' WHERE id=%s", (body.id,))
    return {"ok": True}
