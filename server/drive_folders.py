"""Bounded folder mutations shared by the web app and paired Drive clients."""

from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from psycopg.errors import UniqueViolation
from .auth import current_user
from .content import access, event
from .db import connection
from .files import FolderName, CreateFolder, mobile_folder_access
from .drive_sharing import write_access

router = APIRouter(prefix="/api/file-folders")


class EditFolder(FolderName):
    revision: int = Field(ge=1)
    parent_id: UUID | None = None
    trashed: bool = False


def tree(db, workspace):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(workspace),))
    # Validate the complete existing ancestry without returning private ancestors to the caller.
    with db.transaction(force_rollback=True):
        db.execute("RESET ROLE")
        rows = db.execute("SELECT * FROM file_folders WHERE workspace_id=%s LIMIT 10001", (workspace,)).fetchall()
    if len(rows) > 10000:
        raise HTTPException(413, "Maximal 10000 Drive-Ordner pro Bereich.")
    return {r["id"]: r for r in rows}


def parent(rows, identity, target):
    seen = {identity}
    for _ in range(32):
        if target is None:
            return
        if target in seen:
            raise HTTPException(409, "Ordner dürfen keinen Kreis bilden.")
        seen.add(target)
        row = rows.get(target)
        if not row or row["trashed"]:
            raise HTTPException(409, "Zielordner ist nicht verfügbar.")
        target = row["parent_id"]
    raise HTTPException(413, "Maximal 32 Ordnerebenen.")


def create(body: CreateFolder, workspace, user):
    identity = body.id or uuid4()
    try:
        with connection(user["id"]) as db:
            rows = tree(db, workspace)
            mobile_folder_access(db, user, workspace, body.parent_id)
            write_access(db,workspace,folder=body.parent_id)
            parent(rows, identity, body.parent_id)
            if identity in rows:
                old = db.execute("SELECT * FROM file_folders WHERE id=%s",(identity,)).fetchone()
                if not old:
                    raise HTTPException(409,"Ordnerkennung nicht verfügbar.")
                if old["name"] == body.name and old["parent_id"] == body.parent_id and not old["trashed"]:
                    return old
                raise HTTPException(409, "Ordnerkennung bereits anders verwendet.")
            if len(rows) >= 10000:
                raise HTTPException(413, "Maximal 10000 Drive-Ordner pro Bereich.")
            row = db.execute(
                "INSERT INTO file_folders(id,workspace_id,name,parent_id) VALUES(%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *",
                (identity, workspace, body.name, body.parent_id),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Ordnerkennung nicht verfügbar.")
            event(db, workspace, "folder.created", {"id": str(identity)})
            return row
    except UniqueViolation:
        raise HTTPException(409, "Ein Ordner mit diesem Namen ist bereits vorhanden.") from None


@router.patch("/{identity}")
def edit(identity: UUID, body: EditFolder, user=Depends(current_user)):
    with connection(user["id"]) as db:
        old = db.execute("SELECT * FROM file_folders WHERE id=%s", (identity,)).fetchone()
    if not old:
        raise HTTPException(404, "Ordner nicht gefunden.")
    workspace = old["workspace_id"]
    with connection(user["id"]) as db:
        write_access(db,workspace,folder=identity)
    try:
        with connection(user["id"]) as db:
            rows = tree(db, workspace)
            mobile_folder_access(db, user, workspace, identity)
            mobile_folder_access(db, user, workspace, body.parent_id)
            write_access(db,workspace,folder=identity)
            old = db.execute("SELECT * FROM file_folders WHERE id=%s FOR UPDATE",(identity,)).fetchone()
            if not old:
                raise HTTPException(404, "Ordner nicht gefunden.")
            same = (old["name"], old["parent_id"], old["trashed"]) == (
                body.name,
                body.parent_id,
                body.trashed,
            )
            if same:
                return old
            if old["revision"] != body.revision:
                raise HTTPException(409, "Ordner inzwischen geändert.")
            if old["parent_id"]!=body.parent_id:
                write_access(db,workspace,folder=body.parent_id)
            parent(rows, identity, body.parent_id)
            # Moving an ancestor must also keep every descendant within the depth limit.
            candidate = {**rows, identity: {**old, "parent_id": body.parent_id}}
            for row in rows.values():
                if not row["trashed"]:
                    parent(
                        candidate, row["id"], row["parent_id"] if row["id"] != identity else body.parent_id
                    )
            if body.trashed and (
                any(r["parent_id"] == identity and not r["trashed"] for r in rows.values())
                or db.execute(
                    "SELECT 1 FROM files WHERE folder_id=%s AND current AND NOT trashed AND purpose='user'",
                    (identity,),
                ).fetchone()
            ):
                raise HTTPException(
                    409, "Ordner ist nicht leer. Inhalte zuerst verschieben oder in den Papierkorb legen."
                )
            row = db.execute(
                "UPDATE file_folders SET name=%s,parent_id=%s,trashed=%s,revision=revision+1 WHERE id=%s RETURNING *",
                (body.name, body.parent_id, body.trashed, identity),
            ).fetchone()
            event(db, workspace, "folder.changed", {"id": str(identity)})
            return row
    except UniqueViolation:
        raise HTTPException(409, "Ein Ordner mit diesem Namen ist bereits vorhanden.") from None
