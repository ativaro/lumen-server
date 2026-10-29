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
from psycopg.errors import InsufficientPrivilege
from starlette.concurrency import run_in_threadpool
from .auth import current_user
from .db import connection
from .files import check_quota, download, open_content, file_record, public_file
from .content import access, event, personal_owner
from .photos import ELIGIBLE
from .storage import Objects, target

router = APIRouter(prefix="/api/photos/locked")
CHUNK = 1024**2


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


class DepositPrivate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    iv: str = Field(max_length=24)
    ciphertext: str = Field(max_length=5500)

    @field_validator("iv", "ciphertext")
    @classmethod
    def valid_bytes(cls, value, info):
        return decoded(value, *( (12, 12) if info.field_name == "iv" else (1024, 4096) ))


class Deposit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    public_key: str = Field(max_length=600)
    private_key: DepositPrivate

    @field_validator("public_key")
    @classmethod
    def valid_public(cls, value):
        from cryptography.hazmat.primitives.serialization import load_der_public_key
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
        decoded(value, 422, 422)
        key = load_der_public_key(base64.b64decode(value))
        if not isinstance(key, RSAPublicKey) or key.key_size != 3072 or key.public_numbers().e != 65537:
            raise ValueError("Ungültiger Einwurfschlüssel")
        return value


class Setup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    recovery: Recovery
    passkey: Passkey
    deposit: Deposit | None = None


def lock_record(db):
    row = db.execute("SELECT * FROM photo_locks").fetchone()
    if not row:
        raise HTTPException(404, "Gesperrter Ordner noch nicht eingerichtet.")
    return row


@router.get("")
def status(user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM photo_locks").fetchone()
        return public_file(row) if row else None


@router.post("")
def setup(body: Setup, user=Depends(current_user)):
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("photo-lock:" + str(user["id"]),))
        if db.execute("SELECT 1 FROM photo_locks").fetchone():
            raise HTTPException(409, "Der gesperrte Ordner ist bereits eingerichtet. Bitte neu laden.")
        owner = personal_owner(user)
        return public_file(db.execute("""INSERT INTO photo_locks(id,user_id,data_owner,recovery,passkey,deposit)
          VALUES(%s,%s,%s,%s,%s,%s) RETURNING *""", (body.id, user["id"], owner, Jsonb(body.recovery.model_dump()), Jsonb(body.passkey.model_dump()), Jsonb(body.deposit.model_dump()) if body.deposit else None)).fetchone())


class EnableDeposit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    deposit: Deposit


@router.put("/deposit")
def enable_deposit(body: EnableDeposit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("UPDATE photo_locks SET deposit=%s,revision=revision+1 WHERE revision=%s AND deposit IS NULL RETURNING *", (Jsonb(body.deposit.model_dump()), body.revision)).fetchone()
        if not row:
            raise HTTPException(409, "Der gesperrte Ordner wurde inzwischen geändert. Bitte neu laden.")
        return public_file(row)


class NewPasskey(BaseModel):
    revision: int = Field(ge=1)
    passkey: Passkey


@router.patch("")
def replace_passkey(body: NewPasskey, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("UPDATE photo_locks SET passkey=%s,revision=revision+1 WHERE revision=%s RETURNING *", (Jsonb(body.passkey.model_dump()), body.revision)).fetchone()
        if not row:
            raise HTTPException(409, "Der gesperrte Ordner wurde inzwischen geändert. Bitte neu laden.")
        return public_file(row)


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
        prefix = bytearray()
        expected = None
        meta = preview = 0
        async for chunk in request.stream():
            size += len(chunk)
            prefix.extend(chunk[:max(0, 24 - len(prefix))])
            if expected is None and len(prefix) == 24:
                magic = bytes(prefix[:8])
                meta, preview, plain = struct.unpack(">IIQ", prefix[8:])
                if magic not in (b"LMPHOT01", b"LMPHOT02"):
                    raise HTTPException(422, "Eine verschlüsselte Fotodatei wird benötigt.")
                if not ( (400 if magic == b"LMPHOT02" else 16) <= meta <= 16384 and 16 <= preview <= 262144 and 1 <= plain <= 2**53-1 and (plain+CHUNK-1)//CHUNK <= 0xfffffffe):
                    raise HTTPException(422, "Die verschlüsselte Fotodatei ist unvollständig.")
                if magic == b"LMPHOT02" and not vault["deposit"]:
                    raise HTTPException(422, "Einwurfschlüssel fehlt.")
                expected = 24 + meta + preview + plain + ((plain + CHUNK - 1)//CHUNK)*16
                with connection(user["id"]) as db:
                    if not db.execute("SELECT 1 FROM photo_locked_assets WHERE id=%s", (identity,)).fetchone():
                        check_quota(db, vault["data_owner"], expected)
            if expected is not None and size > expected:
                raise HTTPException(422, "Die verschlüsselte Fotodatei ist unvollständig.")
            out.write(chunk)
            digest.update(chunk)
        if expected is None or size != expected:
            raise HTTPException(422, "Die verschlüsselte Fotodatei ist unvollständig.")
        out.seek(0)
        return await run_in_threadpool(persist, identity, out, size, digest.hexdigest(), 24 + meta + preview, vault, user)


def persist(identity, body, size, checksum, header_size, vault, user):
    destination = target(category="photos")
    store = Objects(destination)
    with connection(user["id"]) as db:
        # Same lock order as Drive; one immutable envelope per asset, retries cannot replace it.
        check_quota(db, vault["data_owner"], 0)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("photo-asset:" + str(identity),))
        old = db.execute("SELECT f.sha256 FROM photo_locked_assets a JOIN files f ON f.id=a.id WHERE a.id=%s", (identity,)).fetchone()
        if old:
            if old["sha256"] != checksum:
                raise HTTPException(409, "Diese Foto-Kennung ist bereits belegt.")
            return {"id": identity}
        check_quota(db, vault["data_owner"], size)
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
        db.execute("""INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,storage_key,purpose)
          VALUES(%s,%s,%s,%s,'application/octet-stream',%s,%s,%s,%s,%s,'photo_locked')""",
          (identity, vault["data_owner"], user["id"], str(identity)+".lumen-photo", size, checksum, identity, destination["id"], key))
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


class MoveIn(BaseModel):
    source_id: UUID
    revision: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/assets/{identity}/move-in")
def move_in(identity: UUID, body: MoveIn, user=Depends(current_user)):
    asset_record(identity, user)
    with connection(user["id"]) as db:
        source = db.execute("SELECT * FROM files WHERE id=%s", (body.source_id,)).fetchone()
    if not source:
        raise HTTPException(404, "Datei nicht gefunden.")
    access(user, source["data_owner"], True)
    with connection(user["id"]) as db:
        # Serialize against Drive edits and photo worker publication before row locks.
        check_quota(db, source["data_owner"], 0)
        asset = db.execute("SELECT * FROM photo_locked_assets WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        encrypted = db.execute("SELECT * FROM files WHERE id=%s", (identity,)).fetchone()
        if asset and not asset["trashed"] and source["purpose"] == "photo_locked" and source["storage_key"] == encrypted["storage_key"] and source["storage_target"] == encrypted["storage_target"]:
            return {"id": identity}
        row = db.execute("SELECT * FROM files f WHERE f.id=%s AND " + ELIGIBLE + " FOR UPDATE", (body.source_id,)).fetchone()
        if not asset or asset["trashed"] or not row or row["revision"] != body.revision or row["sha256"] != body.sha256:
            raise HTTPException(409, "Das Foto wurde inzwischen geändert. Die Quelle bleibt erhalten.")
        if db.execute("SELECT 1 FROM files WHERE family=%s AND id!=%s", (row["family"], row["id"])).fetchone():
            raise HTTPException(409, "Dieses Foto hat mehrere Dateiversionen. Das Verschieben ist dafür noch nicht verfügbar; alle Versionen bleiben erhalten.")
        if db.execute("SELECT 1 FROM tasks WHERE media_file=%s AND state NOT IN ('completed','failed','cancelled','interrupted')", (row["id"],)).fetchone():
            raise HTTPException(409, "Für dieses Foto läuft noch ein Auftrag. Bitte zuerst abschließen oder stoppen.")
        # Read back the durable envelope before withdrawing any plaintext reference.
        with open_content(identity) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != encrypted["sha256"]:
                raise HTTPException(409, "Die geschützte Übertragung konnte nicht bestätigt werden. Die Quelle bleibt erhalten.")
        previews = db.execute("SELECT * FROM files WHERE saved_from=%s AND purpose='photo_preview' FOR UPDATE", (row["id"],)).fetchall()
        # Keep opaque tombstones for existing foreign keys, never a plaintext trash copy.
        # Privileged cleanup is limited to the already authorized source and its previews.
        try:
            db.execute('SELECT lumen_lock_data_owner(%s,true)', (row['data_owner'],))
        except InsufficientPrivilege:
            raise HTTPException(403, "Keine Schreibberechtigung für dieses Projekt.") from None
        db.execute("RESET ROLE")
        db.execute("DELETE FROM photos WHERE file_id=%s", (row["id"],))
        db.execute("DELETE FROM photo_analysis WHERE file_id=%s", (row["id"],))
        db.execute("DELETE FROM photo_faces WHERE file_id=%s", (row["id"],))
        db.execute("DELETE FROM photo_labels WHERE family=%s", (row["family"],))
        db.execute("DELETE FROM reader_marks WHERE file_id=%s", (row["id"],))
        db.execute("DELETE FROM file_favorites WHERE family=%s", (row["family"],))
        db.execute("DELETE FROM photo_album_items WHERE family=%s", (row["family"],))
        db.execute("""UPDATE tasks SET title='Geschütztes Foto',prompt='',result='',error='',photo_recipe=NULL,
          revision=revision+1 WHERE media_file=%s AND kind IN ('photo_process','photo_analyze','photo_edit','photo_ocr')""", (row["id"],))
        for old in [row, *previews]:
            db.execute("""UPDATE files SET name=id::text||'.lumen-photo',mime='application/octet-stream',
              purpose='photo_locked',trashed=true,folder_id=NULL,sha256=%s,size=0,storage_target=%s,storage_key=%s,
              upload_fingerprint=NULL,revision=revision+1,updated=now() WHERE id=%s""",
              (encrypted["sha256"], encrypted["storage_target"], encrypted["storage_key"], old["id"]))
            db.execute("""INSERT INTO storage_gc(target_id,key) SELECT %s,%s WHERE NOT EXISTS
              (SELECT 1 FROM files WHERE storage_target=%s AND coalesce(storage_key,id::text)=%s)
              ON CONFLICT DO NOTHING""", (old["storage_target"], old["storage_key"] or str(old["id"]), old["storage_target"], old["storage_key"] or str(old["id"])))
        db.execute("SET LOCAL ROLE lumen_app")
        event(db, row["data_owner"], "file.removed", {"id": str(row["id"]), "family": str(row["family"])})
    return {"id": identity}


class MoveOut(BaseModel):
    file_id: UUID
    revision: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


@router.post("/assets/{identity}/move-out")
def move_out(identity: UUID, body: MoveOut, user=Depends(current_user)):
    asset_record(identity, user)
    output = file_record(body.file_id, user)
    access(user, output["data_owner"], True)
    with connection(user["id"]) as db:
        check_quota(db, output["data_owner"], 0)
        asset = db.execute("SELECT * FROM photo_locked_assets WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        row = db.execute("SELECT * FROM files f WHERE f.id=%s AND " + ELIGIBLE + " FOR SHARE", (body.file_id,)).fetchone()
        if not asset or asset["revision"] != body.revision + (1 if asset["trashed"] else 0) or not row or row["sha256"] != body.sha256 or row["author_id"] != user["id"]:
            raise HTTPException(409, "Das Ziel wurde inzwischen geändert. Das geschützte Foto bleibt erhalten.")
        with open_content(body.file_id) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != body.sha256:
                raise HTTPException(409, "Die Rückübertragung konnte nicht bestätigt werden. Das geschützte Foto bleibt erhalten.")
        if not asset["trashed"]:
            db.execute("UPDATE photo_locked_assets SET trashed=true,revision=revision+1 WHERE id=%s", (identity,))
    return {"id": body.file_id}
