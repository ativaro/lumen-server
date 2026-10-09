"""Atomic, revision-bound organization and exact duplicate comparison."""

from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from psycopg.errors import UniqueViolation
from .auth import current_user
from .content import access, event
from .db import connection
from .files import check_folder
from .photos import CATALOG, ELIGIBLE, SERIES, get_album

router = APIRouter(prefix="/api/photos")


@router.get("/duplicates")
def duplicates(
    workspace: UUID,
    after: str = Query("", max_length=64, pattern=r"^[a-f0-9]{0,64}$"),
    user=Depends(current_user),
):
    access(user, workspace)
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT f.sha256,count(*) AS count,min(f.size) AS size FROM files f WHERE f.workspace_id=%s AND "
            + ELIGIBLE
            + " AND f.sha256>%s GROUP BY f.sha256 HAVING count(*)>1 ORDER BY f.sha256 LIMIT 41",
            (workspace, after),
        ).fetchall()
    return {"items": rows[:40], "next_cursor": rows[39]["sha256"] if len(rows) > 40 else None}


@router.get("/series")
def series(
    workspace: UUID,
    after: str = Query("", max_length=32, pattern=r"^[a-f0-9]{0,32}$"),
    user=Depends(current_user),
):
    access(user, workspace)
    with connection(user["id"]) as db:
        rows = db.execute(
            "WITH candidates AS (SELECT "
            + SERIES
            + " AS id,f.size,p.metadata->>'captured_local' AS captured_local"
            " FROM files f JOIN photos p ON p.file_id=f.id WHERE f.workspace_id=%s AND " + ELIGIBLE + ") "
            "SELECT id,count(*) AS count,sum(size) AS size,min(captured_local) AS captured_local FROM candidates "
            "WHERE id>%s GROUP BY id HAVING count(*)>1 ORDER BY id LIMIT 41",
            (workspace, after),
        ).fetchall()
    return {"items": rows[:40], "next_cursor": rows[39]["id"] if len(rows) > 40 else None}


class Selected(BaseModel):
    id: UUID
    revision: int = Field(ge=1)


class Organize(BaseModel):
    workspace_id: UUID
    files: list[Selected] = Field(min_length=1, max_length=100)
    action: Literal["trash", "restore", "album-add", "album-remove"]
    album_id: UUID | None = None


@router.post("/organize")
def organize(body: Organize, user=Depends(current_user)):
    access(user, body.workspace_id, True)
    chosen = {f.id: f.revision for f in body.files}
    if len(chosen) != len(body.files) or body.action.startswith("album-") != bool(body.album_id):
        raise HTTPException(422, "Ungültige Fotoauswahl oder Albumangabe.")
    try:
        with connection(user["id"]) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(body.workspace_id),))
            if body.album_id:
                get_album(db, body.album_id, body.workspace_id, write=True)
            rows = db.execute(
                "SELECT f.id,f.family,f.revision,f.trashed,f.folder_id FROM files f WHERE f.workspace_id=%s AND f.id=ANY(%s) AND "
                + CATALOG
                + " ORDER BY f.id FOR UPDATE",
                (body.workspace_id, list(chosen)),
            ).fetchall()
            if len(rows) != len(chosen) or any(chosen[r["id"]] != r["revision"] for r in rows):
                raise HTTPException(
                    409, "Ein ausgewähltes Foto wurde geändert oder entfernt. Bitte neu laden."
                )
            if body.album_id:
                if any(r["trashed"] for r in rows):
                    raise HTTPException(409, "Fotos im Papierkorb zuerst wiederherstellen.")
                count = 0
                for row in rows:
                    if body.action == "album-add":
                        count += db.execute(
                            "INSERT INTO photo_album_items(album_id,workspace_id,family,source_id) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            (body.album_id, body.workspace_id, row["family"], row["id"]),
                        ).rowcount
                    else:
                        count += db.execute(
                            "DELETE FROM photo_album_items WHERE album_id=%s AND family=%s",
                            (body.album_id, row["family"]),
                        ).rowcount
                if count:
                    db.execute("UPDATE photo_albums SET revision=revision+1 WHERE id=%s", (body.album_id,))
            else:
                trashed = body.action == "trash"
                if not trashed:
                    for folder in {row["folder_id"] for row in rows}:
                        check_folder(db, body.workspace_id, folder)
                for row in rows:
                    db.execute(
                        "UPDATE files SET trashed=%s,revision=revision+1,updated=now() WHERE workspace_id=%s AND family=%s",
                        (trashed, body.workspace_id, row["family"]),
                    )
                    event(
                        db,
                        body.workspace_id,
                        "file.trashed" if trashed else "file.restored",
                        {"id": str(row["id"]), "family": str(row["family"])},
                    )
    except UniqueViolation:
        raise HTTPException(
            409, "Im Zielordner existiert bereits eine Datei mit diesem Namen. Keine Auswahl wurde geändert."
        ) from None
    return {"updated": len(rows)}
