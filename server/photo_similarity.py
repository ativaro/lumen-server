"""Local visual comparison hints, with explicit preparation through photo tasks."""

from uuid import UUID
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from .auth import current_user
from .content import access
from .db import connection
from .photos import ELIGIBLE, PROJECTION, original

router = APIRouter(prefix="/api/photos")
ATTEMPTED = "EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND starts_with(t.idempotency_key,'photo-compare-v1:'))"
MISSING = "coalesce(p.metadata->>'comparison_version','')!='1'"


@router.get("/comparisons")
def status(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT count(*) AS total,count(*) FILTER(WHERE "
            + MISSING
            + ") AS missing,count(*) FILTER(WHERE "
            + MISSING
            + " AND "
            + ATTEMPTED
            + ") AS attempted "
            "FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE f.workspace_id=%s AND " + ELIGIBLE,
            (workspace,),
        ).fetchone()


class Prepare(BaseModel):
    request_id: UUID


@router.post("/comparisons")
def prepare(body: Prepare, workspace: UUID, user=Depends(current_user)):
    from .jobs import NewTask, submit

    access(user, workspace, True)
    prefix = f"photo-compare-v1:{body.request_id}:{workspace}:"
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-space:" + str(workspace),))
        replay = db.execute(
            "SELECT * FROM tasks WHERE actor_id=%s AND idempotency_key LIKE %s ORDER BY created,id",
            (user["id"], prefix + "%"),
        ).fetchall()
        if replay:
            return replay
        rows = db.execute(
            "SELECT f.id,f.name FROM files f LEFT JOIN photos p ON p.file_id=f.id WHERE f.workspace_id=%s AND "
            + ELIGIBLE
            + " AND "
            + MISSING
            + " AND NOT "
            + ATTEMPTED
            + " AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id AND t.kind='photo_process' AND t.state IN ('queued','running','paused','pause_requested')) ORDER BY f.created DESC,f.id DESC LIMIT 10",
            (workspace,),
        ).fetchall()
        return [
            submit(
                NewTask(
                    workspace_id=workspace,
                    kind="photo_process",
                    media_file=row["id"],
                    prompt="Fotovergleich vorbereiten: " + row["name"],
                    idempotency_key=prefix + str(row["id"]),
                ),
                user,
                transaction=db,
            )
            for row in rows
        ]


@router.get("/{identity}/similar")
def similar(identity: UUID, user=Depends(current_user)):
    source = original(identity, user)
    with connection(user["id"]) as db:
        meta = db.execute("SELECT * FROM photos WHERE file_id=%s", (identity,)).fetchone()
        import re

        value = meta["metadata"].get("comparison_hash", "") if meta else ""
        prepared = bool(meta and meta["metadata"].get("comparison_version") == 1)
        if not isinstance(value, str) or not re.fullmatch("[01]{128}", value):
            return {"prepared": prepared, "comparable": False, "items": [], "more": False}
        distance = "bit_count((CASE WHEN p.metadata->>'comparison_hash' ~ '^[01]{128}$' THEN (p.metadata->>'comparison_hash')::bit(128) END) # %s::bit(128))"
        rows = db.execute(
            PROJECTION.replace("SELECT f.id", "SELECT " + distance + " AS difference,f.id", 1)
            + " WHERE f.workspace_id=%s AND "
            + ELIGIBLE
            + " AND f.id!=%s AND f.sha256!=%s"
            " AND p.metadata->>'comparison_version'='1' AND p.width::numeric/p.height BETWEEN %s AND %s AND "
            + distance
            + "<=10 ORDER BY difference,f.created DESC,f.id DESC LIMIT 31",
            (
                value,
                source["workspace_id"],
                identity,
                source["sha256"],
                meta["width"] / meta["height"] * 0.9,
                meta["width"] / meta["height"] * 1.1,
                value,
            ),
        ).fetchall()
    return {"prepared": True, "comparable": True, "items": rows[:30], "more": len(rows) > 30}
