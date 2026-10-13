"""Explicit Photos library rooted in an existing workspace Drive folder."""
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from .auth import current_user
from .content import access, event
from .db import connection
from .files import check_folder

router = APIRouter(prefix="/api/photos/settings")


class Settings(BaseModel):
    enabled: bool = False
    folder_id: UUID | None = None
    revision: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def required_folder(self):
        if self.enabled and self.folder_id is None:
            raise ValueError("Photos benötigt ein Verzeichnis.")
        return self


def lock(db, workspace):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(workspace),))


def destination(db, workspace, folder=None):
    lock(db, workspace)
    row = db.execute("SELECT * FROM photo_libraries WHERE workspace_id=%s AND enabled", (workspace,)).fetchone()
    if not row:
        raise HTTPException(409, "Photos zuerst in den Einstellungen aktivieren und ein Verzeichnis auswählen.")
    folder = folder or row["folder_id"]
    if not db.execute("SELECT lumen_photo_contains(%s,%s) AS allowed", (workspace, folder)).fetchone()["allowed"]:
        raise HTTPException(409, "Dieser Ordner gehört nicht mehr zur Fotobibliothek. Bitte Ziel neu auswählen.")
    return folder


@router.get("")
def get(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM photo_libraries WHERE workspace_id=%s", (workspace,)).fetchone()
        if not row:
            return {"enabled": False, "folder_id": None, "revision": 0, "available": False}
        available = db.execute("SELECT lumen_photo_contains(%s,%s) AS value", (workspace, row["folder_id"])).fetchone()["value"]
        return {**row, "available": available}


@router.put("")
def save(workspace: UUID, body: Settings, user=Depends(current_user)):
    if access(user, workspace) != "manager":
        raise HTTPException(403, "Nur die Projektverwaltung kann das Photos-Verzeichnis ändern.")
    with connection(user["id"]) as db:
        lock(db, workspace)
        row = db.execute("SELECT * FROM photo_libraries WHERE workspace_id=%s", (workspace,)).fetchone()
        if (row["revision"] if row else 0) != body.revision:
            raise HTTPException(409, "Die Photos-Einstellungen wurden inzwischen geändert. Bitte neu laden.")
        check_folder(db, workspace, body.folder_id)
        db.execute("""INSERT INTO photo_libraries(workspace_id,enabled,folder_id) VALUES(%s,%s,%s)
          ON CONFLICT(workspace_id) DO UPDATE SET enabled=excluded.enabled,folder_id=excluded.folder_id,revision=photo_libraries.revision+1""",
          (workspace, body.enabled, body.folder_id))
        event(db, workspace, "photos.settings", {})
    return get(workspace, user)
