"""Per-user memory consent. Replication never changes these preferences."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .db import connection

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
        return load(db)


@router.put("/preferences")
def update(body: Preferences, user=Depends(current_user)):
    with connection(user["id"]) as db:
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
        row = db.execute(
            "SELECT memory_learning AS state FROM tasks WHERE actor_id=%s AND memory_learning!='' ORDER BY updated DESC LIMIT 1",
            (user["id"],),
        ).fetchone()
    return row or dict(state="idle")
