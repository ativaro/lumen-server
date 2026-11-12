"""Bounded folder mutations shared by the web app and paired Drive clients."""

from uuid import uuid4
from fastapi import HTTPException
from psycopg.errors import UniqueViolation
from .content import event
from .db import connection
from .files import CreateFolder, mobile_folder_access
from .drive_sharing import write_access


def tree(db, owner):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
    # Validate the complete existing ancestry without returning private ancestors to the caller.
    with db.transaction(force_rollback=True):
        db.execute("RESET ROLE")
        rows = db.execute("SELECT * FROM file_folders WHERE data_owner=%s LIMIT 10001", (owner,)).fetchall()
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


def create(body: CreateFolder, owner, user):
    identity = body.id or uuid4()
    try:
        with connection(user["id"]) as db:
            rows = tree(db, owner)
            mobile_folder_access(db, user, owner, body.parent_id)
            write_access(db,owner,folder=body.parent_id)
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
                "INSERT INTO file_folders(id,data_owner,name,parent_id) VALUES(%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *",
                (identity, owner, body.name, body.parent_id),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Ordnerkennung nicht verfügbar.")
            event(db, owner, "folder.created", {"id": str(identity)})
            return row
    except UniqueViolation:
        raise HTTPException(409, "Ein Ordner mit diesem Namen ist bereits vorhanden.") from None
