"""Human Notes history and trash. Restoring content never broadens AI permission."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access, event, public_document, document_view
from .db import connection

router = APIRouter(prefix="/api/notes")


def visible(db, identity):
    row = db.execute("SELECT * FROM documents WHERE id=%s AND kind='note'", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Notiz nicht gefunden.")
    return row


@router.get("/trash")
def trash(offset: int = Query(0, ge=0, le=5000), user=Depends(current_user)):
    with connection(user['id']) as db:
        rows = db.execute("""SELECT d.*,lumen_role(d.workspace_id) IN ('manager','editor') AS can_write,
          COALESCE(NULLIF(d.title,''),v.title,'Gelöschte Notiz') AS title,
          COALESCE(NULLIF(d.body,''),v.body,'') AS body, (v.title IS NOT NULL) AS restorable
          FROM documents d LEFT JOIN LATERAL(SELECT title,body FROM note_versions
          WHERE document_id=d.id ORDER BY revision DESC LIMIT 1) v ON true
          WHERE d.kind='note' AND d.deleted ORDER BY d.updated DESC,d.id LIMIT 100 OFFSET %s""", (offset,)).fetchall()
        return [public_document(document_view(row, user)) for row in rows]


@router.get("/{identity}/versions")
def versions(identity: UUID, offset: int = Query(0, ge=0, le=5000), user=Depends(current_user)):
    with connection(user['id']) as db:
        visible(db, identity)
        return db.execute("SELECT document_id,revision,title,updated FROM note_versions WHERE document_id=%s ORDER BY revision DESC LIMIT 100 OFFSET %s", (identity, offset)).fetchall()


@router.get("/{identity}/versions/{revision}")
def version(identity: UUID, revision: int, user=Depends(current_user)):
    with connection(user['id']) as db:
        visible(db, identity)
        row = db.execute("SELECT document_id,revision,title,body,updated FROM note_versions WHERE document_id=%s AND revision=%s", (identity, revision)).fetchone()
        if not row:
            raise HTTPException(404, "Version nicht gefunden.")
        return row


class Restore(BaseModel):
    revision: int = Field(ge=1)
    version: int | None = Field(default=None, ge=1)


@router.post("/{identity}/restore")
def restore(identity: UUID, body: Restore, user=Depends(current_user)):
    with connection(user['id']) as db:
        old = visible(db, identity)
        access(user, old['workspace_id'], True)
        from .mobile_devices import lock as lock_mobile
        lock_mobile(db, user, 'notes')
        from .memory_lifecycle import lock
        lock(db, old['workspace_id'])
        current = db.execute("SELECT * FROM documents WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if current['revision'] != body.revision:
            raise HTTPException(409, "Die Notiz wurde inzwischen geändert. Bitte neu laden.")
        if body.version is None and not current['deleted']:
            raise HTTPException(409, "Diese Notiz ist nicht im Papierkorb.")
        selected = db.execute("SELECT * FROM note_versions WHERE document_id=%s " +
            ("AND revision=%s" if body.version is not None else "ORDER BY revision DESC LIMIT 1"),
            (identity, body.version) if body.version is not None else (identity,)).fetchone()
        if not selected:
            raise HTTPException(404, "Für diese Notiz ist keine wiederherstellbare Version vorhanden.")
        if current['note_path'] and db.execute("SELECT 1 FROM documents WHERE id!=%s AND workspace_id=%s AND note_path=%s AND kind='note' AND NOT deleted", (identity,current['workspace_id'],current['note_path'])).fetchone():
            raise HTTPException(409, "In der bisherigen Sammlung liegt bereits eine andere Notiz an dieser Stelle. Bitte diese zuerst verschieben.")
        row = db.execute("""UPDATE documents SET title=%s,body=%s,note_assets=%s,deleted=false,
          revision=revision+1,updated=now() WHERE id=%s RETURNING *""",
          (selected['title'],selected['body'],Jsonb(selected['note_assets']),identity)).fetchone()
        event(db, row['workspace_id'], 'document.changed', {'id':str(identity),'kind':'note','revision':row['revision']})
        return public_document(document_view(row, user))
