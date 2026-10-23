"""Account data stays in place; owners grant whole areas to paired devices."""

from typing import Literal, get_args
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .auth import current_user
from .db import connection
from .device_lifecycle import owned

router = APIRouter()
Area = Literal[
    "projects", "notes", "drive", "drive_sharing", "vault_sync", "memory", "memory_sync", "backup", "device_control",
    "tasks", "artifacts", "preferences_sync", "inbox", "household", "services", "photos", "code", "notifications", "translate", "media",
]
AREAS = get_args(Area)


class DataAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")
    areas: list[Area] = Field(max_length=len(AREAS))
    revision: int = Field(ge=0)


def view(row):
    return dict(areas=[key for key in AREAS if key in row["capabilities"]],
                revision=row["permissions_revision"], revoked=row["revoked"])


@router.get("/devices/{identity}/data-access")
def get(identity: UUID, user=Depends(current_user)):
    with connection() as db:
        return view(owned(db, identity, user["id"]))


@router.put("/devices/{identity}/data-access")
def update(identity: UUID, body: DataAccess, user=Depends(current_user)):
    with connection() as db:
        row = owned(db, identity, user["id"], lock=True)
        if row["revoked"]:
            raise HTTPException(409, "Ein getrenntes Gerät kann keine Datenfreigaben erhalten.")
        if row['kind'] == 'mobile':
            from .mobile_devices import AREAS as MOBILE_AREAS
            if not set(body.areas) <= set(MOBILE_AREAS):
                raise HTTPException(422, 'Dieser Bereich ist auf mobilen Geräten nicht verfügbar.')
        current = view(row)
        if user.get('device_kind') == 'mobile' and not set(body.areas) <= set(current['areas']):
            raise HTTPException(403, 'Zusätzliche Gerätefreigaben bitte mit deinem persönlichen Browserkonto bestätigen.')
        # An already-applied request is safe to retry after a lost response.
        if set(current["areas"]) == set(body.areas):
            return current
        if body.revision != row["permissions_revision"]:
            raise HTTPException(409, "Die Gerätefreigaben wurden geändert. Bitte neu laden.")
        capabilities = [key for key in row["capabilities"] if key not in AREAS]
        capabilities.extend(key for key in AREAS if key in body.areas)
        row = db.execute(
            "UPDATE devices SET capabilities=%s,permissions_revision=permissions_revision+1 WHERE id=%s RETURNING *",
            (capabilities, identity),
        ).fetchone()
        return view(row)
