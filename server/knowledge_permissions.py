"""Human-managed collection consent; model tools cannot expand this boundary."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from .auth import current_user
from .content import Collection, access, event
from .db import connection
from .devices import device_user, require
from .memory_lifecycle import lock

router = APIRouter(prefix="/api/knowledge-permissions")
bridge = APIRouter(prefix="/bridge/knowledge-context")


class Permission(Collection):
    allowed: bool | None
    edit_notes: bool = False
    revision: int = Field(ge=0)


@router.get("")
def listing(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT collection,allowed,edit_notes,revision,updated FROM knowledge_permissions WHERE workspace_id=%s ORDER BY collection",
            (workspace,),
        ).fetchall()


@router.put("")
def save(body: Permission, workspace: UUID, user=Depends(current_user)):
    access(user, workspace, True)
    if body.edit_notes and body.allowed is not True:
        raise HTTPException(422, "Automatische Änderungen benötigen eine ausdrückliche KI-Freigabe.")
    if user.get("task_id") or user.get("device_id"):
        raise HTTPException(403, "Freigaben nur in den persönlichen Einstellungen ändern.")
    with connection(user["id"]) as db:
        lock(db, workspace)
        if db.execute("SELECT lumen_role(%s) AS role", (workspace,)).fetchone()["role"] != "manager":
            raise HTTPException(403, "Nur die Arbeitsraumverwaltung darf Sammlungen freigeben.")
        old = db.execute(
            "SELECT revision FROM knowledge_permissions WHERE workspace_id=%s AND collection=%s",
            (workspace, body.collection),
        ).fetchone()
        if (old["revision"] if old else 0) != body.revision:
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
        row = db.execute(
            """INSERT INTO knowledge_permissions(workspace_id,collection,allowed,updated_by,edit_notes)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(workspace_id,collection) DO UPDATE
            SET allowed=excluded.allowed,edit_notes=excluded.edit_notes,revision=knowledge_permissions.revision+1,updated_by=excluded.updated_by,updated=now()
            RETURNING collection,allowed,edit_notes,revision,updated""",
            (workspace, body.collection, body.allowed, user["id"], body.edit_notes),
        ).fetchone()
        # Re-evaluate through the same trigger as web edits and incoming desktop notes.
        db.execute(
            "UPDATE documents SET revision=revision+1,updated=now() WHERE workspace_id=%s AND kind='note' AND NOT deleted AND ai_override IS NULL AND (collection=%s OR starts_with(collection,%s))",
            (workspace, body.collection, body.collection + "/"),
        )
        event(
            db,
            workspace,
            "knowledge.permission_changed",
            {"collection": body.collection, "allowed": body.allowed, "revision": row["revision"]},
        )
        from .memory_retrieval import revoke

        revoke(workspace)
    return row


@bridge.get("")
def context(
    workspace: UUID | None = None, q: str = Query(min_length=1, max_length=200), user=Depends(device_user)
):
    require(user, "notes")
    require(user, "memory")
    workspace = workspace or user["workspace_id"]
    access(user, workspace)
    from .memory_retrieval import notes

    with connection(user["id"]) as db:
        rows = notes(db, workspace, q, limit=4)
        paths = {
            str(r["id"]): r["note_path"]
            for r in db.execute(
                "SELECT id,note_path FROM documents WHERE id=ANY(%s)", ([r["id"] for r in rows],)
            ).fetchall()
        }
        return [
            dict(
                id=str(r["id"]),
                path=paths[str(r["id"])],
                title=r["title"],
                text=r.get("excerpt", r["body"])[:1800],
                revision=r["revision"],
                workspace=str(workspace),
            )
            for r in rows
        ]


class Reference(BaseModel):
    id: UUID
    revision: int = Field(ge=1)


class References(BaseModel):
    notes: list[Reference] = Field(max_length=4)


@bridge.post("/validate")
def validate(body: References, workspace: UUID | None = None, user=Depends(device_user)):
    require(user, "notes")
    require(user, "memory")
    workspace = workspace or user["workspace_id"]
    access(user, workspace)
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT id,revision FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND ai_allowed AND id=ANY(%s)",
            (workspace, [n.id for n in body.notes]),
        ).fetchall()
    return {
        "valid": sorted((str(r["id"]), r["revision"]) for r in rows)
        == sorted((str(n.id), n.revision) for n in body.notes)
    }
