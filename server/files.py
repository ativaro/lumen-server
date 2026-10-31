from contextlib import contextmanager, nullcontext
import errno
import hashlib
import json
import os
import io
import tempfile
import stat
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.errors import UniqueViolation, InsufficientPrivilege
from psycopg.pq import TransactionStatus
from fastapi import APIRouter, Depends, HTTPException, UploadFile, Form, Query, Request
from starlette.concurrency import run_in_threadpool
from .auth import current_user
from .content import access, event, personal_owner
from .db import connection
from .storage import Objects, target as storage_target, _register_publication, _publication_lock

router = APIRouter(prefix="/api")


def hide_photos(user):
    return user.get('device_kind') == 'mobile' and 'photos' not in user.get('capabilities', [])


def lock_upload(db, user, area='drive'):
    if user.get('desktop_app') == 'code':
        from .code_app_access import request
        with request(db, user):
            try:
                for name in (area, 'artifacts'):
                    db.execute('SELECT lumen_lock_code_area(%s,%s)', (user['device_id'], name))
            except InsufficientPrivilege:
                raise HTTPException(403, 'Dateianhänge sind für dieses Code-Gerät nicht freigegeben.') from None
    else:
        from .mobile_devices import lock
        lock(db, user, area)


def mobile_folder_access(db, user, owner, folder):
    if user.get('device_kind') != 'mobile':
        return
    from .mobile_devices import lock
    photo = db.execute('SELECT lumen_photo_contains(%s,%s) AS photo', (owner, folder)).fetchone()['photo']
    lock(db, user, 'photos' if photo else 'drive')


def mobile_list_access(db,user):
    if user.get('device_kind')=='mobile':
        from .mobile_devices import lock
        lock(db,user,'drive')
        if 'photos' in user.get('capabilities',[]):lock(db,user,'photos')


def storage():
    root = Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "files"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


@router.get("/files")
def files(
    name: str | None = Query(None, max_length=200),
    user=Depends(current_user),
    trash: bool = False,
    folder: UUID | None = None,
    destination: bool = False,
):
    owner = upload_destination(user, folder) if destination else None
    with connection(user["id"]) as db:
        rows = db.execute(
            """SELECT f.*,(coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write, EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family
            AND v.user_id=%s) AS favorite FROM files f
            WHERE (%s::lumen_data_owner IS NULL OR data_owner=%s) AND purpose='user' AND current AND trashed=%s
            AND (%s::text IS NULL OR name=%s)
            AND (%s::uuid IS NULL OR folder_id=%s)
            AND (NOT %s OR folder_id IS NOT DISTINCT FROM %s::uuid)
            AND (NOT %s OR NOT lumen_photo_contains(f.data_owner,f.folder_id))
            ORDER BY updated DESC LIMIT 1000""",
            (user["id"], owner, owner, trash, name, name, folder, folder, destination, folder, hide_photos(user)),
        ).fetchall()

    return [public_file(row) for row in rows]


def search(user, query="", offset=0, *, destination=None, folder=None):
    """Search names and prepared text under current file and conversation permissions."""
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    from .context import file_audience_storages
    with connection(user["id"]) as db:
        mobile_list_access(db,user)
        allowed = file_audience_storages(db, destination)
        rows = db.execute(
            """SELECT id,name,mime,size,version,revision,folder_id,updated FROM files
            WHERE current AND NOT trashed AND purpose='user' AND (%s::lumen_data_owner[] IS NULL OR data_owner=ANY(%s::lumen_data_owner[]))
            AND (name ILIKE %s OR id IN(SELECT s.file_id FROM document_sections s
                 WHERE s.search @@ websearch_to_tsquery('simple',%s)))
            AND (%s::uuid IS NULL OR folder_id=%s)
            AND (NOT %s OR NOT lumen_photo_contains(data_owner,folder_id)) ORDER BY updated DESC,id LIMIT 50 OFFSET %s""",
            (allowed, allowed, pattern, query, folder, folder, hide_photos(user), offset),
        ).fetchall()
        from .document_index import matches
        passages=matches(db,[row["id"] for row in rows],query) if query and rows else {}
        return [dict(row, open_url=f"/?app=reader&file={row['id']}",
            download_url=f"/api/files/{row['id']}/content", matches=passages.get(row['id'],[])) for row in rows]


class FolderName(BaseModel):
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        value = value.strip()
        if not value or value in (".", "..") or any(ord(c) < 32 or c in "/\\" for c in value):
            raise ValueError("Ungültiger Name")
        return value


class CreateFolder(FolderName):
    id: UUID | None = None
    parent_id: UUID | None = None


def upload_name(value):
    return FolderName(name=Path((value or "Datei").replace("\\", "/")).name[:200]).name


def upload_fingerprint(owner, name, folder, replaces, revision, sha256):
    return hashlib.sha256(json.dumps([str(owner), upload_name(name), str(folder),
        str(replaces), revision, sha256]).encode()).hexdigest()


def staged_upload_mime(db, owner, folder, name, mime):
    from .photo_formats import normalize_mime
    normalized = normalize_mime(name, mime)
    if folder and normalized and db.execute("SELECT lumen_photo_contains(%s,%s) yes", (owner,folder)).fetchone()["yes"]:
        return normalized
    return mime


class FileEdit(FolderName):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    folder_id: UUID | None = None
    trashed: bool = False


def check_folder(db, owner, folder, *, existing=False):
    if not folder:
        return
    # Only an already authorized file's stored parent may be checked without exposing it.
    with db.transaction(force_rollback=True):
        if existing:db.execute("RESET ROLE")
        row=db.execute("SELECT 1 FROM file_folders WHERE id=%s AND data_owner=%s AND NOT trashed",(folder,owner)).fetchone()
    if not row:
        raise HTTPException(404,"Ordner nicht gefunden.")


def upload_access(db, owner, *, folder=None, replaces=None):
    from .drive_sharing import write_access
    if replaces:
        row=db.execute("SELECT data_owner,folder_id FROM files WHERE id=%s AND purpose='user' AND current AND NOT trashed",(replaces,)).fetchone()
        if not row or row["data_owner"]!=owner:
            raise HTTPException(404,"Die zu ersetzende Datei ist nicht verfügbar.")
        write_access(db,owner,file=replaces)
        if folder==row["folder_id"]:
            return
    write_access(db,owner,folder=folder)


def upload_destination(user, folder=None, replaces=None, legacy=None):
    with connection(user["id"]) as db:
        previous=db.execute("SELECT data_owner,folder_id FROM files WHERE id=%s AND purpose='user' AND current AND NOT trashed",(replaces,)).fetchone() if replaces else None
        if replaces and not previous:
            raise HTTPException(404,"Die zu ersetzende Datei ist nicht verfügbar.")
        scope=previous["data_owner"] if previous else None
        if folder and (not previous or folder!=previous["folder_id"]):
            row=db.execute("SELECT data_owner FROM file_folders WHERE id=%s AND NOT trashed",(folder,)).fetchone()
            if not row:
                raise HTTPException(404,"Zielordner nicht gefunden.")
            mobile_folder_access(db, user, row['data_owner'], folder)
            if scope is not None and row["data_owner"]!=scope:
                raise HTTPException(409,"Die Datei und der Zielordner sind unterschiedlich freigegeben.")
            scope=row["data_owner"]
        scope=scope or personal_owner(user)
        upload_access(db,scope,folder=previous["folder_id"] if previous and folder is None else folder,replaces=replaces)
    if legacy is not None and legacy!=scope:
        raise HTTPException(409,"Die alte Übertragung benötigt einen ausdrücklich gewählten Zielordner. Sie wurde nicht umgeleitet.")
    return scope


def staged_upload_access(db, stage, user, *, verified_receipt=None):
    """Authorize the original destination or this exact transfer's published version."""
    from .drive_sharing import write_access
    meta = stage["metadata"]
    owner = stage["data_owner"]
    folder = UUID(meta["folder"]) if meta.get("folder") else None
    replaces = UUID(meta["replaces"]) if meta.get("replaces") else None
    if user.get("device_kind") == "mobile":
        from .mobile_upload_migration import authority
        authority(db, user)
    if "device_id" in user and user.get("device_kind") != "mobile":
        current = db.execute("SELECT * FROM lumen_drive_migration_upload(%s,%s)",
            (stage["id"],user["device_id"])).fetchone()
        if not current or (current["data_owner"],current["metadata"]) != (owner,meta):
            raise HTTPException(403, "Die ursprüngliche Gerätefreigabe ist nicht mehr verfügbar.")
    photo = user.get("device_kind") == "mobile" and db.execute(
        "SELECT lumen_photo_contains(%s,%s) yes", (owner,folder)).fetchone()["yes"]
    lock_upload(db, user, "photos" if photo else "drive")
    saved = db.execute("SELECT * FROM files WHERE id=%s FOR SHARE", (stage["id"],)).fetchone()
    if saved is None:
        if stage["completed"]:
            raise HTTPException(404, "Die hochgeladene Datei ist nicht mehr verfügbar.")
        check_folder(db, owner, folder, existing=bool(replaces))
        mobile_folder_access(db, user, owner, folder)
        upload_access(db, owner, folder=folder, replaces=replaces)
        return
    # A replacement makes its parent noncurrent in this transaction. Only the saved
    # transfer ID, original bytes/metadata and exact parent lineage may cross that boundary.
    name = upload_name(meta["name"])
    fingerprints = {upload_fingerprint(value, name, folder, replaces, meta.get("revision"), meta["sha256"])
        for value in (owner, meta.get("workspace"), meta.get("workspace_id")) if value is not None}
    if (verified_receipt is not None and verified_receipt == saved
            and not (meta.get("workspace") or meta.get("workspace_id"))):
        # Historical scope-free Mobile receipts are byte checked and their full snapshot
        # is bound to the explicit approval; their original hash cannot be reconstructed.
        fingerprints.add(saved["upload_fingerprint"])
    mime = staged_upload_mime(db, owner, folder, meta["name"], meta["mime"])
    if (saved["data_owner"] != owner or saved["author_id"] != stage["user_id"]
            or saved["purpose"] != "user" or not saved["current"] or saved["trashed"]
            or any(saved[key] != meta[key] for key in ("size", "sha256")) or saved["name"] != name
            or saved["size"] != stage["size"] or saved["mime"] != mime
            or saved["upload_fingerprint"] not in fingerprints):
        raise HTTPException(409, "Das ursprüngliche Upload-Receipt wurde verändert.")
    moved = False
    if saved["folder_id"] != folder:
        from fastapi.encoders import jsonable_encoder
        from psycopg.types.json import Jsonb
        moved = bool(db.execute("""SELECT 1 FROM drive_binding_receipts WHERE user_id=%s
            AND result->>'applied'='true' AND result->'files' @> %s LIMIT 1""",
            (user["id"], Jsonb([jsonable_encoder(public_file(saved))]))).fetchone())
        if not moved:
            raise HTTPException(409, "Die ursprüngliche Dateizuordnung wurde verändert.")
    if replaces:
        previous = db.execute("SELECT * FROM files WHERE id=%s FOR SHARE", (replaces,)).fetchone()
        if (not previous or previous["data_owner"] != owner or previous["purpose"] != "user"
                or previous["current"] or previous["trashed"] or previous["family"] != saved["family"]
                or previous["version"] + 1 != saved["version"] or previous["name"] != name
                or previous["folder_id"] != saved["folder_id"]
                or (meta.get("revision") is not None and previous["revision"] != meta["revision"] + int(moved))):
            raise HTTPException(409, "Die ursprüngliche Dateiversion wurde verändert.")
    elif saved["family"] != saved["id"] or saved["version"] != 1:
        raise HTTPException(409, "Das ursprüngliche Upload-Receipt gehört zu einer anderen Version.")
    check_folder(db, owner, saved["folder_id"], existing=True)
    mobile_folder_access(db, user, owner, saved["folder_id"])
    write_access(db, owner, file=saved["id"])
    return saved


def public_file(row):
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


@router.get("/file-folders")
def folders(user=Depends(current_user)):
    return list_folders(user)


def list_folders(user, *, destination=None):
    from .context import file_audience_storages
    with connection(user["id"]) as db:
        mobile_list_access(db,user)
        allowed = file_audience_storages(db, destination)
        rows = db.execute("""SELECT d.*,(coalesce(lumen_data_role(d.data_owner) IN ('manager','editor'),false) OR d.id IN(SELECT id FROM lumen_drive_shared_folders(true))) AS can_write,
            (SELECT count(*) FROM files f WHERE f.folder_id=d.id AND f.purpose='user' AND f.current AND NOT f.trashed) AS count
            FROM file_folders d WHERE NOT trashed AND (%s::lumen_data_owner[] IS NULL OR d.data_owner=ANY(%s::lumen_data_owner[]))
            AND (NOT %s OR NOT lumen_photo_contains(d.data_owner,d.id)) ORDER BY name,id""", (allowed,allowed,hide_photos(user))).fetchall()
    return [public_file(row) for row in rows]


@router.get("/file-destinations")
def destinations(file: list[UUID] = Query(default=[], max_length=1000), folder: UUID | None = None, library: UUID | None = None, personal: bool = False, user=Depends(current_user)):
    with connection(user["id"]) as db:
        scopes = set()
        if library:
            if hide_photos(user):
                raise HTTPException(403, 'Photos ist für dieses Gerät nicht freigegeben.')
            from .photo_library import library_record
            scopes.add(library_record(db, library)["data_owner"])
        for identity in set(file):
            row = db.execute("SELECT data_owner FROM files WHERE id=%s AND purpose='user' AND current AND (NOT %s OR NOT lumen_photo_contains(data_owner,folder_id))", (identity,hide_photos(user))).fetchone()
            if not row:
                raise HTTPException(404, "Datei nicht verfügbar.")
            scopes.add(row["data_owner"])
        if folder:
            row = db.execute("SELECT data_owner FROM file_folders WHERE id=%s AND NOT trashed AND (NOT %s OR NOT lumen_photo_contains(data_owner,id))", (folder,hide_photos(user))).fetchone()
            if not row:
                raise HTTPException(404, "Ordner nicht verfügbar.")
            scopes.add(row["data_owner"])
        if len(scopes) > 1:
            return []
        scope = personal_owner(user) if personal else next(iter(scopes), None)
        rows = db.execute("""SELECT *,true AS can_write FROM file_folders WHERE NOT trashed
            AND lumen_drive_folder_write(data_owner,id) AND (%s::lumen_data_owner IS NULL OR data_owner=%s)
            AND (NOT %s OR NOT lumen_photo_contains(data_owner,id)) ORDER BY name,id""", (scope, scope,hide_photos(user))).fetchall()
    return [public_file(row) for row in rows]


@router.post("/file-folders")
def new_folder(body: "CreateFolder", user=Depends(current_user)):
    from .drive_folders import create
    target = upload_destination(user, folder=body.parent_id)
    return public_file({**create(body, target, user), "can_write": True})


@router.get("/files-storage")
def usage(user=Depends(current_user)):
    owner = None
    with connection(user["id"]) as db:
        row = db.execute(
            """SELECT coalesce(sum(size),0) AS used,
            coalesce(sum(size) FILTER(WHERE purpose='user'),0) AS files,
            coalesce(sum(size) FILTER(WHERE purpose!='user'),0) AS application
            FROM files WHERE (%s::lumen_data_owner IS NULL OR data_owner=%s)""",
            (owner, owner),
        ).fetchone()
        knowledge = db.execute(
            "SELECT coalesce(sum(octet_length(body)),0) AS n FROM documents WHERE (%s::lumen_data_owner IS NULL OR data_owner=%s) AND NOT deleted",
            (owner, owner),
        ).fetchone()["n"]
    with connection() as db:
        backups = db.execute(
            "SELECT coalesce(sum(b.size),0) AS n FROM storage_backup_objects b JOIN devices d ON d.id=b.device_id WHERE d.user_id=%s",
            (user["id"],),
        ).fetchone()["n"]
        legacy = db.execute(
            "SELECT 1 FROM devices WHERE user_id=%s AND backup_target='local-backup' LIMIT 1", (user["id"],)
        ).fetchone()
    return {
        **row,
        "knowledge": knowledge,
        "cache": cache_usage(user["id"], owner) if owner else None,
        "backups": backups,
        "backups_complete": not bool(legacy),
        "limit": 0 if owner is None else int(os.getenv("LUMEN_USER_QUOTA_BYTES", str(10 * 1024**3))),
    }


def cache_usage(user_id, owner):
    # bounded metadata scan; return unknown rather than block on a huge engine cache.
    root = (
        Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "engines" / str(user_id) / str(owner)
    )
    if any(path.is_symlink() for path in (root, root.parent, root.parent.parent)):
        return None
    total, count = 0, 0
    try:
        for path in (root / "cache", root / "tmp", root / "setup" / "cache", root / "setup" / "tmp"):
            if path.is_symlink() or path.parent.is_symlink():
                return None
            if not path.exists():
                continue

            def failed(error):
                raise error

            for directory, dirs, names, fd in os.fwalk(path, follow_symlinks=False, onerror=failed):
                count += len(dirs) + len(names)
                if count > 10000:
                    return None
                for name in names:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        total += info.st_size
    except OSError:
        return None
    return total


@router.patch("/files/{identity}")
def edit_file(identity: UUID, body: FileEdit, user=Depends(current_user)):
    row = file_record(identity, user)
    user_file(row)
    from .drive_sharing import write_access
    with connection(user["id"]) as db:
        write_access(db,row["data_owner"],file=identity)
    try:
        with connection(user["id"]) as db:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(row["data_owner"]),))
            write_access(db,row["data_owner"],file=identity)
            row = db.execute("SELECT * FROM files WHERE id=%s FOR UPDATE", (identity,)).fetchone()
            if not row or not row["current"] or row["revision"] != body.revision:
                raise HTTPException(409, "Die Datei wurde inzwischen geändert. Bitte neu laden.")
            if body.folder_id != row["folder_id"]:
                write_access(db,row["data_owner"],folder=body.folder_id)
                mobile_folder_access(db, user, row['data_owner'], body.folder_id)
            mobile_folder_access(db, user, row['data_owner'], row['folder_id'])
            check_folder(db,row["data_owner"],body.folder_id,existing=body.folder_id==row["folder_id"])
            db.execute(
                """UPDATE files SET name=%s,folder_id=%s,trashed=%s,revision=revision+1,updated=now()
                WHERE data_owner=%s AND family=%s""",
                (body.name, body.folder_id, body.trashed, row["data_owner"], row["family"]),
            )
            kind = (
                "file.restored"
                if row["trashed"] and not body.trashed
                else "file.trashed"
                if body.trashed
                else "file.updated"
            )
            event(db, row["data_owner"], kind, {"id": str(identity), "family": str(row["family"]),
                "folder_id": str(body.folder_id) if body.folder_id else None,
                "previous_folder_id": str(row["folder_id"]) if row["folder_id"] else None})
            return public_file({**db.execute("SELECT * FROM files WHERE id=%s", (identity,)).fetchone(), "can_write": True})
    except UniqueViolation:
        raise HTTPException(409, "Im Zielordner existiert bereits eine Datei mit diesem Namen.") from None


class Favorite(BaseModel):
    favorite: bool


@router.put("/files/{identity}/favorite")
def favorite(identity: UUID, body: Favorite, user=Depends(current_user)):
    row = file_record(identity, user)
    user_file(row)
    with connection(user["id"]) as db:
        if body.favorite:
            db.execute(
                "INSERT INTO file_favorites(user_id,family,data_owner) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (user["id"], row["family"], row["data_owner"]),
            )
        else:
            db.execute(
                "DELETE FROM file_favorites WHERE user_id=%s AND family=%s", (user["id"], row["family"])
            )
    return {"favorite": body.favorite}


@router.post("/files")
async def upload(
    request: Request,
    file: UploadFile,
    replaces: UUID | None = Form(None),
    user=Depends(current_user),
    folder: UUID | None = Form(None),
    request_id: UUID | None = Form(None),
    expected_revision: int | None = Form(None),
    sha256: str | None = Form(None),
    photos: bool = Form(False),
):
    try:
        from .sync_migration import legacy_form_scope
        await legacy_form_scope(request, user)
        owner = upload_destination(user, folder, replaces)
    except BaseException:
        await file.close()
        raise
    return public_file({**await accept_upload(file, owner, replaces, user, folder, request_id, expected_revision, sha256, photos), "can_write": True})


async def accept_upload(file, owner, replaces, user, folder=None, request_id=None,
                        expected_revision=None, sha256=None, photos=False, *, staged=False, legacy_root=False, authorize=None, transfer_id=None):
    if transfer_id is not None:
        if not staged or not isinstance(transfer_id, UUID) or not callable(authorize):
            await file.close()
            raise ValueError("An existing staged transfer and publication guard are required.")
        from .drive_uploads import principal
        with connection() as db:
            transfer = db.execute("""SELECT * FROM drive_uploads WHERE id=%s AND user_id=%s
                AND device_id=%s AND data_owner=%s AND metadata->>'request_id'=%s""",
                (transfer_id,user["id"],principal(user),owner,str(request_id))).fetchone()
            if not transfer or transfer["metadata"].get("sha256") != sha256:
                await file.close()
                raise HTTPException(409, "Die vorhandene Originalübertragung stimmt nicht überein.")
        try:
            with connection(user["id"]) as visible:
                authorize(visible)
        except BaseException:
            await file.close()
            raise
    if user.get('device_kind') == 'mobile' and isinstance(request_id, UUID):
        with connection() as slot:
            key = f'mobile-upload:{user["id"]}:{owner}:{request_id}'
            if not slot.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok', (key,)).fetchone()['ok']:
                await file.close()
                raise HTTPException(503, 'Diese Übertragung läuft bereits. Bitte erneut versuchen.')
            return await _accept_upload(file, owner, replaces, user, folder, request_id, expected_revision, sha256, photos, staged=staged, legacy_root=legacy_root, authorize=authorize, transfer_id=transfer_id)
    if isinstance(request_id, UUID):
        identity = transfer_id or uuid5(user.get('device_id',user['id']),str(owner)+':'+str(request_id))
        with connection() as slot:
            if not slot.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,1)) ok',('file-upload:'+str(identity),)).fetchone()['ok']:
                await file.close()
                raise HTTPException(409, 'Diese Dateiübertragung wird gerade verarbeitet. Erneut versuchen.')
            return await _accept_upload(file, owner, replaces, user, folder, request_id, expected_revision, sha256, photos, staged=staged, legacy_root=legacy_root, authorize=authorize, transfer_id=transfer_id)
    return await _accept_upload(file, owner, replaces, user, folder, request_id, expected_revision, sha256, photos, staged=staged, legacy_root=legacy_root, authorize=authorize, transfer_id=transfer_id)


@contextmanager
def _publication(db, destination, identity):
    """The caller owns metadata/commit; a separate committed marker survives rollback."""
    if db.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("Eine aktive Veröffentlichungstransaktion ist erforderlich.")
    key = str(identity)
    with connection() as marker:
        if marker.execute('SELECT 1 FROM files WHERE id=%s', (identity,)).fetchone():
            raise HTTPException(409, "Diese Dateikennung ist bereits belegt.")
        _register_publication(marker, destination['id'], key)
    with _publication_lock(db, destination['id'], key):
        yield
        db.execute('RESET ROLE')
        if not db.execute('SELECT 1 FROM files WHERE id=%s AND storage_target=%s AND coalesce(storage_key,id::text)=%s',
                          (identity, destination['id'], key)).fetchone():
            raise RuntimeError("Die Ergebnisdatei wurde nicht veröffentlicht.")
        db.execute('DELETE FROM storage_gc WHERE target_id=%s AND key=%s', (destination['id'], key))


async def _accept_upload(file, owner, replaces, user, folder=None, request_id=None,
                         expected_revision=None, sha256=None, photos=False, *, staged=False, legacy_root=False, authorize=None, transfer_id=None):
    folder = folder if isinstance(folder, UUID) else None
    photos = photos is True
    from .photo_formats import normalize_mime
    photo_mime = normalize_mime(file.filename, file.content_type)
    mime = file.content_type or "application/octet-stream"
    with connection(user["id"]) as db:
        if replaces and folder is None:
            previous=db.execute("SELECT folder_id FROM files WHERE id=%s",(replaces,)).fetchone()
            if previous:folder=previous["folder_id"]
        upload_access(db,owner,folder=folder,replaces=replaces)
    from .photo_library import destination as photo_destination
    if photos:
        if not photo_mime:
            raise HTTPException(422, "Dieses Dateiformat wird von Photos nicht unterstützt.")
        mime = photo_mime
        with connection(user["id"]) as db:
            folder = photo_destination(db, owner, folder)
    identity = transfer_id or (
        uuid5(user['id'] if user.get('device_kind') == 'mobile' else user.get("device_id", user["id"]), str(owner) + ":" + str(request_id))
        if isinstance(request_id, UUID)
        else uuid4()
    )
    expected_revision = expected_revision if isinstance(expected_revision, int) else None
    sha256 = sha256 if isinstance(sha256, str) else None
    photo_area = photos
    if user.get('device_kind') == 'mobile' and folder:
        with connection(user['id']) as db:
            photo_area = db.execute('SELECT lumen_photo_contains(%s,%s) AS yes', (owner,folder)).fetchone()['yes']
    if not photos and folder and photo_mime:
        with connection(user["id"]) as db:
            photos = db.execute("SELECT lumen_photo_contains(%s,%s) AS allowed", (owner, folder)).fetchone()["allowed"]
            if photos:
                mime = photo_mime
    destination = storage_target(category="photos" if photos else "data")
    store = Objects(destination)
    count = 0
    hasher = hashlib.sha256()
    try:
        with (nullcontext(file.file) if staged else tempfile.TemporaryFile()) as out:
            while chunk := await file.read(1024 * 1024):
                count += len(chunk)
                if count > int(os.getenv("LUMEN_USER_QUOTA_BYTES", str(10 * 1024**3))):
                    raise HTTPException(413, "Speicherlimit erreicht.")
                hasher.update(chunk)
                if not staged:
                    out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
            if sha256 is not None and hasher.hexdigest() != sha256:
                raise HTTPException(409, "Übertragungsprüfung fehlgeschlagen.")
            try:
                name = upload_name(file.filename)
            except ValueError:
                raise HTTPException(422, "Ungültiger Dateiname.") from None
            fingerprint = upload_fingerprint(owner, name, folder, replaces, expected_revision, hasher.hexdigest())
            def publish(source):
                with source, connection(user["id"]) as db:
                    lock_upload(db, user, 'photos' if photo_area else 'drive')
                    if authorize:
                        authorize(db)
                    if photos:
                        photo_destination(db, owner, folder)
                    from .drive_binding_migration import validate_upload
                    validate_upload(db,user,identity,fingerprint)
                    old = db.execute("SELECT * FROM files WHERE id=%s", (identity,)).fetchone()
                    if old:
                        if old["upload_fingerprint"] != fingerprint:
                            raise HTTPException(409, "Anfragekennung bereits anders verwendet.")
                        return old
                    check_quota(db, owner, count)
                    upload_access(db,owner,folder=folder,replaces=replaces)
                    if legacy_root:
                        from .drive_binding_migration import validate_legacy_root
                        validate_legacy_root(db,owner)
                    with _publication(db, destination, identity):
                        store.put(str(identity), source)
                        lock_upload(db, user, 'photos' if photo_area else 'drive')
                        if authorize:
                            authorize(db)
                        if photos:
                            photo_destination(db, owner, folder)
                        check_quota(db, owner, count)
                        upload_access(db,owner,folder=folder,replaces=replaces)
                        if legacy_root:
                            from .drive_binding_migration import validate_legacy_root
                            validate_legacy_root(db,owner)
                        check_folder(db,owner,folder,existing=bool(replaces))
                        previous = db.execute(
                            "SELECT id,family,version,revision FROM files WHERE data_owner=%s AND name=%s AND purpose='user' AND current AND NOT trashed AND folder_id IS NOT DISTINCT FROM %s FOR UPDATE",
                            (owner, name, folder),
                        ).fetchone()
                        if previous and replaces != previous["id"]:
                            raise HTTPException(
                                409, "Diese Datei existiert bereits. Bitte eine neue Version ausdrücklich bestätigen."
                            )
                        if replaces and (not previous or previous["id"] != replaces):
                            raise HTTPException(409, "Die Datei wurde inzwischen geändert. Bitte neu laden.")
                        if previous and expected_revision is not None and previous["revision"] != expected_revision:
                            raise HTTPException(409, "Dateimetadaten inzwischen geändert.")
                        if previous:
                            db.execute("UPDATE files SET current=false WHERE id=%s", (previous["id"],))
                        row = db.execute(
                            "INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,version,folder_id,storage_target,upload_fingerprint) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                            (
                                identity,
                                owner,
                                user["id"],
                                name,
                                mime,
                                count,
                                hasher.hexdigest(),
                                previous["family"] if previous else identity,
                                previous["version"] + 1 if previous else 1,
                                folder,
                                destination["id"],
                                fingerprint,
                            ),
                        ).fetchone()
                        event(db, owner, "file.created", {"id": str(identity), "family": str(row["family"])})
                        if authorize:
                            authorize(db)
                return row

            # The worker owns its descriptor and GC lock even if the HTTP task is cancelled.
            return await run_in_threadpool(publish, os.fdopen(os.dup(out.fileno()), "rb"))
    except BaseException as error:
        if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
            raise HTTPException(507, "Der Zielspeicher ist voll. Es wurde keine Datei ersetzt.") from None
        raise
    finally:
        await file.close()


def check_quota(db, owner, size):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))
    with db.transaction(force_rollback=True):
        db.execute("RESET ROLE")
        stored = db.execute("SELECT COALESCE(sum(size),0) AS n FROM files WHERE data_owner=%s",(owner,)).fetchone()["n"]
    if stored + size > int(os.getenv("LUMEN_USER_QUOTA_BYTES", str(10 * 1024**3))):
        raise HTTPException(413, "Speicherlimit erreicht.")


def user_file(row):
    if row["purpose"] != "user":
        raise HTTPException(
            409, "Diese Datei gehört zu einer Lumen-App. Für Änderungen zuerst in Drive speichern."
        )


def _artifact_binding(db, identity, user, expected=None):
    # This read changes no role; its savepoint still isolates lookup failures.
    with db.transaction():
        actor=db.execute('''SELECT current_role role,lumen_uid()::text actor,
            CASE WHEN current_role='lumen_app' AND lumen_uid()=%s
            THEN ARRAY(SELECT id FROM lumen_file_task_bindings(%s)) ELSE '{}'::uuid[] END tasks''',
            (user['id'], identity)).fetchone()
    if actor['role']!='lumen_app' or actor['actor']!=str(user['id']):
        raise HTTPException(403,'Die Dateitransaktion gehört nicht zu diesem Benutzer.')
    tasks=tuple(sorted(actor['tasks'],key=str))
    if len(tasks)>1:raise HTTPException(404,'Ergebnisdatei ist keinem eindeutigen Auftrag zugeordnet.')
    if expected is not None and tasks!=expected:
        raise HTTPException(409,'Die Dateizuordnung wurde während des Lesens geändert.')
    return tasks


def _read_files(db, identities, user):
    """Batch ordinary file reads; task-bound and other protected files keep their full reader."""
    with db.transaction():
        links = db.execute("""SELECT requested.id,current_role role,lumen_uid()::text actor,
            CASE WHEN current_role='lumen_app' AND lumen_uid()=%s
            THEN ARRAY(SELECT id FROM lumen_file_task_bindings(requested.id)) ELSE '{}'::uuid[] END tasks
            FROM unnest(%s::uuid[]) requested(id)""", (user['id'], identities)).fetchall()
        if not links or any(row['role']!='lumen_app' or row['actor']!=str(user['id']) for row in links):
            raise HTTPException(403, 'Die Dateitransaktion gehört nicht zu diesem Benutzer.')
        bindings = {row['id']: tuple(sorted(row['tasks'], key=str)) for row in links}
        rows = {row['id']: row for row in db.execute('SELECT * FROM files WHERE id=ANY(%s::uuid[])', (identities,)).fetchall()}
        if len(rows)!=len(identities) or any(len(value)>1 for value in bindings.values()):
            raise HTTPException(404, 'Datei nicht gefunden.')
        for identity, row in rows.items():
            if bindings[identity] or row['purpose'] not in ('user', 'photo_preview'):
                rows[identity] = _read_file(db, identity, user, expected=bindings[identity])[0]
        return rows, bindings


def _read_file(db, identity, user, *, expected=None):
    from .desktop_app_tasks import read_result

    query = "SELECT *,(coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write FROM files WHERE id=%s"
    row = db.execute(query, (identity,)).fetchone()
    if row and row["purpose"] == "photo_locked":
        # Old Drive/preview IDs are opaque tombstones after a move into the locked folder.
        if not db.execute("SELECT 1 FROM photo_locked_assets WHERE id=%s", (identity,)).fetchone():
            row = None
    if not row:
        raise HTTPException(404, "Datei nicht gefunden.")
    binding = _artifact_binding(db, identity, user, expected)
    tasks = [{'id': task} for task in binding]
    if len(tasks) > 1 or (not tasks and row["purpose"] == "task_result"):
        raise HTTPException(404, "Ergebnisdatei ist keinem eindeutigen Auftrag zugeordnet.")
    bound = False
    if tasks:
        task_id = tasks[0]["id"]
        try:
            with db.transaction():
                bound = read_result(db, task_id, user, area="artifacts")
        except HTTPException:
            _artifact_binding(db, identity, user, binding)
            raise
        # Reader authority precedes file locks; expiry is checked again after a row wait.
        row = db.execute(query + " FOR SHARE", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Datei nicht gefunden.")
        _artifact_binding(db, identity, user, binding)
        linked = db.execute("""SELECT 1 FROM tasks t WHERE t.id=%s AND
            (t.artifact_id=%s OR EXISTS(SELECT 1 FROM handoffs h WHERE h.task_id=t.id AND h.artifact_id=%s)
             OR EXISTS(SELECT 1 FROM files f WHERE f.id=%s AND lumen_compose_pdf_file_task(f.id)=t.id))""",
                            (task_id, identity, identity, identity)).fetchone()
        if not linked:
            raise HTTPException(404, "Die Datei ist diesem Auftrag nicht mehr zugeordnet.")
        if bound:
            task = db.execute("SELECT * FROM tasks WHERE id=%s", (task_id,)).fetchone()
            if task['kind'] == 'compose_pdf':
                from .compose_pdf_jobs import file_access
                if file_access(db, identity, user) is None:
                    raise HTTPException(409, 'Die PDF-Datei ist nicht mehr diesem Auftrag zugeordnet.')
                read_result(db, task_id, user, area='artifacts')
                _artifact_binding(db, identity, user, binding)
                return row, True
            suffix = ":" + str(task["generation"]) if task["generation"] > 1 else ""
            expected = uuid5(NAMESPACE_URL, "lumen-result:" + str(task_id) + suffix)
            values = dict(id=expected, family=expected, purpose="task_result", author_id=task["actor_id"],
                          data_owner=task["data_owner"], version=1, mime="text/markdown", current=True, trashed=False)
            if (task["state"] != "completed" or task["artifact_id"] != row["id"]
                    or not isinstance(task["result"], str)
                    or any(row[key] != value for key, value in values.items())):
                raise HTTPException(409, "Die Ergebnisdatei gehört nicht zu dieser Auftragsfassung.")
            data = task["result"].encode()
            if len(data) > 2 * 1024**2 or row["size"] != len(data) or row["sha256"] != hashlib.sha256(data).hexdigest():
                raise HTTPException(409, "Die Ergebnisdatei stimmt nicht mit dem Auftrag überein.")
        read_result(db, task_id, user, area="artifacts")
    if tasks:
        _artifact_binding(db, identity, user, binding)
    return row, bound


def file_record(identity, user):
    with connection(user["id"]) as db:
        return _read_file(db, identity, user)[0]


def _consumer_file(db, identity, user, *, expected=None):
    """Keep an artifact consumer's real reader and source ACL through its decision."""
    from .desktop_app_tasks import check_reader

    actor = db.execute("SELECT current_role role,lumen_uid()::text actor").fetchone()
    if actor["role"] != "lumen_app" or actor["actor"] != str(user["id"]):
        raise HTTPException(403, "Die Dateitransaktion gehört nicht zu diesem Benutzer.")
    binding = _artifact_binding(db, identity, user, expected)
    check_reader(db, user, area="artifacts")
    row, _ = _read_file(db, identity, user, expected=binding)
    scope = row["data_owner"]
    # Hold the actual account/project permission, or the individual Drive grant.
    direct = db.execute("SELECT lumen_data_role(%s) AS role", (scope,)).fetchone()['role'] is not None
    if direct:
        try:
            db.execute("SELECT lumen_lock_data_owner(%s)", (scope,))
        except InsufficientPrivilege:
            raise HTTPException(403, "Die Dateifreigabe wurde entzogen.") from None
    else:
        # The same owner lock serializes individual share revocation and folder moves.
        db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(scope),))
    query = "SELECT id FROM files WHERE id=%s" + (" FOR SHARE" if direct else "")
    if not db.execute(query, (identity,)).fetchone():
        raise HTTPException(404, "Datei nicht gefunden.")
    row, _ = _read_file(db, identity, user, expected=binding)
    if row["data_owner"] != scope:
        raise HTTPException(409, "Der Dateibereich wurde während des Lesens geändert.")
    check_reader(db, user, area="artifacts")
    _artifact_binding(db, identity, user, binding)
    return row


@router.get("/files/{identity}")
def metadata(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        binding = _artifact_binding(db, identity, user)
        result = public_file(_read_file(db, identity, user, expected=binding)[0])
        source = db.execute(
            "SELECT message_id FROM inbox_handoff_receipts WHERE result->>'id'=%s AND result->>'source_id'=message_id::text ORDER BY created LIMIT 1",
            (str(identity),),
        ).fetchone()
        if source:
            result["inbox_source"] = str(source["message_id"])
        _artifact_binding(db, identity, user, binding)
        return result


@router.get("/files/{identity}/access")
def file_access(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        binding = _artifact_binding(db, identity, user)
        row, _ = _read_file(db, identity, user, expected=binding)
        members = {member["user_id"]: member["role"] for member in db.execute(
            "SELECT user_id,role FROM lumen_data_members(%s)", (row["data_owner"],)).fetchall()}
        result = []
        if members:
            # Names are resolved only for the actor-visible member IDs on this transaction.
            with db.transaction(force_rollback=True):
                db.execute("RESET ROLE")
                db.execute("SELECT set_config('lumen.user_id','',true)")
                result = [dict(member, role=members[member["id"]]) for member in db.execute(
                    "SELECT id,name FROM users WHERE id=ANY(%s::uuid[]) ORDER BY name,id", (list(members),)).fetchall()]
        if row["purpose"] == "user" and not row["trashed"]:
            from .drive_sharing import view
            shares = view(db,"file",identity,user)
            people={person["id"]:person for person in result}
            owner=shares["owner"]
            people.setdefault(owner["id"],dict(id=owner["id"],name=owner["name"],role="manager"))
            for grant in shares["members"]+shares["inherited"]:
                person=grant["recipient"]
                old=people.get(person["id"])
                if not old or (old["role"]=="reader" and grant["role"]=="editor"):
                    people[person["id"]]=dict(id=person["id"],name=person["name"],role=grant["role"])
            result=list(people.values())
        _artifact_binding(db, identity, user, binding)
        return result


@router.get("/files/{identity}/content")
def download(identity: UUID, preview: bool = False, user=Depends(current_user), request: Request = None):
    return _download(identity, preview, user, request)


def _download(identity, preview, user, request, *, authorize=None):
    """Share the stream; an action reader returns only an authorized ordinary file."""
    with connection(user["id"]) as db:
        binding = _artifact_binding(db, identity, user)
        row, bound = (authorize(db), False) if authorize else _read_file(db, identity, user, expected=binding)
        _artifact_binding(db, identity, user, binding)
        shared_access = not db.execute("SELECT coalesce(lumen_data_role(%s) IN ('manager','editor'),false) AS yes",(row["data_owner"],)).fetchone()["yes"]
    safe = {
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "text/plain",
        "audio/mpeg",
        "audio/wav",
        "audio/x-wav",
        "audio/ogg",
        "audio/webm",
        "audio/mp4",
        "audio/flac",
        "video/mp4",
        "video/webm",
        "video/ogg",
    }
    inline = preview and row["mime"] in safe
    limit = (64 if row['mime'] == 'application/pdf' and bound else 2) * 1024**2
    if bound:
        if bound and row['mime'] == 'application/pdf':
            from .compose_pdf_jobs import verified_snapshot
            source = verified_snapshot(row)
        else:
            with Objects(storage_target(row["storage_target"])).open(row["storage_key"] or str(row["id"])) as stored:
                data = stored.read(limit + 1)
            if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise HTTPException(409, "Der Dateiinhalt stimmt nicht mit dieser Ergebnisfassung überein.")
            source = io.BytesIO(data)
    elif authorize:
        source = Objects(storage_target(row["storage_target"])).open(row["storage_key"] or str(row["id"]))
    else:
        source = open_content(identity)
    fields = ("id", "family", "version", "revision", "purpose", "author_id", "data_owner", "mime",
              "current", "trashed", "size", "sha256", "storage_target", "storage_key")
    def validate():
        if shared_access:
            with connection() as actor:
                if not actor.execute("SELECT 1 FROM users WHERE id=%s AND active",(user["id"],)).fetchone():
                    raise HTTPException(403,"Die Dateifreigabe ist nicht mehr verfügbar.")
            if user.get("device_id"):
                from .devices import require
                require(user,"drive")
        with connection(user["id"]) as db:
            _artifact_binding(db, identity, user, binding)
            current, current_bound = (authorize(db), False) if authorize else _read_file(db, identity, user, expected=binding)
            if current_bound != bound or any(current[key] != row[key] for key in fields):
                raise HTTPException(409, "Die Ergebnisdatei wurde während des Lesens geändert oder entzogen.")
            _artifact_binding(db, identity, user, binding)
    from .file_ranges import response
    result = response(
        source, row["size"], row["sha256"], request,
        validate=validate if authorize or bound or row["purpose"] == "task_result" or shared_access else None,
        lifetime=180 if bound and row['mime'] == 'application/pdf' else None,
        media_type=row["mime"] if inline else "application/octet-stream",
        headers={
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": ("inline" if inline else "attachment")
            + "; filename*=UTF-8''"
            + quote(row["name"]),
        },
    )
    return result


def open_content(identity):
    with connection() as db:
        row = db.execute(
            "SELECT storage_target,coalesce(storage_key,id::text) AS storage_key FROM files WHERE id=%s",
            (identity,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Datei nicht gefunden.")
    return Objects(storage_target(row["storage_target"])).open(row["storage_key"])


def result_artifact(db, task, result, audio=None):
    """Deterministic task-owned ID: redelivery cannot create a second result file."""
    from uuid import uuid5, NAMESPACE_URL

    generation = task.get("generation", 1)
    suffix = ":" + str(generation) if generation > 1 else ""
    identity = uuid5(NAMESPACE_URL, "lumen-result:" + str(task["id"]) + suffix)
    content = result.encode() if audio is None else audio
    if len(content) > (2 if audio is None else 64) * 1024**2:
        raise RuntimeError("Ergebnis ist zu groß.")
    provenance = dict(purpose="task_result", data_owner=task["data_owner"], author_id=task["actor_id"], family=identity)
    def matches(row):
        return row is not None and all(str(row[key]) == str(value) for key, value in provenance.items())
    previous = db.execute(
        "SELECT purpose,data_owner,author_id,family,sha256,storage_target,coalesce(storage_key,id::text) storage_key FROM files WHERE id=%s",
        (identity,),
    ).fetchone()
    if previous:
        if not matches(previous):
            raise RuntimeError("Die Ergebnisdatei gehört nicht zu diesem Auftrag.")
        if previous["sha256"] != hashlib.sha256(content).hexdigest():
            raise RuntimeError("Die Ergebnisdatei wurde verändert.")
        with Objects(storage_target(previous["storage_target"])).open(previous["storage_key"]) as existing:
            if existing.read(len(content) + 1) != content:
                raise RuntimeError("Die Ergebnisdatei wurde verändert.")
        return identity
    check_quota(db, task["data_owner"], len(content))
    destination = storage_target(category="app_data")
    with _publication(db, destination, identity):
        Objects(destination).put(str(identity), io.BytesIO(content))
        published = db.execute(
            """INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose)
          VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'task_result') ON CONFLICT(id) DO NOTHING RETURNING *""",
            (
                identity,
                task["data_owner"],
                task["actor_id"],
                ("Lumen-Bericht-" if audio is None else "Lumen-Audio-")
                + str(task["id"])
                + ("-g" + str(generation) if generation > 1 else "")
                + (".md" if audio is None else ".wav"),
                "text/markdown" if audio is None else "audio/wav",
                len(content),
                hashlib.sha256(content).hexdigest(),
                identity,
                destination["id"],
            ),
        ).fetchone()
        if not matches(published):
            raise RuntimeError("Die Dateikennung wurde inzwischen anders belegt.")
    return identity


@router.get("/files/{identity}/activity")
def activity(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        binding = _artifact_binding(db, identity, user)
        row, bound = _read_file(db, identity, user, expected=binding)
        result = db.execute(
            """SELECT kind,created FROM events WHERE data_owner=%s
            AND kind LIKE 'file.%%' AND (payload->>'family'=%s OR payload->>'id' IN
            (SELECT id::text FROM files WHERE family=%s AND data_owner=%s))
            ORDER BY id DESC LIMIT 50""",
            (row["data_owner"], str(row["family"]), row["family"], row["data_owner"]),
        ).fetchall()
        if bound:
            _read_file(db, identity, user, expected=binding)
        _artifact_binding(db, identity, user, binding)
        return result


@router.get("/files/{identity}/versions")
def versions(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        binding = _artifact_binding(db, identity, user)
        row, bound = _read_file(db, identity, user, expected=binding)
        if bound:
            result = [public_file(row)]
        else:
            rows = db.execute(
                "SELECT *,(coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write FROM files WHERE family=%s AND data_owner=%s ORDER BY version DESC",
                (row["family"], row["data_owner"]),
            ).fetchall()
            result = [public_file(row) for row in rows]
        _artifact_binding(db, identity, user, binding)
        return result


@router.post("/files/{identity}/restore")
async def restore(identity: UUID, replaces: UUID, user=Depends(current_user)):
    from starlette.datastructures import Headers

    row = file_record(identity, user)
    current = file_record(replaces, user)
    user_file(row)
    user_file(current)
    if row["family"] != current["family"]:
        raise HTTPException(409, "Das ist eine andere Datei.")
    if current["trashed"]:
        raise HTTPException(409, "Bitte zuerst die Datei aus dem Papierkorb wiederherstellen.")
    source = UploadFile(
        file=open_content(identity), filename=current["name"], headers=Headers({"content-type": row["mime"]})
    )
    return public_file({**await accept_upload(source, row["data_owner"], replaces, user, current["folder_id"]), "can_write": True})


def immutable_file(
    identity,
    owner,
    user,
    name,
    content,
    mime="application/octet-stream",
    *,
    purpose="user",
    saved_from=None,
    transaction=None,
    encrypt=False,
    require_dedicated=False,
):
    """Verified immutable receipt; a borrowed active actor transaction remains caller-owned."""
    from .storage import dedicated, storage_errors

    if purpose not in ("user", "context", "note_asset", "task_result"):
        raise ValueError("Invalid file purpose")
    access(user, owner, True)
    source = io.BytesIO(content) if isinstance(content, bytes) else content
    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    digest = hashlib.file_digest(source, "sha256").hexdigest()
    source.seek(0)
    expected = dict(id=identity, data_owner=owner, author_id=user["id"], name=name, mime=mime,
                    size=size, sha256=digest, family=identity, purpose=purpose, saved_from=saved_from)

    def verified(row):
        if row is None or any(str(row[key]) != str(value) for key, value in expected.items()):
            raise HTTPException(409, "Diese Dateikennung wurde bereits anders verwendet.")
        key = row["storage_key"] or str(row["id"])
        with connection() as catalogue:
            item = catalogue.execute("SELECT size,sha256,header FROM storage_objects WHERE target_id=%s AND key=%s",
                                     (row["storage_target"], key)).fetchone()
        if (not item or item["size"] != size or item["sha256"] != digest
                or (encrypt and item["header"] is None)):
            raise HTTPException(409, "Die gespeicherte Dateireservierung stimmt nicht überein.")
        destination = storage_target(row["storage_target"])
        if purpose == "task_result" or require_dedicated:
            with storage_errors():
                dedicated(destination)
        with Objects(destination).open(key) as current:
            current.seek(0, 2)
            actual_size = current.tell()
            current.seek(0)
            if actual_size != size or hashlib.file_digest(current, "sha256").hexdigest() != digest:
                raise HTTPException(409, "Die gespeicherte Datei wurde verändert.")
        return row

    with (nullcontext(transaction) if transaction is not None else connection(user["id"])) as db:
        if db.info.transaction_status != TransactionStatus.INTRANS:
            raise RuntimeError("Eine aktive Veröffentlichungstransaktion ist erforderlich.")
        with db.transaction():
            caller = db.execute("SELECT current_role role,lumen_uid()::text actor").fetchone()
            if caller["role"] != "lumen_app" or caller["actor"] != str(user["id"]):
                raise HTTPException(403, "Die Dateitransaktion gehört nicht zu diesem Benutzer.")
            try:
                db.execute("SELECT lumen_lock_data_owner(%s,true)", (owner,))
            except InsufficientPrivilege:
                raise HTTPException(403, "Keine Schreibberechtigung für diesen Bereich.") from None
            check_quota(db, owner, 0)
            previous = db.execute(
                "SELECT * FROM files WHERE id=%s AND data_owner=%s", (identity, owner)
            ).fetchone()
            if previous:
                return verified(previous)
            check_quota(db, owner, size)
            destination = storage_target(category="data" if purpose == "user" else "app_data")
            if purpose == "task_result" or require_dedicated:
                with storage_errors():
                    dedicated(destination)
            with _publication(db, destination, identity):
                Objects(destination).put(str(identity), source, encrypt=encrypt)
                row = db.execute(
                    "INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                    (
                        identity,
                        owner,
                        user["id"],
                        name,
                        mime,
                        size,
                        digest,
                        identity,
                        destination["id"],
                        purpose,
                        saved_from,
                    ),
                ).fetchone()
                if (row is None or row["storage_target"] != destination["id"]
                        or (row["storage_key"] or str(row["id"])) != str(identity)):
                    raise HTTPException(409, "Die Datei wurde nicht am bestätigten Ziel veröffentlicht.")
                verified(row)
                event(db, owner, "file.created", {"id": str(identity)})
            return row


@router.post("/files/{identity}/save")
def save_in_files(identity: UUID, user=Depends(current_user)):
    from uuid import uuid5, NAMESPACE_URL

    with connection(user["id"]) as db:
        binding = _artifact_binding(db, identity, user)
        row, bound = _read_file(db, identity, user, expected=binding)
        limit = (64 if row['mime'] == 'application/pdf' and bound else 2) * 1024**2
        if bound:
            copy_id = uuid5(NAMESPACE_URL, "lumen-file-copy:" + str(user["id"]) + ":" + str(identity))
            fields = ("id", "family", "version", "revision", "purpose", "author_id", "data_owner", "name",
                      "mime", "current", "trashed", "size", "sha256", "storage_target", "storage_key")

            def validate(db):
                current = _consumer_file(db, identity, user, expected=binding)
                _, current_bound = _read_file(db, identity, user, expected=binding)
                if current_bound != bound or any(current[key] != row[key] for key in fields):
                    raise HTTPException(409, "Die Ergebnisdatei wurde während des Speicherns geändert.")

            def receipt(db):
                previous = db.execute(
                    "SELECT *,(coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write FROM files WHERE id=%s",
                    (copy_id,),
                ).fetchone()
                if previous and (previous["purpose"] != "user" or previous["author_id"] != user["id"]
                                 or previous["saved_from"] != identity):
                    raise HTTPException(409, "Diese Dateikennung wurde bereits anders verwendet.")
                return previous

            previous = receipt(db)
            if previous:
                result = public_file(previous)
                validate(db)
                return result
    if bound:
        destination = personal_owner(user)
        if bound and row['mime'] == 'application/pdf':
            from .compose_pdf_jobs import verified_snapshot
            source = verified_snapshot(row)
        else:
            with Objects(storage_target(row["storage_target"])).open(row["storage_key"] or str(identity)) as stored:
                data = stored.read(limit + 1)
            if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise HTTPException(409, "Die Quelldatei stimmt nicht mit ihrer gespeicherten Fassung überein.")
            source = io.BytesIO(data)
        with source, connection(user["id"]) as db:
            validate(db)
            if destination != row["data_owner"]:
                raise HTTPException(409, "Der persönliche Dateibereich wurde geändert.")
            # A rerun holds the source task before event() takes this same quota key.
            if not db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                              (str(destination),)).fetchone()["ok"]:
                raise HTTPException(503, "Speicher ist beschäftigt. Bitte später erneut versuchen.")
            check_quota(db, destination, 0)
            previous = receipt(db)
            if previous:
                result = public_file(previous)
                validate(db)
                return result

            def publish(name):
                with db.transaction():
                    source.seek(0)
                    return immutable_file(copy_id, destination, user, name, source, row["mime"],
                                          saved_from=identity, transaction=db)

            try:
                saved = publish(row["name"])
            except UniqueViolation as error:
                if error.diag.constraint_name != "files_current_name":
                    raise HTTPException(409, "Diese Dateikennung wurde bereits anders verwendet.") from None
                validate(db)
                original = Path(row["name"])
                name = original.stem[:145] + " · " + str(copy_id)[:8] + original.suffix[:15]
                try:
                    saved = publish(name)
                except UniqueViolation:
                    raise HTTPException(409, "Dieser Dateiname ist bereits belegt.") from None
            if (saved["id"] != copy_id or saved["purpose"] != "user" or saved["author_id"] != user["id"]
                    or saved["saved_from"] != identity or saved["size"] != row["size"]
                    or saved["sha256"] != row["sha256"]):
                raise HTTPException(409, "Die gespeicherte Kopie stimmt nicht mit der Ergebnisdatei überein.")
            result = public_file({**saved, "can_write": True})
            validate(db)
            return result
    if row["purpose"] == "user":
        return public_file(row)
    copy_id = uuid5(NAMESPACE_URL, "lumen-file-copy:" + str(user["id"]) + ":" + str(identity))
    with connection(user["id"]) as db:
        previous = db.execute("SELECT * FROM files WHERE id=%s", (copy_id,)).fetchone()
        if previous:
            return public_file({**previous, "can_write": access(user, previous["data_owner"]) in ("manager","editor")})
    destination = personal_owner(user)
    with open_content(identity) as source:
        source.seek(0, 2)
        size = source.tell()
        source.seek(0)
        if size != row["size"] or hashlib.file_digest(source, "sha256").hexdigest() != row["sha256"]:
            raise HTTPException(409, "Die Quelldatei stimmt nicht mit ihrer gespeicherten Fassung überein.")
        try:
            return public_file({**immutable_file(
                copy_id, destination, user, row["name"], source, row["mime"], saved_from=identity
            ), "can_write": True})
        except UniqueViolation:
            original = Path(row["name"])
            name = original.stem[:145] + " · " + str(copy_id)[:8] + original.suffix[:15]
            return public_file({**immutable_file(
                copy_id, destination, user, name, source, row["mime"], saved_from=identity
            ), "can_write": True})


class FileCopy(FolderName):
    model_config = ConfigDict(extra='forbid')
    operation_id: UUID
    revision: int = Field(ge=1)
    folder_id: UUID | None = None


def locked_user_file(db, identity, user, revision):
    """Keep current source rights and metadata fixed through a derived-file publication."""
    row, _ = _read_file(db, identity, user)
    user_file(row)
    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (str(row['data_owner']),))
    if db.execute('SELECT lumen_data_role(%s) AS role',(row['data_owner'],)).fetchone()['role']:
        db.execute('SELECT lumen_lock_data_owner(%s)',(row['data_owner'],))
    row, _ = _read_file(db, identity, user)
    mobile_folder_access(db,user,row['data_owner'],row['folder_id'])
    if not row['current'] or row['trashed'] or row['revision'] != revision:
        raise HTTPException(409,'Die Dateiauswahl wurde geändert. Bitte erneut auswählen.')
    return row


@router.post('/files/{identity}/copy')
def copy_file(identity: UUID, body: FileCopy, user=Depends(current_user)):
    from .compose_pdf_jobs import scratch
    from .source_stream import verified_copy,processing_slot
    owner=personal_owner(user)
    try:
        with connection(user['id']) as db:
            source,_=_read_file(db,identity,user)
            for scope in sorted({str(source['data_owner']),str(owner)}):
                db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',(scope,))
            row=locked_user_file(db,identity,user,body.revision)
            check_folder(db,owner,body.folder_id)
            mobile_folder_access(db,user,owner,body.folder_id)
            if row['size']>512*1024**2:
                raise HTTPException(413,'Bitte Dateien bis 512 MiB kopieren.')
            previous=db.execute('SELECT folder_id FROM files WHERE id=%s',(body.operation_id,)).fetchone()
            if previous and previous['folder_id']!=body.folder_id:
                raise HTTPException(409,'Diese Kopierkennung wurde mit einem anderen Ziel verwendet.')
            try:directory=scratch()
            except RuntimeError:raise HTTPException(503,"Für Dokumentwerkzeuge fehlt ein separater Verarbeitungsbereich.") from None
            with processing_slot(),tempfile.TemporaryFile(dir=directory) as pinned, open_content(identity) as original:
                verified_copy(original,pinned,row,directory)
                saved=immutable_file(body.operation_id,owner,user,body.name,pinned,row['mime'],
                                     saved_from=identity,transaction=db,require_dedicated=True)
            db.execute('UPDATE files SET folder_id=%s WHERE id=%s',(body.folder_id,saved['id']))
            mobile_folder_access(db,user,row['data_owner'],row['folder_id'])
            return public_file({**saved,'folder_id':body.folder_id,'can_write':True})
    except UniqueViolation:
        raise HTTPException(409,'Im Zielordner existiert bereits eine Datei mit diesem Namen.') from None
    except ValueError:
        raise HTTPException(409,'Die Quelldatei stimmt nicht mit dieser Fassung überein.') from None
    except OSError:
        raise HTTPException(503,'Der Verarbeitungsbereich ist nicht erreichbar oder hat zu wenig freien Speicher.') from None
