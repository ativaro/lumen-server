"""Durable, bounded Drive chunks; Files remains responsible for the final version."""

import errno
import os
from contextlib import contextmanager
from pathlib import Path
import shutil
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from starlette.datastructures import Headers

from . import files
from .auth import current_user
from .content import access
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/uploads")
CHUNK = 4 * 1024**2


def upload_user(request: Request):
    if request.url.path.startswith("/bridge/"):
        user = device_user(request)
        require(user, "drive")
        return user
    return current_user(request)


def check_device(user):
    if "device_id" in user:
        require(user, "drive")


def principal(user):
    return user.get("device_id", user["id"])


class Upload(BaseModel):
    workspace: UUID
    name: str = Field(min_length=1, max_length=200)
    size: int = Field(ge=0, le=2**63 - 1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mime: str = Field(default="application/octet-stream", max_length=200, pattern=r"^[\w.+-]+/[\w.+-]+$")
    folder: UUID | None = None
    replaces: UUID | None = None
    revision: int | None = Field(default=None, ge=1)


def stage(identity):
    root = Path(os.getenv("LUMEN_DATA", ".runtime/data")) / "drive-uploads"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return root / str(identity)


def identity(user, workspace, request_id):
    return uuid5(principal(user), str(workspace) + ":" + str(request_id))


def result(row):
    return dict(
        id=row["id"], offset=row["received"], size=row["size"], completed=row["completed"], chunk_size=CHUNK
    )


def discard(key):
    path = stage(key)
    path.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reconcile():
    """Recover completed/orphan stages and release reservations from revoked devices."""
    with connection() as db:
        revoked = db.execute("""SELECT t.id FROM drive_uploads t WHERE NOT completed AND
            t.device_id<>t.user_id AND NOT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id
            WHERE d.id=t.device_id AND NOT d.revoked AND u.active AND 'drive'=ANY(d.capabilities))""").fetchall()
    for item in revoked:
        with connection() as db:
            key = item["id"]
            if not db.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)
            ).fetchone()["locked"]:
                continue
            discard(key)
            db.execute("DELETE FROM drive_uploads WHERE id=%s AND NOT completed", (key,))
    root = Path(os.getenv("LUMEN_DATA", ".runtime/data")) / "drive-uploads"
    if not root.exists():
        return
    for path in root.iterdir():
        try:
            key = UUID(path.name)
        except ValueError:
            continue
        with connection() as db:
            if not db.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)
            ).fetchone()["locked"]:
                continue
            row = db.execute("SELECT completed FROM drive_uploads WHERE id=%s", (key,)).fetchone()
            if row is None or row["completed"]:
                discard(key)


@contextmanager
def session(key, user):
    check_device(user)
    with connection() as db:
        if not db.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)
        ).fetchone()["locked"]:
            raise HTTPException(409, "Übertragung wird gerade verarbeitet. Bitte kurz warten.")
        row = db.execute(
            "SELECT * FROM drive_uploads WHERE id=%s AND user_id=%s AND device_id=%s",
            (key, user["id"], principal(user)),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Übertragung nicht gefunden.")
        access(user, row["workspace_id"], True)
        yield db, row


@router.post("/{request_id}")
def begin(request_id: UUID, body: Upload, user=Depends(upload_user)):
    check_device(user)
    access(user, body.workspace, True)
    reconcile()
    try:
        files.FolderName(name=body.name)
    except ValueError:
        raise HTTPException(422, "Ungültiger Dateiname.") from None
    if body.replaces and body.revision is None:
        raise HTTPException(422, "Ausgangsrevision fehlt.")
    key = identity(user, body.workspace, request_id)
    metadata = dict(body.model_dump(mode="json"), request_id=str(request_id))
    with connection() as db:
        if not db.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)
        ).fetchone()["locked"]:
            raise HTTPException(409, "Übertragung wird gerade verarbeitet. Bitte kurz warten.")
        old = db.execute("SELECT * FROM drive_uploads WHERE id=%s", (key,)).fetchone()
        if old:
            if old["metadata"] != metadata or old["user_id"] != user["id"]:
                raise HTTPException(409, "Anfragekennung bereits anders verwendet.")
            return result(old)
        with connection(user["id"]) as visible:
            files.check_folder(visible, body.workspace, body.folder)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(body.workspace),))
        pending = db.execute(
            "SELECT coalesce(sum(size),0) n FROM drive_uploads WHERE workspace_id=%s AND NOT completed",
            (body.workspace,),
        ).fetchone()["n"]
        files.check_quota(db, body.workspace, pending + body.size)
        count = db.execute(
            "SELECT count(*) n FROM drive_uploads WHERE device_id=%s AND NOT completed", (principal(user),)
        ).fetchone()["n"]
        if count >= 128:
            raise HTTPException(409, "Bitte zuerst laufende Übertragungen abschließen oder abbrechen.")
        row = db.execute(
            "INSERT INTO drive_uploads(id,user_id,device_id,workspace_id,size,metadata) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *",
            (key, user["id"], principal(user), body.workspace, body.size, Jsonb(metadata)),
        ).fetchone()
    return result(row)


@router.get("/{key}")
def status(key: UUID, user=Depends(upload_user)):
    with session(key, user) as (_, row):
        return result(row)


@router.put("/{key}")
async def append(key: UUID, request: Request, offset: int, user=Depends(upload_user)):
    check_device(user)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > CHUNK:
            raise HTTPException(413, "Übertragungsabschnitt zu groß.")
        data.extend(chunk)
    with session(key, user) as (db, row):
        if row["completed"] or offset != row["received"] or not data or offset + len(data) > row["size"]:
            raise HTTPException(409, "Übertragungsstand neu abfragen.")
        path = stage(key)
        if shutil.disk_usage(path.parent).free < len(data) + 64 * 1024**2:
            raise HTTPException(507, "Zwischenspeicher voll. Übertragung kann später fortgesetzt werden.")
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+b") as stream:
                if os.fstat(stream.fileno()).st_size < offset:
                    raise HTTPException(409, "Zwischenspeicher unvollständig. Übertragung neu starten.")
                stream.seek(offset)
                stream.write(data)
                stream.truncate()
                stream.flush()
                os.fsync(stream.fileno())
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError as error:
            if error.errno in (errno.ENOSPC, errno.EDQUOT):
                raise HTTPException(507, "Zwischenspeicher voll.") from None
            raise
        row = db.execute(
            "UPDATE drive_uploads SET received=%s,updated=now() WHERE id=%s RETURNING *",
            (offset + len(data), key),
        ).fetchone()
    return result(row)


@router.post("/{key}/finish")
async def finish(key: UUID, user=Depends(upload_user)):
    with session(key, user) as (db, row):
        if row["completed"]:
            discard(key)
            return files.file_record(key, user)
        if row["received"] != row["size"]:
            raise HTTPException(409, "Übertragung noch unvollständig.")
        meta = row["metadata"]
        path = stage(key)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | (os.O_CREAT if not row["size"] else 0), 0o600)
        upload = UploadFile(
            os.fdopen(fd, "rb"), filename=meta["name"], headers=Headers({"content-type": meta["mime"]})
        )
        saved = await files.accept_upload(
            upload,
            row["workspace_id"],
            UUID(meta["replaces"]) if meta["replaces"] else None,
            user,
            UUID(meta["folder"]) if meta["folder"] else None,
            UUID(meta["request_id"]),
            meta["revision"],
            meta["sha256"],
            staged=True,
        )
        db.execute("UPDATE drive_uploads SET completed=true,updated=now() WHERE id=%s", (key,))
    discard(key)
    return saved


@router.delete("/{key}")
def cancel(key: UUID, workspace: UUID | None = None, user=Depends(upload_user)):
    if workspace is not None:
        key = identity(user, workspace, key)
    with session(key, user) as (db, row):
        discard(key)
        db.execute("DELETE FROM drive_uploads WHERE id=%s", (key,))
    return {"cancelled": True, "completed": row["completed"]}
