"""Explicit Photos library rooted in an existing Drive folder."""
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .auth import current_user
from .content import access, event
from .data_ownership import DataOwner
from .db import connection
from .files import check_folder

router = APIRouter(prefix="/api/photos/settings")


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    library_id: UUID | None = None
    enabled: bool = False
    auto_analysis: bool | None = None
    folder_id: UUID | None = None
    revision: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def required_folder(self):
        if self.enabled and self.folder_id is None:
            raise ValueError("Photos benötigt ein Verzeichnis.")
        return self


def lock(db, owner):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))


def destination(db, owner, folder=None):
    lock(db, owner)
    row = db.execute("SELECT * FROM photo_libraries WHERE data_owner=%s AND enabled", (owner,)).fetchone()
    if not row:
        raise HTTPException(409, "Photos zuerst in den Einstellungen aktivieren und ein Verzeichnis auswählen.")
    folder = folder or row["folder_id"]
    if not db.execute("SELECT lumen_photo_contains(%s,%s) AS allowed", (owner, folder)).fetchone()["allowed"]:
        raise HTTPException(409, "Dieser Ordner gehört nicht mehr zur Fotobibliothek. Bitte Ziel neu auswählen.")
    return folder


def public_library(row):
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


def library_record(db, identity):
    row = db.execute("SELECT *,lumen_data_role(data_owner)='manager' AS can_manage,lumen_photo_contains(data_owner,folder_id) AS available FROM photo_libraries WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Fotobibliothek nicht gefunden.")
    return row


@router.get("")
def get(library_id: UUID | None = None, user=Depends(current_user)):
    with connection(user["id"]) as db:
        if library_id:
            return public_library(library_record(db, library_id))
        rows = db.execute("SELECT *,lumen_data_role(data_owner)='manager' AS can_manage,lumen_photo_contains(data_owner,folder_id) AS available FROM photo_libraries ORDER BY id").fetchall()
        personal = DataOwner(UUID(str(user['id'])))
        can_create = bool(db.execute("SELECT lumen_data_role(%s)='manager' AS allowed", (personal,)).fetchone()['allowed']
                          and not any(row['data_owner']==personal for row in rows))
    return {"enabled": any(row["enabled"] for row in rows), "available": any(row["enabled"] and row["available"] for row in rows),
            "folder_id": None, "revision": 0, "libraries": [public_library(row) for row in rows], "can_create": can_create,
            "unavailable_count": sum(row["enabled"] and not row["available"] for row in rows)}


@router.put("")
def save(body: Settings, user=Depends(current_user)):
    from .files import upload_destination
    with connection(user["id"]) as db:
        previous = library_record(db, body.library_id) if body.library_id else None
    owner = previous["data_owner"] if previous else upload_destination(user, body.folder_id)
    if access(user, owner) != "manager":
        raise HTTPException(403, "Du darfst diese Fotobibliothek nicht verwalten.")
    with connection(user["id"]) as db:
        lock(db, owner)
        row = db.execute("SELECT * FROM photo_libraries WHERE data_owner=%s", (owner,)).fetchone()
        if row and body.library_id != row["id"]:
            raise HTTPException(409, "Für diesen Zielordner besteht bereits eine Bibliothek. Bitte diese Bibliothek bearbeiten.")
        if (row["revision"] if row else 0) != body.revision:
            raise HTTPException(409, "Die Photos-Einstellungen wurden inzwischen geändert. Bitte neu laden.")
        check_folder(db, owner, body.folder_id)
        result = db.execute("""INSERT INTO photo_libraries(data_owner,enabled,folder_id,auto_analysis)
          VALUES(%s,%s,%s,COALESCE(%s,true))
          ON CONFLICT(data_owner) DO UPDATE SET enabled=excluded.enabled,folder_id=excluded.folder_id,
          auto_analysis=COALESCE(%s,photo_libraries.auto_analysis),revision=photo_libraries.revision+1
          RETURNING id""", (owner, body.enabled, body.folder_id, body.auto_analysis, body.auto_analysis)).fetchone()
        event(db, owner, "photos.settings", {})
        return public_library(library_record(db, result["id"]))
