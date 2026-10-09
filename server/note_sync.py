"""Revision-checked private notes for explicitly authorized paired desktops."""

from uuid import UUID, uuid5
import hashlib
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from pathlib import PurePosixPath
from .devices import device_user, require
from .content import access, event, note_path
from .db import connection
from psycopg.types.json import Jsonb

router = APIRouter(prefix="/bridge/notes")


class Change(BaseModel):
    revision: int = Field(ge=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=200000)
    deleted: bool = False
    assets: list[dict[str, str]] = Field(default_factory=list, max_length=16)
    path: str | None = Field(default=None, max_length=512)

    @field_validator("assets")
    @classmethod
    def bounded_assets(cls, items):
        import re

        for item in items:
            path = PurePosixPath(item.get("path", ""))
            if (
                set(item) != {"path", "sha256"}
                or not re.fullmatch("[0-9a-f]{64}", item["sha256"])
                or path.is_absolute()
                or any(p.startswith(".") for p in path.parts)
                or not path.parts
                or len(str(path)) > 512
                or path.parts[0] != "attachments"
                or len(path.parts) != 2
                or path.stem != item["sha256"]
            ):
                raise ValueError("Ungültiger Notizanhang.")
        return items

    @field_validator("path")
    @classmethod
    def relative_note(cls, value):
        if value is None:
            return value
        return note_path(value)


def authorized(user, write=False, workspace=None):
    require(user, "notes")
    workspace = workspace or user["workspace_id"]
    access(user, workspace, write)
    return workspace


@router.get("")
def listing(after: UUID | None = None, workspace: UUID | None = None, user=Depends(device_user)):
    workspace = authorized(user, workspace=workspace)
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT id,title,revision,deleted,note_path FROM documents WHERE workspace_id=%s AND kind='note' AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 101",
            (workspace, after, after),
        ).fetchall()
    return {"items": rows[:100], "next": str(rows[99]["id"]) if len(rows) > 100 else None}


@router.get("/{identity}")
def read(identity: UUID, workspace: UUID | None = None, user=Depends(device_user)):
    workspace = authorized(user, workspace=workspace)
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT * FROM documents WHERE id=%s AND workspace_id=%s AND kind='note'",
            (identity, workspace),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Notiz nicht gefunden.")
    return row


@router.post("/{identity}")
def change(identity: UUID, body: Change, workspace: UUID | None = None, user=Depends(device_user)):
    workspace = authorized(user, True, workspace)
    title, text = ("", "") if body.deleted else (body.title, body.body)
    with connection(user["id"]) as db:
        from .memory_lifecycle import lock
        lock(db, workspace)
        # serialize sync writes per private workspace (5000 notes maximum).
        # Split quota reservation from writes if throughput requires finer locks.
        # Keep this lock separate from the row -> event lock order.
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("note-sync:" + str(workspace),),
        )
        for item in body.assets:
            if not db.execute(
                "SELECT 1 FROM files WHERE id=%s AND workspace_id=%s AND sha256=%s",
                (uuid5(workspace, "note-asset:" + item["sha256"]), workspace, item["sha256"]),
            ).fetchone():
                raise HTTPException(409, "Notizanhang zuerst vollständig übertragen.")
        row = db.execute(
            "SELECT * FROM documents WHERE id=%s AND workspace_id=%s AND kind='note' FOR UPDATE",
            (identity, workspace),
        ).fetchone()
        if row:
            assets = body.assets if "assets" in body.model_fields_set else row["note_assets"]
            path = body.path if body.path is not None else row["note_path"]
            if (row["title"], row["body"], row["deleted"], row["note_path"]) == (
                title,
                text,
                body.deleted,
                path,
            ) and row["note_assets"] == assets:
                return {"applied": True, "note": row}
            if row["revision"] != body.revision:
                return {"applied": False, "note": row}
            row = db.execute(
                "UPDATE documents SET title=%s,body=%s,deleted=%s,note_path=%s,note_assets=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
                (title, text, body.deleted, path, Jsonb(assets), identity),
            ).fetchone()
        else:
            if body.revision or body.deleted:
                raise HTTPException(409, "Notiz fehlt. Abgleich erneut laden.")
            count = db.execute(
                "SELECT count(*) n FROM documents WHERE workspace_id=%s AND kind='note'",
                (workspace,),
            ).fetchone()["n"]
            if count >= 5000:
                raise HTTPException(413, "Maximal 5000 synchronisierte Notizen pro privatem Arbeitsraum.")
            row = db.execute(
                "INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path,note_assets) VALUES(%s,%s,%s,'note',%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *",
                (identity, workspace, user["id"], title, text, body.path, Jsonb(body.assets)),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Notizkennung ist nicht verfügbar.")
        event(
            db,
            workspace,
            "document.deleted" if body.deleted else "document.changed",
            {"id": str(identity), "kind": "note", "revision": row["revision"]},
        )
        return {"applied": True, "note": row}


@router.post("/assets/{checksum}")
async def upload_asset(
    checksum: str, request: Request, workspace: UUID | None = None, user=Depends(device_user)
):
    import re
    from .files import immutable_file

    workspace = authorized(user, True, workspace)
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise HTTPException(422, "Ungültige Prüfsumme.")
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > 16 * 1024**2:
            raise HTTPException(413, "Notizanhänge sind auf 16 MB begrenzt.")
    if hashlib.sha256(content).hexdigest() != checksum:
        raise HTTPException(409, "Die Anhang-Prüfsumme stimmt nicht.")
    return immutable_file(
        uuid5(workspace, "note-asset:" + checksum),
        workspace,
        user,
        "Notizanhang-" + checksum,
        bytes(content),
        purpose="note_asset",
    )


@router.get("/assets/{checksum}")
def download_asset(checksum: str, workspace: UUID | None = None, user=Depends(device_user)):
    import re
    from .files import download

    workspace = authorized(user, workspace=workspace)
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise HTTPException(422, "Ungültige Prüfsumme.")
    return download(uuid5(workspace, "note-asset:" + checksum), False, user)
