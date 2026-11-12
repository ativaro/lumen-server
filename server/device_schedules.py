"""Fixed target snapshots and immutable per-run receipts; missed intervals do not pile up.

The schedule routes are native (`rust/src/device_management.rs`); this tick still runs in the Python
worker and creates each run's receipts through the native management route as the schedule owner."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5
from fastapi import HTTPException
from pydantic import BaseModel
from .db import connection


class Management(BaseModel):
    """A schedule row's stored request; the native route validates it again."""
    request_id: UUID
    devices: list[UUID]
    operation: str
    revision: str | None = None


def manage(body, user):
    from .rust_tools import device_request
    return device_request(user, "POST", "/api/device-management", body.model_dump(mode="json"))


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
