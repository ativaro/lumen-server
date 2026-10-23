"""Owner-scoped backup metadata. Keys, file paths and plaintext never enter this catalogue."""

from datetime import datetime, timedelta, timezone
import os
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field, field_validator

from .auth import current_user
from .db import connection
from .devices import device_user, require

router = APIRouter()
SnapshotID = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Count = Annotated[int, Field(ge=0, le=2**63 - 1, strict=True)]


class Snapshot(BaseModel):
    snapshot_id: SnapshotID
    captured_at: AwareDatetime
    logical_bytes: Count | None = None
    files: Count | None = None

    @field_validator("captured_at")
    @classmethod
    def reasonable_time(cls, value):
        if value.year < 1970 or value > datetime.now(timezone.utc) + timedelta(minutes=5):
            raise ValueError("Ungültiger Sicherungszeitpunkt.")
        return value


class CatalogueReport(BaseModel):
    snapshots: Annotated[list[Snapshot], Field(max_length=500)]


class Mark(BaseModel):
    pinned: bool
    label: Annotated[str, Field(max_length=80)] = ""

    @field_validator("label")
    @classmethod
    def clean_label(cls, value):
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Ungültige Markierung.")
        return value.strip()


@router.post("/bridge/backup-catalogue")
def report(body: CatalogueReport, user=Depends(device_user)):
    require(user, "backup")
    with connection() as db:
        device = db.execute(
            "SELECT backup_disposition FROM devices WHERE id=%s AND user_id=%s FOR SHARE",
            (user["device_id"], user["id"]),
        ).fetchone()
        if not device or device["backup_disposition"] == "delete":
            raise HTTPException(409, "Sicherungszugriff beendet.")
        for item in body.snapshots:
            db.execute(
                """INSERT INTO backup_snapshots(device_id,snapshot_id,captured_at,logical_bytes,files)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(device_id,snapshot_id) DO UPDATE
                SET logical_bytes=coalesce(excluded.logical_bytes,backup_snapshots.logical_bytes),
                    files=coalesce(excluded.files,backup_snapshots.files),reported_at=now()""",
                (user["device_id"], item.snapshot_id, item.captured_at, item.logical_bytes, item.files),
            )
    return {"ok": True, "reported": len(body.snapshots), "source": "device-reported"}


@router.get("/api/backups/catalogue")
def catalogue(
    device: UUID | None = None,
    query: str = Query("", max_length=150),
    after: AwareDatetime | None = None,
    before: AwareDatetime | None = None,
    pinned: bool = False,
    checked: bool | None = None,
    offset: int = Query(0, ge=0, le=1_000_000),
    limit: int = Query(12, ge=1, le=100),
    oldest: bool = False,
    user=Depends(current_user),
):
    if after and before and after >= before:
        raise HTTPException(400, "Ungültiger Zeitraum.")
    clauses = ["d.user_id=%s", "d.backup_disposition!='delete'"]
    args = [user["id"]]
    for condition, values, enabled in [
        ("s.device_id=%s", [device], device is not None),
        ("s.captured_at >= %s", [after], after is not None),
        ("s.captured_at < %s", [before], before is not None),
        ("s.pinned", [], pinned),
        ("s.checked_at IS NOT NULL" if checked else "s.checked_at IS NULL", [], checked is not None),
        ("position(lower(%s) in lower(d.name||' '||s.label||' '||s.snapshot_id||' '||s.captured_at::text))>0", [query], bool(query)),
    ]:
        if enabled:
            clauses.append(condition)
            args.extend(values)
    where = " AND ".join(clauses)
    order = "ASC" if oldest else "DESC"
    with connection() as db:
        total = db.execute(
            f"SELECT count(*) AS n FROM backup_snapshots s JOIN devices d ON d.id=s.device_id WHERE {where}",
            args,
        ).fetchone()["n"]
        rows = db.execute(
            f"""SELECT s.*,d.name AS device_name,d.revoked FROM backup_snapshots s
            JOIN devices d ON d.id=s.device_id WHERE {where}
            ORDER BY s.captured_at {order},s.device_id,s.snapshot_id LIMIT %s OFFSET %s""",
            [*args, limit, offset],
        ).fetchall()
    return {"items": rows, "total": total, "offset": offset, "limit": limit, "source": "device-reported"}


@router.post("/api/backups/{device}/snapshots/{snapshot}/mark")
def mark(device: UUID, snapshot: SnapshotID, body: Mark, user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            """UPDATE backup_snapshots s SET pinned=%s,label=%s FROM devices d
            WHERE s.device_id=%s AND s.snapshot_id=%s AND d.id=s.device_id AND d.user_id=%s
            AND d.backup_disposition!='delete' RETURNING s.*""",
            (body.pinned, body.label, device, snapshot, user["id"]),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Sicherungsstand nicht verfügbar.")
    return row


@router.get("/api/backups/overview")
def overview(user=Depends(current_user)):
    with connection() as db:
        rows = db.execute(
            """SELECT d.id,d.name,d.revoked,d.backup_target,d.backup_disposition,
            d.last_backup,d.last_check,d.last_restore,
            (SELECT count(*) FROM backup_snapshots s WHERE s.device_id=d.id) AS snapshot_count,
            (SELECT min(captured_at) FROM backup_snapshots s WHERE s.device_id=d.id) AS oldest,
            (SELECT max(captured_at) FROM backup_snapshots s WHERE s.device_id=d.id) AS newest,
            CASE WHEN t.kind!='rest' THEN
                (SELECT coalesce(sum(size),0) FROM storage_backup_objects b WHERE b.device_id=d.id)
                ELSE NULL END AS stored_bytes
            FROM devices d JOIN storage_targets t ON t.id=d.backup_target
            WHERE d.user_id=%s ORDER BY d.created,d.id""",
            (user["id"],),
        ).fetchall()
        months = db.execute(
            """SELECT to_char(s.captured_at AT TIME ZONE 'UTC','YYYY-MM') AS month,count(*) AS count
            FROM backup_snapshots s JOIN devices d ON d.id=s.device_id
            WHERE d.user_id=%s AND d.backup_disposition!='delete' GROUP BY 1 ORDER BY 1 DESC""",
            (user["id"],),
        ).fetchall()
        history = db.execute(
            """SELECT a.*,d.name AS device_name,t.name AS target_name FROM backup_activity a
            JOIN devices d ON d.id=a.device_id LEFT JOIN devices t ON t.id=a.target_device
            WHERE d.user_id=%s ORDER BY a.started DESC,a.run LIMIT 100""",
            (user["id"],),
        ).fetchall()
    return {"devices": rows, "months": months, "history": history,
            "quota_per_device": int(os.getenv("LUMEN_BACKUP_QUOTA_BYTES", str(100 * 1024**3))),
            "deletion_protected": True}
