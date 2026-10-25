"""Revision-checked private notes for explicitly authorized paired desktops."""

from uuid import UUID, uuid5
import hashlib
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pathlib import PurePosixPath
from .devices import device_user, require
from .content import access, event, note_path, personal_owner, public_document
from .db import connection
from psycopg.types.json import Jsonb

router = APIRouter(prefix="/bridge/notes")


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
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


def authorized(user, identity=None, write=False, legacy=None):
    require(user, "notes")
    if identity is not None:
        with connection(user["id"]) as db:
            row = db.execute("SELECT data_owner FROM documents WHERE id=%s AND kind='note'", (identity,)).fetchone()
        if row:
            target = row["data_owner"]
            if legacy is not None and legacy != target:
                raise HTTPException(409, "Die Notiz hat eine andere bestehende Zielbindung.")
            access(user, target, write)
            return target
    target = personal_owner(user)
    if legacy is not None and legacy != target:
        raise HTTPException(409, "Alte Notizbindung benötigt ein ausdrücklich gewähltes Ressourcenziel. Lokale Fassung bleibt erhalten.")
    access(user, target, write)
    return target


@router.get("")
def listing(request: Request, after: UUID | None = None, user=Depends(device_user)):
    require(user, "notes")
    from .sync_migration import reject_scope
    reject_scope(request)
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT id,title,revision,deleted,note_path,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE kind='note' AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 101",
            (after, after),
        ).fetchall()
    return {"items": rows[:100], "next": str(rows[99]["id"]) if len(rows) > 100 else None}


@router.get("/{identity}")
def read(identity: UUID, request: Request, user=Depends(device_user)):
    require(user, "notes")
    from .sync_migration import reject_scope
    reject_scope(request)
    with connection(user["id"]) as db:
        row = db.execute("SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE id=%s AND kind='note'", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Notiz nicht gefunden oder nicht mehr freigegeben.")
    return public_document(row)


@router.post("/{identity}")
def change(identity: UUID, body: Change, request: Request, user=Depends(device_user)):
    from .sync_migration import legacy_query_scope
    owner = authorized(user, identity, True, legacy_query_scope(request, user, True))
    title, text = ("", "") if body.deleted else (body.title, body.body)
    with connection(user["id"]) as db:
        from .memory_lifecycle import lock
        lock(db, owner)
        # serialize sync writes per owner (5000 notes maximum).
        # Split quota reservation from writes if throughput requires finer locks.
        # Keep this lock separate from the row -> event lock order.
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            ("note-sync:" + str(owner),),
        )
        for item in body.assets:
            if not db.execute(
                "SELECT 1 FROM files WHERE purpose='note_asset' AND data_owner=%s AND sha256=%s",
                (owner, item["sha256"]),
            ).fetchone():
                raise HTTPException(409, "Notizanhang zuerst vollständig übertragen.")
        row = db.execute(
            "SELECT * FROM documents WHERE id=%s AND data_owner=%s AND kind='note' FOR UPDATE",
            (identity, owner),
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
                return {"applied": True, "note": public_document(row)}
            if row["revision"] != body.revision:
                return {"applied": False, "note": public_document(row)}
            row = db.execute(
                "UPDATE documents SET title=%s,body=%s,deleted=%s,note_path=%s,note_assets=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
                (title, text, body.deleted, path, Jsonb(assets), identity),
            ).fetchone()
        else:
            if body.revision or body.deleted:
                raise HTTPException(409, "Notiz fehlt. Abgleich erneut laden.")
            count = db.execute(
                "SELECT count(*) n FROM documents WHERE data_owner=%s AND kind='note'",
                (owner,),
            ).fetchone()["n"]
            if count >= 5000:
                raise HTTPException(413, "Maximal 5000 synchronisierte Notizen an diesem Speicherziel.")
            row = db.execute(
                "INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,note_assets) VALUES(%s,%s,%s,'note',%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *",
                (identity, owner, user["id"], title, text, body.path, Jsonb(body.assets)),
            ).fetchone()
            if not row:
                raise HTTPException(409, "Notizkennung ist nicht verfügbar.")
        event(
            db,
            owner,
            "document.deleted" if body.deleted else "document.changed",
            {"id": str(identity), "kind": "note", "revision": row["revision"]},
        )
        return {"applied": True, "note": public_document(row)}


@router.post("/assets/{checksum}")
async def upload_asset(
    checksum: str, request: Request, note: UUID | None = None, user=Depends(device_user)
):
    import re
    from .files import immutable_file, public_file
    from starlette.concurrency import run_in_threadpool

    from .sync_migration import legacy_query_scope
    if note is not None:
        read(note, request, user)
    owner = authorized(user, note, True, legacy_query_scope(request, user, True))
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise HTTPException(422, "Ungültige Prüfsumme.")
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > 16 * 1024**2:
            raise HTTPException(413, "Notizanhänge sind auf 16 MB begrenzt.")
    if hashlib.sha256(content).hexdigest() != checksum:
        raise HTTPException(409, "Die Anhang-Prüfsumme stimmt nicht.")
    with connection(user["id"]) as db:
        existing = db.execute("SELECT id FROM files WHERE purpose='note_asset' AND data_owner=%s AND sha256=%s ORDER BY id LIMIT 1", (owner, checksum)).fetchone()
    # Reuse pre-migration assets by content, preserving their existing IDs.
    identity = existing["id"] if existing else uuid5(owner.user_id, "note-asset:" + str(owner) + ":" + checksum)
    return public_file(await run_in_threadpool(
        immutable_file,
        identity,
        owner,
        user,
        "Notizanhang-" + checksum,
        bytes(content),
        purpose="note_asset",
    ))


@router.get("/assets/{checksum}")
def download_asset(checksum: str, request: Request, note: UUID | None = None, user=Depends(device_user)):
    import re
    from .files import download

    require(user, "notes")
    from .sync_migration import reject_scope
    reject_scope(request)
    legacy = None
    if note is not None:
        with connection(user["id"]) as db:
            existing = db.execute("SELECT data_owner FROM documents WHERE id=%s AND kind='note' AND NOT deleted", (note,)).fetchone()
        if not existing:
            raise HTTPException(404, "Notizanhang nicht mehr freigegeben.")
        legacy = existing["data_owner"]
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise HTTPException(422, "Ungültige Prüfsumme.")
    with connection(user["id"]) as db:
        asset = db.execute("SELECT id FROM files WHERE purpose='note_asset' AND sha256=%s AND (%s::lumen_data_owner IS NULL OR data_owner=%s) ORDER BY id LIMIT 1", (checksum, legacy, legacy)).fetchone()
    if not asset:
        raise HTTPException(404, "Notizanhang nicht mehr freigegeben.")
    return download(asset["id"], False, user)
