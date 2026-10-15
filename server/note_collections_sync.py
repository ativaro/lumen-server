"""Empty notebook folders share the existing collection table and notes grant."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from .content import Collection, access, personal_storage
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/bridge/note-collections")


def lock(db, workspace):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("collections:" + str(workspace),))


def names(db):
    return [
        r["name"]
        for r in db.execute(
            "SELECT DISTINCT name FROM note_collections ORDER BY name"
        ).fetchall()
    ]


class Folders(BaseModel):
    before: list[str] = Field(max_length=5000)
    after: list[str] = Field(max_length=5000)

    @field_validator("before", "after")
    @classmethod
    def valid(cls, values):
        for name in values:
            Collection(collection=name)
        return sorted(set(values))


@router.get("")
def listing(request: Request, user=Depends(device_user)):
    require(user, "notes")
    from .sync_migration import reject_scope
    reject_scope(request)
    with connection(user["id"]) as db:
        return {"names": names(db)}


@router.post("")
def reconcile(body: Folders, request: Request, user=Depends(device_user)):
    require(user, "notes")
    from .sync_migration import reject_scope
    reject_scope(request)
    with connection(user["id"]) as db:
        targets = [r["id"] for r in db.execute("SELECT id FROM workspaces ORDER BY id").fetchall()]
        for target in targets:
            lock(db, target)
        current = names(db)
        if current == body.after:
            return {"applied": True, "names": current}
        if current != body.before:
            return {"applied": False, "names": current}
        for name in set(current) - set(body.after):
            owners = db.execute("SELECT workspace_id FROM note_collections WHERE name=%s", (name,)).fetchall()
            if len(owners) != 1:
                raise HTTPException(409, "Mehrere bestehende Sammlungen tragen diesen Namen. Bitte einzeln in Lumen Notes prüfen.")
            target = owners[0]["workspace_id"]
            access(user, target, True)
            if db.execute(
                "SELECT 1 FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND (collection=%s OR starts_with(collection,%s))",
                (target, name, name + "/"),
            ).fetchone():
                raise HTTPException(409, "Die Sammlung enthält noch Notizen. Erneut abgleichen.")
            db.execute("DELETE FROM note_collections WHERE workspace_id=%s AND name=%s", (target, name))
        added = set(body.after) - set(current)
        target = personal_storage(user) if added else None
        for name in added:
            db.execute("INSERT INTO note_collections VALUES(%s,%s) ON CONFLICT DO NOTHING", (target, name))
        return {"applied": True, "names": body.after}
