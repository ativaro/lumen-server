"""Resumable first-owner setup; existing installations are never enrolled implicitly."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .auth import admin_user
from .db import connection

router = APIRouter(prefix="/api/installation")


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    step: int = Field(ge=0, le=2)
    complete: bool = False


@router.get("")
def progress(user=Depends(admin_user)):
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT step,completed,revision FROM installation_setup WHERE user_id=%s", (user["id"],)
        ).fetchone()
    if not row:
        raise HTTPException(404, "Für dieses Konto ist keine Ersteinrichtung offen.")
    return row


@router.put("")
def advance(body: Change, user=Depends(admin_user)):
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT * FROM installation_setup WHERE user_id=%s FOR UPDATE", (user["id"],)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Für dieses Konto ist keine Ersteinrichtung offen.")
        if (
            row["completed"]
            or row["revision"] != body.revision
            or abs(row["step"] - body.step) > 1
            or (body.complete and (row["step"] != 2 or body.step != 2))
        ):
            raise HTTPException(409, "Die Einrichtung wurde inzwischen geändert. Bitte erneut laden.")
        return db.execute(
            "UPDATE installation_setup SET step=%s,completed=%s,revision=revision+1 WHERE user_id=%s RETURNING step,completed,revision",
            (body.step, body.complete, user["id"]),
        ).fetchone()
