"""Durable, bounded Drive chunks; Files remains responsible for the final version."""

import errno
import hashlib
import json
import os
from contextlib import contextmanager, nullcontext
from pathlib import Path
import shutil
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field, ConfigDict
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
    user=current_user(request)
    if user.get('device_kind')=='mobile':
        user={**user,'upload_approval':request.headers.get('X-Lumen-Upload-Approval')}
    return user


def check_device(user):
    if "device_id" in user:
        require(user, "drive")


def principal(user):
    return user["id"] if user.get("device_kind") == "mobile" else user.get("device_id", user["id"])


class Upload(BaseModel):
    model_config = ConfigDict(extra="allow")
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


def check_staging(db, additional=0):
    """Reserve whole uploads across users, on the filesystem that holds the stage."""
    root = stage(UUID(int=0)).parent
    for resource in ('drive-staging', 'filesystem:' + str(root.stat().st_dev)):
        if not db.execute(
            'SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok', (resource,)
        ).fetchone()['ok']:
            raise HTTPException(503, 'Zwischenspeicher ist beschäftigt. Bitte erneut versuchen.')
    pending = db.execute(
        'SELECT coalesce(sum(size),0) reserved, coalesce(sum(size-received),0) remaining '
        'FROM drive_uploads WHERE NOT completed'
    ).fetchone()
    stats = shutil.disk_usage(root)
    budget = int(os.getenv('LUMEN_DRIVE_STAGE_BUDGET_BYTES', str(10 * 1024**3)))
    reserve_bytes = int(os.getenv('LUMEN_DRIVE_STAGE_RESERVE_BYTES', str(10 * 1024**3)))
    percent = int(os.getenv('LUMEN_DRIVE_STAGE_RESERVE_PERCENT', '10'))
    if budget < 0 or reserve_bytes < 0 or not 0 <= percent <= 90:
        raise HTTPException(503, 'Ungültige Zwischenspeichergrenzen. Serverkonfiguration prüfen.')
    reserve = max(reserve_bytes, stats.total * percent // 100)
    if pending['reserved'] + additional > budget or stats.free - pending['remaining'] - additional < reserve:
        raise HTTPException(507, 'Zwischenspeicherreserve oder Budget erreicht. Übertragung kann später fortgesetzt werden.')


def identity(user, owner, request_id):
    return uuid5(principal(user), str(owner) + ":" + str(request_id))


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


def legacy_session(row, user):
    metadata = row["metadata"]
    return bool({"workspace", "workspace_id"} & set(metadata)) or row["id"] != identity(
        user, row["data_owner"], UUID(metadata["request_id"]))


def assert_destination(row,user,db=None):
    if legacy_session(row, user):
        from .drive_binding_migration import authorize_resume
        if user.get('device_kind')=='mobile':
            from .mobile_upload_migration import authorize_resume
        if db is None:
            with connection(user["id"]) as visible:
                authorize_resume(visible, row, user)
        else:
            authorize_resume(db, row, user)
        return
    metadata=row["metadata"]
    destination=files.upload_destination(user, UUID(metadata["folder"]) if metadata.get("folder") else None, UUID(metadata["replaces"]) if metadata.get("replaces") else None)
    if destination!=row["data_owner"]:
        raise HTTPException(409,"Die Freigabe des Uploadziels wurde geändert.")


@contextmanager
def session(key, user, *, destination_write=True, hold_mobile_authority=False):
    check_device(user)
    # A chunk fsync cannot roll back; keep its current Mobile approval locked through commit.
    with (connection(user['id']) if hold_mobile_authority and user.get('device_kind')=='mobile' else nullcontext()) as visible, connection() as db:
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
        if destination_write:
            assert_destination(row,user,visible)
        yield db, row
        if visible is not None and legacy_session(row,user):
            assert_destination(row,user,visible)


@router.post("/{request_id}")
def begin(request_id: UUID, body: Upload, user=Depends(upload_user)):
    check_device(user)
    from .sync_migration import legacy_model_scope
    legacy_model_scope(body, user)
    reconcile()
    try:
        files.FolderName(name=body.name)
    except ValueError:
        raise HTTPException(422, "Ungültiger Dateiname.") from None
    if body.replaces and body.revision is None:
        raise HTTPException(422, "Ausgangsrevision fehlt.")
    metadata = dict(body.model_dump(mode="json"), request_id=str(request_id))
    with connection() as db:
        # One intent cannot be redirected after an uncertain response or folder change.
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,1))", (f"drive-request:{principal(user)}:{request_id}",))
        previous = db.execute("SELECT * FROM drive_uploads WHERE user_id=%s AND device_id=%s AND metadata->>'request_id'=%s LIMIT 2", (user["id"], principal(user), str(request_id))).fetchall()
        if previous:
            if len(previous) != 1 or previous[0]["metadata"] != metadata:
                raise HTTPException(409, "Anfragekennung bereits anders verwendet.")
            assert_destination(previous[0],user)
            return result(previous[0])
        destination = files.upload_destination(user, body.folder, body.replaces)
        key = identity(user, destination, request_id)
        from .drive_binding_migration import validate_upload
        fingerprint = hashlib.sha256(json.dumps([str(destination),body.name,str(body.folder),str(body.replaces),body.revision,body.sha256]).encode()).hexdigest()
        validate_upload(db,user,key,fingerprint)
        if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) locked", (str(key),)).fetchone()["locked"]:
            raise HTTPException(409, "Übertragung wird gerade verarbeitet. Bitte kurz warten.")
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(destination),))
        with connection(user["id"]) as visible:
            files.check_folder(visible, destination, body.folder)
            if body.replaces:
                previous = visible.execute(
                    "SELECT revision,folder_id,data_owner FROM files WHERE id=%s AND current AND NOT trashed AND purpose='user'",
                    (body.replaces,),
                ).fetchone()
                if not previous or (previous['revision'], previous['folder_id'], previous['data_owner']) != (
                    body.revision, body.folder, destination
                ):
                    raise HTTPException(409, 'Die zu ersetzende Datei wurde inzwischen geändert. Originalübertragung und Zuordnung zuerst prüfen.')
        pending = db.execute(
            "SELECT coalesce(sum(size),0) n FROM drive_uploads WHERE data_owner=%s AND NOT completed",
            (destination,),
        ).fetchone()["n"]
        files.check_quota(db, destination, pending + body.size)
        count = db.execute(
            "SELECT count(*) n FROM drive_uploads WHERE device_id=%s AND NOT completed", (principal(user),)
        ).fetchone()["n"]
        if count >= 128:
            raise HTTPException(409, "Bitte zuerst laufende Übertragungen abschließen oder abbrechen.")
        check_staging(db, body.size)
        row = db.execute(
            "INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,metadata) VALUES(%s,%s,%s,%s,%s,%s) RETURNING *",
            (key, user["id"], principal(user), destination, body.size, Jsonb(metadata)),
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
    with session(key, user, hold_mobile_authority=True) as (db, row):
        if row["completed"] or offset != row["received"] or not data or offset + len(data) > row["size"]:
            raise HTTPException(409, "Übertragungsstand neu abfragen.")
        check_staging(db)
        path = stage(key)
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
            return files.metadata(key, user)
        if row["received"] != row["size"]:
            raise HTTPException(409, "Übertragung noch unvollständig.")
        if user.get('device_kind')=='mobile' and legacy_session(row,user):
            from .mobile_upload_migration import completed_upload
            with connection(user['id']) as visible:
                saved=completed_upload(visible,row)
        else:
            from .drive_binding_migration import completed_upload
            saved=completed_upload(db,row)
        if saved is not None:
            db.execute("UPDATE drive_uploads SET completed=true,updated=now() WHERE id=%s", (key,))
            discard(key)
            return files.metadata(key, user)
        meta = row["metadata"]
        path = stage(key)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | (os.O_CREAT if not row["size"] else 0), 0o600)
        upload = UploadFile(
            os.fdopen(fd, "rb"), filename=meta["name"], headers=Headers({"content-type": meta["mime"]})
        )
        def authorize(visible):
            with connection() as staged:
                current = staged.execute(
                    "SELECT * FROM drive_uploads WHERE id=%s AND user_id=%s AND device_id=%s",
                    (key, user["id"], principal(user)),
                ).fetchone()
            if not current or (current["metadata"], current["data_owner"], current["size"]) != (
                    row["metadata"], row["data_owner"], row["size"]):
                raise HTTPException(409, "Die Originalübertragung wurde geändert.")
            assert_destination(current, user, visible)

        await files.accept_upload(
            upload,
            row["data_owner"],
            UUID(meta["replaces"]) if meta["replaces"] else None,
            user,
            UUID(meta["folder"]) if meta["folder"] else None,
            UUID(meta["request_id"]),
            meta["revision"],
            meta["sha256"],
            staged=True,
            transfer_id=key,
            authorize=authorize,
        )
        db.execute("UPDATE drive_uploads SET completed=true,updated=now() WHERE id=%s", (key,))
    discard(key)
    return files.metadata(key, user)


@router.delete("/{key}")
def cancel(key: UUID, request: Request, user=Depends(upload_user)):
    from .sync_migration import legacy_query_scope
    legacy_query_scope(request, user, True)
    with session(key, user, destination_write=False) as (db, row):
        discard(key)
        db.execute("DELETE FROM drive_uploads WHERE id=%s", (key,))
    return {"cancelled": True, "completed": row["completed"]}


from .mobile_upload_migration import review as review_mobile_upload,adopt as adopt_mobile_upload
router.add_api_route('/{request_id}/review',review_mobile_upload,methods=['POST'])
router.add_api_route('/{request_id}/adopt',adopt_mobile_upload,methods=['POST'])
