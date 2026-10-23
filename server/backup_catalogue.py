"""Owner-scoped backup metadata. Device keys, file paths and file contents never enter this catalogue."""

from datetime import datetime, timedelta, timezone
import asyncio
import json
import os
import re
from threading import BoundedSemaphore
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator
import httpx

from .auth import current_user
from .db import connection
from .devices import device_user, require

router = APIRouter()
USAGE_SLOTS = BoundedSemaphore(2)
SnapshotID = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Count = Annotated[int, Field(ge=0, le=2**63 - 1, strict=True)]


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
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
    model_config = ConfigDict(extra="forbid")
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
        store_catalogue(db, user["id"], user["device_id"], user["device_id"], body)
    return {"ok": True, "reported": len(body.snapshots), "source": "device-reported"}


def store_catalogue(db, owner, source, reporter, body):
    device = db.execute(
        "SELECT backup_disposition FROM devices WHERE id=%s AND user_id=%s FOR SHARE",
        (source, owner),
    ).fetchone()
    if not device or device["backup_disposition"] == "delete":
        raise HTTPException(409, "Sicherungszugriff beendet.")
    for item in body.snapshots:
        db.execute(
            """INSERT INTO backup_snapshots(device_id,snapshot_id,captured_at,logical_bytes,files,reported_by)
            VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(device_id,snapshot_id) DO UPDATE
            SET logical_bytes=coalesce(excluded.logical_bytes,backup_snapshots.logical_bytes),
                files=coalesce(excluded.files,backup_snapshots.files),reported_by=excluded.reported_by""",
            (source, item.snapshot_id, item.captured_at, item.logical_bytes, item.files, reporter),
        )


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
            f"""SELECT s.*,d.name AS device_name,d.revoked,r.name AS reporter_name FROM backup_snapshots s
            JOIN devices d ON d.id=s.device_id LEFT JOIN devices r ON r.id=s.reported_by AND r.user_id=d.user_id WHERE {where}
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
            """SELECT d.id,d.name,d.kind,d.revoked,d.backup_target,d.backup_disposition,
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
            """SELECT a.*,d.name AS device_name,t.name AS target_name,
            (a.state='running' AND a.updated<now()-interval '15 minutes') AS reporting_stale FROM backup_activity a
            JOIN devices d ON d.id=a.device_id LEFT JOIN devices t ON t.id=a.target_device AND t.user_id=d.user_id
            WHERE d.user_id=%s ORDER BY a.started DESC,a.run LIMIT 100""",
            (user["id"],),
        ).fetchall()
    return {"devices": rows, "months": months, "history": history,
            "quota_per_device": int(os.getenv("LUMEN_BACKUP_QUOTA_BYTES", str(100 * 1024**3))),
            "deletion_protected": True}


@router.get("/api/backups/{device}/usage")
async def usage(device: UUID, user=Depends(current_user)):
    with connection() as db:
        row = db.execute(
            """SELECT d.id,t.kind FROM devices d JOIN storage_targets t ON t.id=d.backup_target
            WHERE d.id=%s AND d.user_id=%s""", (device, user["id"]),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Gerät nicht verfügbar.")
        if row["kind"] != "rest":
            size = db.execute("SELECT coalesce(sum(size),0) AS n FROM storage_backup_objects WHERE device_id=%s", (device,)).fetchone()["n"]
            return {"device_id": device, "stored_bytes": size, "source": "object-catalogue"}
    base = os.getenv("LUMEN_REST_URL", "http://127.0.0.1:18673").rstrip("/")
    prefix = f"/{user['id']}/{device}/"
    if not USAGE_SLOTS.acquire(blocking=False):
        raise HTTPException(503, "Speichererfassung ist gerade belegt. Bitte erneut versuchen.")
    try:
        async with asyncio.timeout(20), httpx.AsyncClient(base_url=base, timeout=10) as client:
            config = await client.head(prefix + "config")
            if config.status_code == 404:
                return {"device_id": device, "stored_bytes": 0, "source": "rest-server"}
            config.raise_for_status()
            total = int(config.headers.get("content-length", ""))
            if total < 0 or total > 1024**2:
                raise ValueError()
            for kind in ("data", "index", "keys", "locks", "snapshots"):
                async with client.stream("GET", prefix + kind + "/", headers={"Accept": "application/vnd.x.restic.rest.v2"}) as response:
                    response.raise_for_status()
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(content) + len(chunk) > 8 * 1024**2:
                            raise ValueError()
                        content.extend(chunk)
                entries = json.loads(content)
                if not isinstance(entries, list) or len(entries) > 100_000:
                    raise ValueError()
                for item in entries:
                    if not isinstance(item, dict) or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("name", ""))):
                        raise ValueError()
                    size = item.get("size")
                    if type(size) is not int or not 0 <= size <= 2**63 - 1:
                        raise ValueError()
                    total += size
    except (httpx.HTTPError, TimeoutError, ValueError, TypeError):
        raise HTTPException(503, "Speicherbelegung momentan nicht vollständig ermittelbar.") from None
    finally:
        USAGE_SLOTS.release()
    return {"device_id": device, "stored_bytes": total, "source": "rest-server"}


@router.get("/api/backups/{device}/retention-preview")
def retention_preview(
    device: UUID,
    days: int = Query(30, ge=1, le=365),
    weeks: int = Query(12, ge=0, le=156),
    months: int = Query(12, ge=0, le=120),
    user=Depends(current_user),
):
    with connection() as db:
        if not db.execute("SELECT 1 FROM devices WHERE id=%s AND user_id=%s AND backup_disposition!='delete'", (device, user["id"])).fetchone():
            raise HTTPException(404, "Gerät nicht verfügbar.")
        rows = db.execute(
            """WITH ranked AS (
            SELECT s.*,
              row_number() OVER(ORDER BY captured_at DESC,snapshot_id) AS newest,
              row_number() OVER(PARTITION BY date_trunc('day',captured_at AT TIME ZONE 'UTC') ORDER BY captured_at DESC,snapshot_id) AS day_rank,
              row_number() OVER(PARTITION BY date_trunc('week',captured_at AT TIME ZONE 'UTC') ORDER BY captured_at DESC,snapshot_id) AS week_rank,
              row_number() OVER(PARTITION BY date_trunc('month',captured_at AT TIME ZONE 'UTC') ORDER BY captured_at DESC,snapshot_id) AS month_rank
            FROM backup_snapshots s WHERE device_id=%s), planned AS (
            SELECT *, (pinned OR newest=1
              OR day_rank=1 AND captured_at>=now()-make_interval(days=>%s)
              OR week_rank=1 AND captured_at>=now()-make_interval(weeks=>%s)
              OR month_rank=1 AND captured_at>=now()-make_interval(months=>%s)) AS keep
            FROM ranked)
            SELECT count(*) AS total,count(*) FILTER(WHERE keep) AS kept,
              count(*) FILTER(WHERE pinned) AS pinned,
              (SELECT coalesce(jsonb_agg(row),'[]'::jsonb) FROM
                (SELECT snapshot_id,captured_at,label FROM planned WHERE NOT keep ORDER BY captured_at DESC,snapshot_id LIMIT 20) row) AS candidates
            FROM planned""", (device, days, weeks, months),
        ).fetchone()
    return {**rows, "removed": rows["total"] - rows["kept"], "deletion_protected": True,
            "reclaimable_bytes": None, "read_only": True}
