"""Human-managed collection consent; model tools cannot expand this boundary."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from .auth import current_user
from .content import Collection, access, event, personal_owner
from .db import connection
from .devices import device_user, require
from .memory_lifecycle import lock

router = APIRouter(prefix="/api/knowledge-permissions")
bridge = APIRouter(prefix="/bridge/knowledge-context")


class Permission(Collection):
    allowed: bool | None
    edit_notes: bool = False
    revision: int = Field(ge=0)


def target(db, user, document_id):
    if document_id is None:
        return personal_owner(user)
    row = db.execute("SELECT data_owner FROM documents WHERE id=%s AND kind='note' AND NOT deleted", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Notiz nicht gefunden oder nicht mehr freigegeben.")
    return row["data_owner"]


@router.get("")
def listing(document_id: UUID | None = None, user=Depends(current_user)):
    with connection(user["id"]) as db:
        owner = target(db, user, document_id)
        return db.execute(
            "SELECT collection,allowed,edit_notes,revision,updated FROM knowledge_permissions WHERE data_owner=%s ORDER BY collection",
            (owner,),
        ).fetchall()


@router.put("")
def save(body: Permission, document_id: UUID | None = None, user=Depends(current_user)):
    if body.edit_notes and body.allowed is not True:
        raise HTTPException(422, "Automatische Änderungen benötigen eine ausdrückliche KI-Freigabe.")
    if user.get("task_id") or user.get("device_id"):
        raise HTTPException(403, "Freigaben nur in den persönlichen Einstellungen ändern.")
    with connection(user["id"]) as db:
        owner = target(db, user, document_id)
        access(user, owner, True)
        lock(db, owner)
        if db.execute("SELECT lumen_data_role(%s) AS role", (owner,)).fetchone()["role"] != "manager":
            raise HTTPException(403, "Nur die Verwaltung dieser Inhalte darf Sammlungen freigeben.")
        old = db.execute(
            "SELECT revision FROM knowledge_permissions WHERE data_owner=%s AND collection=%s",
            (owner, body.collection),
        ).fetchone()
        if (old["revision"] if old else 0) != body.revision:
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
        row = db.execute(
            """INSERT INTO knowledge_permissions(data_owner,collection,allowed,updated_by,edit_notes)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(data_owner,collection) DO UPDATE
            SET allowed=excluded.allowed,edit_notes=excluded.edit_notes,revision=knowledge_permissions.revision+1,updated_by=excluded.updated_by,updated=now()
            RETURNING collection,allowed,edit_notes,revision,updated""",
            (owner, body.collection, body.allowed, user["id"], body.edit_notes),
        ).fetchone()
        # Re-evaluate through the same trigger as web edits and incoming desktop notes.
        db.execute(
            "UPDATE documents SET revision=revision+1,updated=now() WHERE data_owner=%s AND kind='note' AND NOT deleted AND ai_override IS NULL AND (collection=%s OR starts_with(collection,%s))",
            (owner, body.collection, body.collection + "/"),
        )
        event(
            db,
            owner,
            "knowledge.permission_changed",
            {"collection": body.collection, "allowed": body.allowed, "revision": row["revision"]},
        )
        from .memory_retrieval import revoke

        revoke(owner)
    return row


@bridge.get("")
def context(
    q: str = Query(min_length=1, max_length=200), user=Depends(device_user)
):
    require(user, "notes")
    require(user, "memory")
    from .memory_retrieval import notes

    with connection(user["id"]) as db:
        rows = notes(db, q, limit=4)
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
            )
            for r in rows
        ]


class Reference(BaseModel):
    id: UUID
    revision: int = Field(ge=1)


class References(BaseModel):
    notes: list[Reference] = Field(max_length=4)


@bridge.post("/validate")
def validate(body: References, user=Depends(device_user)):
    require(user, "notes")
    require(user, "memory")
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT id,revision FROM documents WHERE kind='note' AND NOT deleted AND ai_allowed AND id=ANY(%s)",
            ([n.id for n in body.notes],),
        ).fetchall()
    return {
        "valid": sorted((str(r["id"]), r["revision"]) for r in rows)
        == sorted((str(n.id), n.revision) for n in body.notes)
    }
