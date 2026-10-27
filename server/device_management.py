"""Bounded delegated desktop operations. Device ownership is never inferred from admin."""

from typing import Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .devices import device_user, require
from . import desktop_actions

router = APIRouter(prefix="/api")
Operation = Literal["services", "restart-watch", "restart-jobs", "update-check", "update-apply"]
OPERATIONS = {"services", "restart-watch", "restart-jobs", "update-check", "update-apply"}


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    operations: list[Operation] = Field(min_length=1, max_length=5)


def owned(db, device, user):
    row = db.execute(
        "SELECT * FROM devices WHERE id=%s AND user_id=%s AND NOT revoked FOR UPDATE", (device, user["id"])
    ).fetchone()
    if not row:
        raise HTTPException(404, "Gerät nicht gefunden.")
    return row


@router.get("/devices/{device}/managers")
def managers(device: UUID, user=Depends(current_user)):
    with connection() as db:
        owned(db, device, user)
        return db.execute(
            "SELECT g.id,g.operations,g.revision,u.name,u.email FROM device_management_grants g JOIN users u ON u.id=g.delegate_id WHERE g.device_id=%s",
            (device,),
        ).fetchall()


@router.put("/devices/{device}/managers")
def grant(device: UUID, body: Grant, user=Depends(current_user)):
    with connection() as db:
        owned(db, device, user)
        person = db.execute(
            "SELECT id FROM users WHERE lower(email)=lower(%s) AND active", (body.email.strip(),)
        ).fetchone()
        if not person or person["id"] == user["id"]:
            raise HTTPException(400, "Ein anderes aktives Lumen-Konto angeben.")
        return db.execute(
            "INSERT INTO device_management_grants(id,device_id,delegate_id,operations) VALUES(%s,%s,%s,%s) ON CONFLICT(device_id,delegate_id) DO UPDATE SET operations=EXCLUDED.operations,revision=device_management_grants.revision+1 RETURNING id,operations,revision",
            (uuid4(), device, person["id"], sorted(set(body.operations))),
        ).fetchone()


@router.delete("/devices/{device}/managers/{identity}")
def withdraw(device: UUID, identity: UUID, user=Depends(current_user)):
    with connection() as db:
        owned(db, device, user)
        db.execute("DELETE FROM device_management_grants WHERE id=%s AND device_id=%s", (identity, device))
    return {"ok": True}


@router.get("/managed-devices")
def managed(user=Depends(current_user)):
    with connection() as db:
        return db.execute(
            """SELECT d.id,d.name,d.last_seen,d.inventory,d.user_id=%s AS owned,
          coalesce(d.last_seen>clock_timestamp()-interval '90 seconds',false) AS recently_seen,
          CASE WHEN d.user_id=%s THEN CASE WHEN 'manage'=ANY(d.capabilities) THEN %s::text[] ELSE ARRAY['services','update-check'] END ELSE g.operations END AS operations
          FROM devices d JOIN users u ON u.id=d.user_id
          LEFT JOIN device_management_grants g ON g.device_id=d.id AND g.delegate_id=%s
          WHERE NOT d.revoked AND u.active AND 'desktop'=ANY(d.capabilities)
          AND ('manage'=ANY(d.capabilities) OR ('system_read'=ANY(d.capabilities) AND d.user_id=%s))
          AND (d.user_id=%s OR (g.id IS NOT NULL AND 'manage'=ANY(d.capabilities))) ORDER BY d.name""",
            (user["id"], user["id"], sorted(OPERATIONS), user["id"], user["id"], user["id"]),
        ).fetchall()


class Management(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    devices: list[UUID] = Field(min_length=1, max_length=20)
    operation: Operation
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")

    @model_validator(mode="after")
    def checked_version(self):
        if (self.operation == "update-apply") != (self.revision is not None):
            raise ValueError("Eine zuvor geprüfte Update-Version angeben.")
        return self


def authorized(db, device, actor, operation):
    row = db.execute(
        "SELECT d.* FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=%s AND NOT d.revoked AND u.active AND 'desktop'=ANY(d.capabilities) FOR UPDATE OF d",
        (device,),
    ).fetchone()
    if not row or not (
        "manage" in row["capabilities"]
        or (
            row["user_id"] == actor
            and "system_read" in row["capabilities"]
            and operation in ("services", "update-check")
        )
    ):
        raise HTTPException(403, "Geräteverwaltung nicht freigegeben.")
    grant = None
    if row["user_id"] != actor:
        grant = db.execute(
            "SELECT g.* FROM device_management_grants g JOIN users u ON u.id=g.delegate_id WHERE device_id=%s AND delegate_id=%s AND u.active AND %s=ANY(operations)",
            (device, actor, operation),
        ).fetchone()
        if not grant:
            raise HTTPException(403, "Diese Verwaltungsaktion ist nicht freigegeben.")
    return row, grant


def validate_action(db, row):
    data = row["management"]
    _, grant = authorized(db, row["device_id"], row["requested_by"], data["operation"])
    if data.get("grant") != (str(grant["id"]) if grant else None) or data.get("grant_revision") != (
        grant["revision"] if grant else None
    ):
        raise HTTPException(403, "Die Verwaltungsfreigabe hat sich geändert.")


@router.post("/device-management")
def manage(body: Management, user=Depends(current_user)):
    targets = sorted(set(body.devices))
    if len(targets) != len(body.devices):
        raise HTTPException(422, "Jeden Desktop nur einmal auswählen.")
    with connection() as db:
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        # A separate receipt key lives in management JSON; existing batch_id stays diagnostic-only.
        previous = db.execute(
            "SELECT *,expires<=now() AS expired FROM desktop_actions WHERE requested_by=%s AND management->>'request_id'=%s ORDER BY device_id",
            (user["id"], str(body.request_id)),
        ).fetchall()
        if previous:
            if [r["device_id"] for r in previous] != targets or any(
                r["management"]["operation"] != body.operation
                or r["management"].get("revision") != body.revision
                for r in previous
            ):
                raise HTTPException(409, "Diese Anfrage gehört zu einer anderen Verwaltungsaktion.")
            for row in previous:
                validate_action(db, row)
            return dict(id=body.request_id, actions=previous)
        rows = []
        for device in targets:
            target, grant = authorized(db, device, user["id"], body.operation)
            if (
                db.execute(
                    "SELECT count(*) AS n FROM desktop_actions WHERE device_id=%s AND state IN ('pending','claimed') AND expires>now()",
                    (device,),
                ).fetchone()["n"]
                >= 5
            ):
                raise HTTPException(429, "Es warten bereits fünf Desktop-Anfragen.")
            data = dict(
                operation=body.operation,
                revision=body.revision,
                request_id=str(body.request_id),
                grant=str(grant["id"]) if grant else None,
                grant_revision=grant["revision"] if grant else None,
            )
            rows.append(
                db.execute(
                    "INSERT INTO desktop_actions(id,user_id,device_id,app,requested_by,management,expires) VALUES(%s,%s,%s,'management',%s,%s,now()+interval '30 minutes') RETURNING *",
                    (uuid4(), target["user_id"], device, user["id"], Jsonb(data)),
                ).fetchone()
            )
        return dict(id=body.request_id, actions=rows)


@router.get("/device-management/{identity}")
def status(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        rows = db.execute(
            "SELECT *,expires<=now() AND state IN ('pending','claimed') AS expired FROM desktop_actions WHERE requested_by=%s AND management->>'request_id'=%s ORDER BY device_id",
            (user["id"], str(identity)),
        ).fetchall()
        if not rows:
            raise HTTPException(404, "Verwaltungsauftrag nicht gefunden.")
        # Withdrawn grants must stop exposing device results to the former delegate.
        for row in rows:
            validate_action(db, row)
        return dict(id=identity, actions=rows)


# Paired desktops use the same receipts, grants and queue as the web client.
bridge = APIRouter(prefix="/bridge/management")


@bridge.get("")
def bridge_devices(user=Depends(device_user)):
    require(user, "device_control")
    from .devices import devices

    own = {str(d["id"]): d for d in devices(user) if not d["revoked"]}
    rows = {str(d["id"]): dict(d, wake_ready=False) for d in managed(user)}
    for identity, d in own.items():
        rows.setdefault(identity, {k: d[k] for k in ("id", "name", "last_seen", "inventory")})
        rows[identity].update(owned=True, wake_ready=bool(d["wake_profile"]))
        rows[identity].setdefault("operations", [])
    return list(rows.values())


@bridge.post("")
def bridge_manage(body: Management, user=Depends(device_user)):
    require(user, "device_control")
    return manage(body, user)


@bridge.get("/{identity}")
def bridge_status(identity: UUID, user=Depends(device_user)):
    require(user, "device_control")
    return status(identity, user)


@bridge.post("/{identity}/wake")
def bridge_wake(identity: UUID, body: desktop_actions.WakeRequest, user=Depends(device_user)):
    require(user, "device_control")
    require(user, "wake")
    return desktop_actions.wake(identity, body, user)


@bridge.get("/{identity}/wake")
def bridge_wake_status(identity: UUID, user=Depends(device_user)):
    require(user, "device_control")
    require(user, "wake")
    result = desktop_actions.action_status(identity, user)
    if result["app"] != "wake":
        raise HTTPException(404, "Weckauftrag nicht gefunden.")
    return result
