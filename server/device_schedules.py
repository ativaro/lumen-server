"""Fixed target snapshots and immutable per-run receipts; missed intervals do not pile up."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .device_management import Management, authorized, manage

router = APIRouter(prefix="/api/device-schedules")


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    request: Management
    interval_minutes: int = Field(default=1440, ge=15, le=525600)
    first_run: datetime


@router.get("")
def listing(user=Depends(current_user)):
    with connection() as db:
        return db.execute(
            "SELECT * FROM device_schedules WHERE user_id=%s ORDER BY name", (user["id"],)
        ).fetchall()


@router.put("/{identity}")
def save(identity: UUID, body: Schedule, user=Depends(current_user)):
    if body.first_run.tzinfo is None or body.first_run < datetime.now(timezone.utc):
        raise HTTPException(422, "Einen zukünftigen Zeitpunkt mit Zeitzone wählen.")
    if len(body.request.devices) != len(set(body.request.devices)):
        raise HTTPException(422, "Jeden Desktop nur einmal auswählen.")
    with connection() as db:
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("device-schedule:" + str(identity),)
        )
        old = db.execute(
            "SELECT user_id FROM device_schedules WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        db.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        if old and old["user_id"] != user["id"]:
            raise HTTPException(404, "Zeitplan nicht gefunden.")
        if (
            not old
            and db.execute(
                "SELECT count(*) AS n FROM device_schedules WHERE user_id=%s", (user["id"],)
            ).fetchone()["n"]
            >= 50
        ):
            raise HTTPException(409, "Maximal 50 Gerätezeitpläne pro Konto.")
        for device in sorted(body.request.devices):
            authorized(db, device, user["id"], body.request.operation)
        return db.execute(
            "INSERT INTO device_schedules(id,user_id,name,request,interval_minutes,next_run) VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,request=EXCLUDED.request,interval_minutes=EXCLUDED.interval_minutes,next_run=EXCLUDED.next_run,enabled=true,last_error=NULL,updated=now() RETURNING *",
            (
                identity,
                user["id"],
                body.name,
                Jsonb(body.request.model_dump(mode="json")),
                body.interval_minutes,
                body.first_run,
            ),
        ).fetchone()


@router.delete("/{identity}")
def remove(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        db.execute("DELETE FROM device_schedules WHERE id=%s AND user_id=%s", (identity, user["id"]))
    return {"ok": True}


def tick():
    # This worker owns the schedule row, while manage owns its normal receipt/ACL locks.
    with connection() as db:
        rows = db.execute(
            "SELECT s.* FROM device_schedules s JOIN users u ON u.id=s.user_id WHERE s.enabled AND u.active AND s.next_run<=now() ORDER BY s.next_run LIMIT 20 FOR UPDATE OF s SKIP LOCKED"
        ).fetchall()
        for row in rows:
            key = uuid5(row["id"], row["next_run"].isoformat())
            payload = Management.model_validate({**row["request"], "request_id": key})
            try:
                manage(payload, dict(id=row["user_id"]))
            except HTTPException as error:
                # Permission/full queue failure pauses this schedule; never retry mutations blindly.
                db.execute(
                    "UPDATE device_schedules SET enabled=false,last_error=%s,updated=now() WHERE id=%s",
                    (error.detail, row["id"]),
                )
            else:
                db.execute(
                    "UPDATE device_schedules SET last_request=%s,last_error=NULL,next_run=%s,updated=now() WHERE id=%s",
                    (key, datetime.now(timezone.utc) + timedelta(minutes=row["interval_minutes"]), row["id"]),
                )
