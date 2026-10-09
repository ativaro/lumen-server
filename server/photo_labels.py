"""User-authored metadata follows the photo family; immutable EXIF stays untouched."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from .auth import current_user
from .content import access
from .db import connection
from .photos import original

router = APIRouter(prefix="/api/photos")


@router.get("/{identity}/labels")
def labels(identity: UUID, user=Depends(current_user)):
    row = original(identity, user)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT caption,rating,revision,updated FROM photo_labels WHERE family=%s", (row["family"],)
        ).fetchone() or dict(caption="", rating=0, revision=0, updated=None)


class Labels(BaseModel):
    caption: str = Field(max_length=5000)
    rating: int = Field(ge=0, le=5, strict=True)
    revision: int = Field(ge=0)


@router.put("/{identity}/labels")
def save(identity: UUID, body: Labels, user=Depends(current_user)):
    row = original(identity, user)
    access(user, row["workspace_id"], True)
    with connection(user["id"]) as db:
        current = db.execute(
            "SELECT family FROM files WHERE id=%s AND current AND NOT trashed FOR UPDATE", (identity,)
        ).fetchone()
        if not current:
            raise HTTPException(409, "Dieses Foto wurde inzwischen ersetzt oder entfernt.")
        if body.revision == 0:
            result = db.execute(
                "INSERT INTO photo_labels(family,workspace_id,caption,rating) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING revision,updated",
                (row["family"], row["workspace_id"], body.caption, body.rating),
            ).fetchone()
        else:
            result = db.execute(
                "UPDATE photo_labels SET caption=%s,rating=%s,revision=revision+1,updated=now() WHERE family=%s AND revision=%s RETURNING revision,updated",
                (body.caption, body.rating, row["family"], body.revision),
            ).fetchone()
        if not result:
            raise HTTPException(409, "Bildtext oder Bewertung wurde inzwischen geändert. Bitte neu laden.")
    return {**body.model_dump(), **result}
