"""Personal opaque photo envelopes. Keys, names and decoded pixels stay in the browser."""

import base64
import hashlib
import struct
import tempfile
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb
from starlette.concurrency import run_in_threadpool
from .auth import current_user
from .db import connection
from .files import check_quota, download, open_content
from .storage import Objects, target

router = APIRouter(prefix="/api/photos/locked")
MAX_PLAIN = 64 * 1024**2
CHUNK = 1024**2
MAX_ENVELOPE = MAX_PLAIN + 278552 + 1024


def decoded(value, minimum, maximum):
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        raise ValueError("Ungültige Schlüsselhülle") from None
    if not minimum <= len(raw) <= maximum:
        raise ValueError("Ungültige Schlüsselhülle")
    return value


class Recovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    iv: str = Field(max_length=24)
    ciphertext: str = Field(max_length=80)

    @field_validator("iv")
    @classmethod
    def valid_iv(cls, value):
        return decoded(value, 12, 12)

    @field_validator("ciphertext")
    @classmethod
    def valid_ciphertext(cls, value):
        return decoded(value, 48, 48)


class Passkey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, le=1)
    credential: str = Field(max_length=2048)
    salt: str = Field(max_length=64)
    iv: str = Field(max_length=24)
    ciphertext: str = Field(max_length=2048)

    @field_validator("credential", "salt", "iv", "ciphertext")
    @classmethod
    def valid_bytes(cls, value, info):
        limits = {"credential": (1, 1024), "salt": (32, 32), "iv": (12, 12), "ciphertext": (48, 1024)}
        return decoded(value, *limits[info.field_name])


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    recovery: Recovery
    passkey: Passkey


def lock_record(db):
    row = db.execute("SELECT * FROM photo_locks").fetchone()
    if not row:
        raise HTTPException(404, "Gesperrter Ordner noch nicht eingerichtet.")
    return row


@router.get("")
def status(user=Depends(current_user)):
    with connection(user["id"]) as db:
        return db.execute("SELECT * FROM photo_locks").fetchone()


@router.post("")
def setup(body: Setup, user=Depends(current_user)):
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("photo-lock:" + str(user["id"]),))
        if db.execute("SELECT 1 FROM photo_locks").fetchone():
            raise HTTPException(409, "Der gesperrte Ordner ist bereits eingerichtet. Bitte neu laden.")
        workspace = db.execute("SELECT id FROM workspaces WHERE private AND owner_id=%s", (user["id"],)).fetchone()
        if not workspace:
            raise HTTPException(409, "Privater Arbeitsraum nicht verfügbar.")
        return db.execute("""INSERT INTO photo_locks(id,user_id,workspace_id,recovery,passkey)
          VALUES(%s,%s,%s,%s,%s) RETURNING *""", (body.id, user["id"], workspace["id"], Jsonb(body.recovery.model_dump()), Jsonb(body.passkey.model_dump()))).fetchone()


class NewPasskey(BaseModel):
    revision: int = Field(ge=1)
    passkey: Passkey


@router.patch("")
def replace_passkey(body: NewPasskey, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("UPDATE photo_locks SET passkey=%s,revision=revision+1 WHERE revision=%s RETURNING *", (Jsonb(body.passkey.model_dump()), body.revision)).fetchone()
        if not row:
            raise HTTPException(409, "Der gesperrte Ordner wurde inzwischen geändert. Bitte neu laden.")
        return row


@router.get("/assets")
def assets(trash: bool = False, after: UUID | None = None, user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock_record(db)
        anchor = db.execute("SELECT created,id FROM photo_locked_assets WHERE id=%s", (after,)).fetchone() if after else None
        if after and not anchor:
            raise HTTPException(404, "Fotoauswahl nicht mehr verfügbar.")
        rows = db.execute("SELECT id,created,trashed,revision FROM photo_locked_assets WHERE trashed=%s" +
            (" AND (created,id)<(%s,%s)" if anchor else "") + " ORDER BY created DESC,id DESC LIMIT 31",
            (trash, anchor["created"], anchor["id"]) if anchor else (trash,)).fetchall()
    return {"items": rows[:30], "next_cursor": str(rows[29]["id"]) if len(rows)>30 else None}


@router.put("/assets/{identity}")
async def upload(identity: UUID, request: Request, user=Depends(current_user)):
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/octet-stream":
        raise HTTPException(415, "Eine verschlüsselte Fotodatei wird benötigt.")
    with connection(user["id"]) as db:
        vault = lock_record(db)
    # The shared API boundary owns the upload slot and deadline.
    # Only ciphertext reaches this bounded temporary file, even on crash or cancellation.
    with tempfile.TemporaryFile() as out:
        size = 0
        digest = hashlib.sha256()
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_ENVELOPE:
                raise HTTPException(413, "Maximal 64 MiB pro geschütztem Foto.")
            out.write(chunk)
            digest.update(chunk)
        out.seek(0)
        header = out.read(24)
        if len(header) != 24 or header[:8] != b"LMPHOT01":
            raise HTTPException(422, "Eine verschlüsselte Fotodatei wird benötigt.")
        meta, preview, plain = struct.unpack(">IIQ", header[8:])
        expected = 24 + meta + preview + plain + ((plain + CHUNK - 1)//CHUNK)*16
        if not (16 <= meta <= 16384 and 16 <= preview <= 262144 and 1 <= plain <= MAX_PLAIN and size == expected):
            raise HTTPException(422, "Die verschlüsselte Fotodatei ist unvollständig.")
        out.seek(0)
        return await run_in_threadpool(persist, identity, out, size, digest.hexdigest(), 24 + meta + preview, vault, user)


def persist(identity, body, size, checksum, header_size, vault, user):
    destination = target()
    store = Objects(destination)
    with connection(user["id"]) as db:
        # Same lock order as Drive; one immutable envelope per asset, retries cannot replace it.
        check_quota(db, vault["workspace_id"], 0)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("photo-asset:" + str(identity),))
        old = db.execute("SELECT f.sha256 FROM photo_locked_assets a JOIN files f ON f.id=a.id WHERE a.id=%s", (identity,)).fetchone()
        if old:
            if old["sha256"] != checksum:
                raise HTTPException(409, "Diese Foto-Kennung ist bereits belegt.")
            return {"id": identity}
        check_quota(db, vault["workspace_id"], size)
        key = "photo-locked-" + str(identity)
        # Commit the GC journal before writing. Lock it until publication and remove
        # it in the SAME transaction as the file rows: a crash leaves either a
        # recoverable orphan or a published object without a deletion marker.
        with connection() as marker:
            if marker.execute("SELECT 1 FROM files WHERE id=%s", (identity,)).fetchone():
                raise HTTPException(409, "Diese Foto-Kennung ist bereits belegt.")
            marker.execute("INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING", (destination["id"], key))
        db.execute("RESET ROLE")
        pending = db.execute("SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s FOR UPDATE", (destination["id"], key)).fetchone()
        db.execute("SET LOCAL ROLE lumen_app")
        if not pending:
            raise HTTPException(503, "Die Übertragung wurde bereinigt. Bitte erneut versuchen.")
        store.put(key, body)
        db.execute("""INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,storage_target,storage_key,purpose)
          VALUES(%s,%s,%s,%s,'application/octet-stream',%s,%s,%s,%s,%s,'photo_locked')""",
          (identity, vault["workspace_id"], user["id"], str(identity)+".lumen-photo", size, checksum, identity, destination["id"], key))
        db.execute("INSERT INTO photo_locked_assets(id,lock_id,user_id,header_size) VALUES(%s,%s,%s,%s)", (identity, vault["id"], user["id"], header_size))
        db.execute("RESET ROLE")
        db.execute("DELETE FROM storage_gc WHERE target_id=%s AND key=%s", (destination["id"], key))
    return {"id": identity}


def asset_record(identity, user):
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM photo_locked_assets WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Geschütztes Foto nicht gefunden.")
    return row


@router.get("/assets/{identity}/header")
def header(identity: UUID, user=Depends(current_user)):
    row = asset_record(identity, user)
    with open_content(identity) as stream:
        data = stream.read(row["header_size"])
    return Response(data, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.get("/assets/{identity}/content")
def content(identity: UUID, user=Depends(current_user)):
    asset_record(identity, user)
    response = download(identity, user=user)
    response.headers["Cache-Control"] = "no-store"
    return response


class Trash(BaseModel):
    trashed: bool
    revision: int = Field(ge=1)


@router.patch("/assets/{identity}")
def trash(identity: UUID, body: Trash, user=Depends(current_user)):
    asset_record(identity, user)
    with connection(user["id"]) as db:
        row = db.execute("UPDATE photo_locked_assets SET trashed=%s,revision=revision+1 WHERE id=%s AND revision=%s RETURNING id,trashed,revision", (body.trashed, identity, body.revision)).fetchone()
        if not row:
            raise HTTPException(409, "Das Foto wurde inzwischen geändert. Bitte neu laden.")
        return row
