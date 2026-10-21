"""Import a private native note once; source snapshots remain immutable file assets."""
import hashlib
import json
from pathlib import PurePosixPath
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb
from .content import event, personal_storage, public_document
from .db import connection
from .devices import device_user, require
from .files import immutable_file, open_content
from .note_sync import Change
from .storage import dedicated, storage_errors, target
from .sync_migration import reject_scope

router = APIRouter(prefix="/bridge/notes")

class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(max_length=200)
    data: str = Field(max_length=8192)
    archived: bool
    updated: float = Field(gt=0, lt=253402214400)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SourceAsset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=512)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def relative(self):
        path = PurePosixPath(self.path)
        if (len(path.parts) != 2 or path.parts[0] != "attachments" or str(path) != self.path
                or path.parts[1].startswith(".") or "\\" in self.path or "\0" in self.path):
            raise ValueError("Ungültiger ursprünglicher Anhangspfad.")
        return self


class NativeNote(Change):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def initial(self):
        if self.revision != 0 or self.deleted or not self.path:
            raise ValueError("Übernahme benötigt eine neue, nicht gelöschte Notiz mit Dateipfad.")
        return self


class Import(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: UUID
    original_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: NativeNote
    history: list[Snapshot] = Field(max_length=100)
    source_assets: list[SourceAsset] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def distinct(self):
        if len({item.id for item in self.history}) != len(self.history):
            raise ValueError("Doppelte Kennung in der Notizhistorie.")
        if len({item.path for item in self.source_assets}) != len(self.source_assets):
            raise ValueError("Doppelter ursprünglicher Anhangspfad.")
        return self


def _principal(db, user, storage):
    # Hold the current account, device grant and private destination through publication.
    with db.transaction():
        db.execute("RESET ROLE")
        allowed = db.execute("""SELECT 1 FROM users u JOIN devices d ON d.user_id=u.id
          JOIN workspaces w ON w.owner_id=u.id AND w.private
          JOIN memberships m ON m.user_id=u.id AND m.workspace_id=w.id
          WHERE u.id=%s AND u.active AND d.id=%s AND NOT d.revoked
          AND 'notes'=ANY(d.capabilities) AND d.permissions_revision=%s
          AND w.id=%s AND m.role='manager' FOR SHARE OF u,d,w,m""",
          (user["id"], user["device_id"], user["permissions_revision"], storage)).fetchone()
        db.execute("SET LOCAL ROLE lumen_app")
        if not allowed:
            raise HTTPException(403, "Die aktuelle Geräte- oder Kontofreigabe fehlt.")


def _note(db, identity, user, storage):
    return db.execute("""SELECT * FROM documents WHERE id=%s AND kind='note' AND NOT deleted
      AND workspace_id=%s AND author_id=%s FOR SHARE""", (identity, storage, user["id"])).fetchone()


def _assets(db, body, storage, size):
    snapshots = {body.original_sha256, *(item.sha256 for item in body.history)}
    checksums = snapshots | {item["sha256"] for item in body.note.assets} | {item.sha256 for item in body.source_assets}
    for checksum in sorted(checksums):
        identity = uuid5(storage, "note-asset:" + checksum)
        row = db.execute("""SELECT id,size,storage_target,sha256 FROM files
          WHERE id=%s AND workspace_id=%s AND purpose='note_asset' AND sha256=%s
          AND NOT trashed FOR SHARE""", (identity, storage, checksum)).fetchone()
        if not row:
            raise HTTPException(409, "Original, Historie und Anhänge zuerst vollständig übertragen.")
        limit = 1024**2 if checksum in snapshots else 16 * 1024**2
        size += row["size"]
        if row["size"] > limit or size > 32 * 1024**2:
            raise HTTPException(413, "Diese Notizübernahme überschreitet die Speichergrenze.")
        with storage_errors():
            dedicated(target(row["storage_target"]))
            with open_content(identity) as stream:
                raw = stream.read(limit + 1)
        if len(raw) != row["size"] or hashlib.sha256(raw).hexdigest() != checksum:
            raise HTTPException(409, "Eine übertragene Quelldatei stimmt nicht mit dem Manifest überein.")


@router.post("/{identity}/import")
def import_note(identity: UUID, body: Import, request: Request, user=Depends(device_user)):
    require(user, "notes")
    reject_scope(request)
    storage = personal_storage(user)
    manifest = body.model_dump(mode="json", exclude_unset=True)
    raw = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) > 2 * 1024**2:
        raise HTTPException(413, "Das Übernahmemanifest überschreitet 2 MiB.")
    fingerprint = hashlib.sha256(raw).hexdigest()
    with connection(user["id"]) as db:
        _principal(db, user, storage)
        from .memory_lifecycle import lock
        lock(db, storage)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("note-sync:" + str(storage),))
        receipt = db.execute("SELECT * FROM note_imports WHERE document_id=%s", (identity,)).fetchone()
        if receipt:
            if receipt["source_id"] != body.source_id or receipt["sha256"] != fingerprint:
                raise HTTPException(409, "Diese Übernahme wurde bereits mit anderem Inhalt bestätigt.")
            row = _note(db, identity, user, storage)
            if not row:
                raise HTTPException(409, "Die übernommene Notiz ist nicht mehr verfügbar.")
            return {"manifest": manifest, "note": public_document(row)}
        if db.execute("SELECT 1 FROM documents WHERE id=%s", (identity,)).fetchone():
            raise HTTPException(409, "Vorhandene Notiz zuerst ausdrücklich zuordnen; nichts wurde überschrieben.")
        _assets(db, body, storage, len(raw))
        if db.execute("SELECT count(*) n FROM documents WHERE workspace_id=%s AND kind='note'", (storage,)).fetchone()["n"] >= 5000:
            raise HTTPException(413, "Maximal 5000 Notizen an diesem Speicherziel.")
        # Payload and history bytes stay on the explicitly configured external app store.
        with storage_errors():
            dedicated(target(category="app_data"))
        archive = immutable_file(uuid5(identity, "native-import:" + str(body.source_id)), storage, user,
                                 "Lumen Notes Übernahmemanifest", raw, "application/json",
                                 purpose="note_asset", transaction=db)
        row = db.execute("""INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path,note_assets)
          VALUES(%s,%s,%s,'note',%s,%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *""",
          (identity, storage, user["id"], body.note.title, body.note.body, body.note.path,
           Jsonb(body.note.assets))).fetchone()
        if not row:
            raise HTTPException(409, "Diese Notizkennung ist bereits vergeben.")
        db.execute("INSERT INTO note_imports(user_id,document_id,source_id,sha256,manifest_file_id) VALUES(%s,%s,%s,%s,%s)",
                   (user["id"], identity, body.source_id, fingerprint, archive["id"]))
        event(db, storage, "document.changed", {"id": str(identity), "kind": "note", "revision": row["revision"]})
        return {"manifest": manifest, "note": public_document(row)}


@router.get("/{identity}/import")
def read_import(identity: UUID, request: Request, user=Depends(device_user)):
    require(user, "notes")
    reject_scope(request)
    storage = personal_storage(user)
    with connection(user["id"]) as db:
        _principal(db, user, storage)
        row = _note(db, identity, user, storage)
        receipt = db.execute("SELECT * FROM note_imports WHERE document_id=%s", (identity,)).fetchone()
        if not row or not receipt:
            raise HTTPException(404, "Notizübernahme nicht gefunden oder nicht mehr freigegeben.")
        with storage_errors():
            with open_content(receipt["manifest_file_id"]) as stream:
                raw = stream.read(2 * 1024**2)
        if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
            raise HTTPException(409, "Das gespeicherte Übernahmemanifest stimmt nicht überein.")
        return {"manifest": json.loads(raw), "note": public_document(row)}
