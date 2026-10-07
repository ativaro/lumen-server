"""Version-specific PDF excerpts; parsing and rendering happen in the browser."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .auth import current_user
from .content import access
from .db import connection
from .files import file_record

router = APIRouter(prefix="/api/files")


def document(identity, user, write=False):
    row = file_record(identity, user)
    access(user, row["workspace_id"], write)
    if row["mime"] != "application/pdf":
        raise HTTPException(400, "Reader benötigt eine PDF-Datei.")
    return row


@router.get("/{identity}/marks")
def marks(identity: UUID, user=Depends(current_user)):
    document(identity, user)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT * FROM reader_marks WHERE file_id=%s ORDER BY page,created", (identity,)
        ).fetchall()


class Mark(BaseModel):
    id: UUID
    page: int = Field(ge=1, le=2000)
    quote: str = Field(default="", max_length=4000)
    note: str = Field(default="", max_length=4000)


@router.post("/{identity}/marks")
def add_mark(identity: UUID, body: Mark, user=Depends(current_user)):
    file = document(identity, user, True)
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(identity),))
        existing = db.execute("SELECT * FROM reader_marks WHERE id=%s", (body.id,)).fetchone()
        if existing:
            if existing["file_id"] == identity and all(
                existing[k] == getattr(body, k) for k in ("page", "quote", "note")
            ):
                return existing
            raise HTTPException(409, "Diese Markierung wurde bereits anders gespeichert.")
        if (
            db.execute("SELECT count(*) AS n FROM reader_marks WHERE file_id=%s", (identity,)).fetchone()["n"]
            >= 1000
        ):
            raise HTTPException(429, "Maximal 1.000 Markierungen pro Dateiversion.")
        return db.execute(
            "INSERT INTO reader_marks(id,workspace_id,file_id,author_id,page,quote,note) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (body.id, file["workspace_id"], identity, user["id"], body.page, body.quote, body.note),
        ).fetchone()


@router.delete("/{identity}/marks/{mark}")
def delete_mark(identity: UUID, mark: UUID, user=Depends(current_user)):
    document(identity, user, True)
    with connection(user["id"]) as db:
        db.execute("DELETE FROM reader_marks WHERE id=%s AND file_id=%s", (mark, identity))
    return {"ok": True}
