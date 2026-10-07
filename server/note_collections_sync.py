"""Empty notebook folders share the existing collection table and notes grant."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from .content import Collection, access
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/bridge/note-collections")


def lock(db, workspace):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("collections:" + str(workspace),))


def names(db, workspace):
    return [
        r["name"]
        for r in db.execute(
            "SELECT name FROM note_collections WHERE workspace_id=%s ORDER BY name", (workspace,)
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
def listing(workspace: UUID | None = None, user=Depends(device_user)):
    require(user, "notes")
    workspace = workspace or user["workspace_id"]
    access(user, workspace)
    with connection(user["id"]) as db:
        return {"names": names(db, workspace)}


@router.post("")
def reconcile(body: Folders, workspace: UUID | None = None, user=Depends(device_user)):
    require(user, "notes")
    workspace = workspace or user["workspace_id"]
    access(user, workspace, True)
    with connection(user["id"]) as db:
        lock(db, workspace)
        current = names(db, workspace)
        if current == body.after:
            return {"applied": True, "names": current}
        if current != body.before:
            return {"applied": False, "names": current}
        for name in set(current) - set(body.after):
            if db.execute(
                "SELECT 1 FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND (collection=%s OR starts_with(collection,%s))",
                (workspace, name, name + "/"),
            ).fetchone():
                raise HTTPException(409, "Die Sammlung enthält noch Notizen. Erneut abgleichen.")
            db.execute("DELETE FROM note_collections WHERE workspace_id=%s AND name=%s", (workspace, name))
        for name in set(body.after) - set(current):
            db.execute("INSERT INTO note_collections VALUES(%s,%s) ON CONFLICT DO NOTHING", (workspace, name))
        return {"applied": True, "names": body.after}
