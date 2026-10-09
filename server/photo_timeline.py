"""Calendar views use recorded local capture dates, never invented import anniversaries."""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, HTTPException, Query
from .auth import current_user
from .content import access
from .db import connection
from .photos import CAPTURE_DAY, ELIGIBLE

router = APIRouter(prefix="/api/photos/timeline")


@router.get("")
def timeline(
    workspace: UUID,
    timezone: str = Query("UTC", max_length=100),
    after: int = Query(10000, ge=1, le=10000),
    user=Depends(current_user),
):
    access(user, workspace)
    try:
        today = datetime.now(ZoneInfo(timezone)).date()
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, "Unbekannte Zeitzone.") from None
    base = (
        "SELECT f.id,"
        + CAPTURE_DAY
        + " AS day FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE f.workspace_id=%s AND "
        + ELIGIBLE
    )
    with connection(user["id"]) as db:
        years = db.execute(
            "WITH dated AS ("
            + base
            + ") SELECT extract(year FROM day)::int AS year,count(*) AS count,(array_agg(id ORDER BY day DESC,id))[1] AS cover_id FROM dated WHERE day IS NOT NULL AND extract(year FROM day)<%s GROUP BY year ORDER BY year DESC LIMIT 41",
            (workspace, after),
        ).fetchall()
        unknown = db.execute(
            "WITH dated AS (" + base + ") SELECT count(*) AS count FROM dated WHERE day IS NULL", (workspace,)
        ).fetchone()["count"]
        memory = db.execute(
            "WITH dated AS ("
            + base
            + ") SELECT count(*) AS count,(array_agg(id ORDER BY day DESC,id))[1] AS cover_id FROM dated WHERE to_char(day,'MM-DD')=to_char(%s::date,'MM-DD') AND extract(year FROM day)<%s",
            (workspace, today, today.year),
        ).fetchone()
    return {
        "today": today,
        "timezone": timezone,
        "years": years[:40],
        "next_cursor": years[39]["year"] if len(years) > 40 else None,
        "undated": unknown,
        "memory": memory,
    }
