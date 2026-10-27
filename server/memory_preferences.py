"""Per-user memory consent. Replication never changes these preferences."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .db import connection
from uuid import UUID
from .mobile_devices import lock as lock_mobile

router = APIRouter(prefix="/api/memory")


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    learn: bool
    solutions: bool
    automatic: bool
    revision: int = Field(ge=0)


def load(db):
    row = db.execute(
        "SELECT enabled,learn,solutions,automatic,revision FROM memory_preferences WHERE user_id=lumen_uid()"
    ).fetchone()
    if row:
        return row
    # Preserve existing explicit per-document approvals; new accounts start disabled.
    enabled = db.execute(
        "SELECT EXISTS(SELECT 1 FROM documents WHERE kind='memory' AND confirmed AND NOT deleted) AS enabled"
    ).fetchone()["enabled"]
    return dict(enabled=enabled, learn=False, solutions=True, automatic=False, revision=0)


@router.get("/preferences")
def read(user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock_mobile(db, user, 'memory_sync')
        return load(db)


@router.put("/preferences")
def update(body: Preferences, user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock_mobile(db, user, 'memory_sync')
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("memory-preferences:" + str(user["id"]),)
        )
        if load(db)["revision"] != body.revision:
            raise HTTPException(409, "Gedächtniseinstellungen wurden geändert. Neu laden.")
        db.execute(
            "INSERT INTO memory_preferences(user_id,enabled,learn,solutions,automatic) VALUES(%s,%s,%s,%s,%s) "
            "ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled,learn=excluded.learn,solutions=excluded.solutions,"
            "automatic=excluded.automatic,revision=memory_preferences.revision+1",
            (user["id"], body.enabled, body.learn, body.solutions, body.automatic),
        )
        return load(db)


@router.get("/learning-status")
def learning_status(user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock_mobile(db, user, 'memory_sync')
        row = db.execute(
            "SELECT id AS task_id,coalesce(nullif(memory_learning,''),CASE WHEN state IN ('queued','completed') THEN 'queued' ELSE 'skipped' END) AS state,updated FROM tasks WHERE actor_id=%s AND (memory_learning!='' OR kind='memory_learning') ORDER BY updated DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
        if row:
            row.update(db.execute(
                "SELECT count(*) FILTER (WHERE state='applied') AS saved,"
                "count(*) FILTER (WHERE state='pending' AND expires>now()) AS pending "
                "FROM proposals WHERE task_id=%s AND memory_meta->>'automatic'='true'",
                (row["task_id"],),
            ).fetchone())
    return row or dict(state="idle", saved=0, pending=0)


@router.get("/review")
def review(include_items: bool = True, user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock_mobile(db, user, 'memory_sync')
        counts = db.execute(
            "SELECT count(*) FILTER (WHERE confirmed) AS available,"
            "count(*) FILTER (WHERE NOT confirmed AND lumen_data_role(data_owner) IN ('manager','editor')) AS pending FROM documents "
            "WHERE kind='memory' AND NOT deleted",
        ).fetchone()
        rows = db.execute(
            "SELECT id,title,body,revision,memory_meta FROM documents WHERE lumen_data_role(data_owner) IN ('manager','editor') "
            "AND kind='memory' AND NOT deleted AND NOT confirmed ORDER BY updated DESC,id LIMIT 100",
        ).fetchall() if include_items else []
        return dict(counts, items=rows, enabled=load(db)["enabled"])



class MemoryRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(ge=1, strict=True)


class Permissions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[MemoryRevision] = Field(min_length=1, max_length=100)
    confirmed: bool = Field(strict=True)


@router.post("/permissions")
def permissions(body: Permissions, user=Depends(current_user)):
    from .content import event
    from .memory_lifecycle import lock

    if len({item.id for item in body.items}) != len(body.items):
        raise HTTPException(422, "Erinnerung mehrfach ausgewählt.")
    with connection(user["id"]) as db:
        lock_mobile(db, user, 'memory_sync')
        targets = db.execute(
            "SELECT id,data_owner FROM documents WHERE id=ANY(%s::uuid[]) AND kind='memory' AND NOT deleted AND lumen_data_role(data_owner) IN ('manager','editor')",
            ([item.id for item in body.items],),
        ).fetchall()
        if len(targets) != len(body.items):
            raise HTTPException(409, "Erinnerungen geändert oder nicht zum Bearbeiten freigegeben; nichts übernommen.")
        for boundary in sorted({str(row["data_owner"]) for row in targets}):
            lock(db, boundary)
        destinations = {row["id"]: row["data_owner"] for row in targets}
        for item in body.items:
            owner = destinations[item.id]
            row = db.execute(
                "UPDATE documents SET confirmed=%s,revision=revision+1,updated=now() "
                "WHERE id=%s AND data_owner=%s AND kind='memory' AND NOT deleted "
                "AND revision=%s RETURNING revision",
                (body.confirmed, item.id, owner, item.revision),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Erinnerungen inzwischen geändert. Neu laden und erneut prüfen; nichts übernommen.")
            event(db, owner, "document.changed",
                  dict(id=str(item.id), kind="memory", revision=row["revision"]))
    return dict(changed=len(body.items))
