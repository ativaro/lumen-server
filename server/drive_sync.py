"""Drive transport for paired desktops; existing Files operations remain authoritative."""

import hashlib
import json
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Form, UploadFile, Request
from . import files, drive_folders
from .auth import current_user
from .db import connection
from .devices import device_user, require
from .drive_uploads import router as uploads_router
from .drive_binding_migration import router as migration_router
from .mobile_upload_migration import review as review_mobile_upload,adopt as adopt_mobile_upload

router = APIRouter(prefix="/bridge/drive")
web_router = APIRouter(prefix="/api/drive")
router.include_router(migration_router)
router.include_router(uploads_router)
web_router.include_router(uploads_router)
web_router.add_api_route('/uploads/{request_id}/review',review_mobile_upload,methods=['POST'])
web_router.add_api_route('/uploads/{request_id}/adopt',adopt_mobile_upload,methods=['POST'])


def inventory(user, after=None, limit=200, *, browse=False, folder=None, search=""):
    hide_photos = user.get('device_kind') == 'mobile' and 'photos' not in user['capabilities']
    with connection(user["id"]) as db:
        stamp = account_stamp(db, user)
        cursor = db.execute(
            "SELECT coalesce(max(id),0) n FROM events"
        ).fetchone()["n"]
        rows = db.execute(
            """SELECT f.*, (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write,
            (f.data_owner).user_id<>lumen_uid() AS shared_with_me,
            EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=%s) AS favorite
            FROM files f WHERE purpose='user' AND current AND family>%s
            AND (NOT %s OR NOT trashed)
            AND (NOT %s OR %s<>'' OR folder_id IS NOT DISTINCT FROM %s::uuid)
            AND name ILIKE %s
            AND (NOT %s OR NOT lumen_photo_contains(f.data_owner,f.folder_id)) ORDER BY family LIMIT %s""",
            (user["id"], after or UUID(int=0), browse, browse, search, folder,
             "%"+search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")+"%", hide_photos, limit + 1),
        ).fetchall()
        folders = (
            db.execute(
                "SELECT f.*, (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false) OR f.id IN(SELECT id FROM lumen_drive_shared_folders(true))) AS can_write, (f.data_owner).user_id<>lumen_uid() AS shared_with_me FROM file_folders f WHERE (NOT %s OR NOT lumen_photo_contains(data_owner,id)) ORDER BY id LIMIT 100001", (hide_photos,)
            ).fetchall()
            if after is None
            else []
        )
    if len(folders) > 100000:
        raise HTTPException(413, "Drive-Bestand zu groß für diesen Abgleich.")
    return dict(
        items=[files.public_file(r) for r in rows[:limit]],
        folders=[files.public_file(r) for r in folders],
        next=str(rows[limit - 1]["family"]) if len(rows) > limit else None,
        cursor=f"3:{stamp}:{cursor}",
    )


def account_stamp(db, user):
    grants = db.execute("WITH destinations AS (SELECT lumen_data_destinations() AS id) SELECT id,lumen_data_role(id) AS role FROM destinations ORDER BY lumen_data_key(id)").fetchall()
    for grant in grants:
        db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(grant["id"]),))
    shares = db.execute("SELECT id FROM drive_shares WHERE recipient_id=lumen_uid() ORDER BY id").fetchall()
    families = db.execute("SELECT family FROM lumen_drive_shared_families() ORDER BY family").fetchall() if shares else []
    folders = db.execute("SELECT id FROM lumen_drive_shared_folders() ORDER BY id").fetchall() if shares else []
    # A move out of a shared subtree must invalidate cached desktop inventories too.
    return hashlib.sha256(json.dumps([str(user["id"]),
        [(str(g["id"]), g["role"]) for g in grants], sorted(user.get("capabilities", [])),
        [str(s["id"]) for s in shares], [str(f["family"]) for f in families], [str(f["id"]) for f in folders]]).encode()).hexdigest()


@web_router.get("/inventory")
def web_inventory(request: Request, after: UUID | None = None,
                  limit: int = Query(200, ge=1, le=500), user=Depends(current_user)):
    from .sync_migration import reject_scope
    reject_scope(request)
    return inventory(user, after, limit)


@web_router.get('/browse')
def browse(scope: Literal['all', 'recent', 'favorites', 'shared', 'trash'] = 'all',
           folder: UUID | None = None, query: str = Query('', max_length=200),
           sort: Literal['updated', 'name', 'size'] = 'updated',
           filter: Literal['all', 'images', 'docs'] = 'all',
           offset: int = Query(0, ge=0, le=2_147_483_647), user=Depends(current_user)):
    """A visible Drive page, rather than the full desktop synchronization inventory."""
    pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
    order = {'updated': 'f.updated DESC,f.id', 'name': 'lower(f.name),f.id', 'size': 'f.size DESC,f.id'}[sort]
    with connection(user['id']) as db:
        files.mobile_list_access(db, user)
        rows = db.execute("""SELECT f.id,f.family,f.name,f.mime,f.size,f.created,f.updated,
            f.version,f.revision,f.current,f.folder_id,f.trashed,
            (coalesce(lumen_data_role(f.data_owner) IN ('manager','editor'),false)
             OR f.family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write,
            (f.data_owner).user_id<>lumen_uid() AS shared_with_me,
            EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()) AS favorite
            FROM files f WHERE f.purpose='user' AND f.current AND f.trashed=%s
            AND (%s::uuid IS NULL OR f.folder_id=%s)
            AND (%s!='all' OR (f.data_owner).user_id=lumen_uid())
            AND (%s!='shared' OR (f.data_owner).user_id<>lumen_uid())
            AND (%s!='favorites' OR EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=lumen_uid()))
            AND (%s='all' OR (f.mime LIKE 'image/%%')=(%s='images'))
            AND (f.name ILIKE %s OR (%s AND f.id IN(SELECT s.file_id FROM document_sections s
                 WHERE s.search @@ websearch_to_tsquery('simple',%s))))
            AND (NOT %s OR NOT lumen_photo_contains(f.data_owner,f.folder_id))
            ORDER BY """ + order + ' LIMIT 101 OFFSET %s',
            (scope == 'trash', folder, folder, scope, scope, scope, filter, filter, pattern,
             bool(query) and scope != 'trash', query, files.hide_photos(user), offset)).fetchall()
        folders = db.execute("""SELECT d.id,d.name,d.parent_id,d.revision,d.trashed,
            (coalesce(lumen_data_role(d.data_owner) IN ('manager','editor'),false)
             OR d.id IN(SELECT id FROM lumen_drive_shared_folders(true))) AS can_write,
            (d.data_owner).user_id<>lumen_uid() AS shared_with_me,coalesce(c.n,0) AS count
            FROM file_folders d LEFT JOIN (
                SELECT folder_id,count(*) AS n FROM files WHERE purpose='user' AND current AND NOT trashed
                GROUP BY folder_id) c ON c.folder_id=d.id
            WHERE NOT %s OR NOT lumen_photo_contains(d.data_owner,d.id)
            ORDER BY d.id LIMIT 100001""", (files.hide_photos(user),)).fetchall()
        if len(folders) > 100000:
            raise HTTPException(413, 'Drive-Bestand zu groß für diese Ansicht.')
        trash_count = db.execute("""SELECT count(*) AS n FROM files WHERE purpose='user' AND current AND trashed
            AND (NOT %s OR NOT lumen_photo_contains(data_owner,folder_id))""", (files.hide_photos(user),)).fetchone()['n']
        from .document_index import matches
        passages = matches(db, [row['id'] for row in rows[:100]], query) if query and scope != 'trash' else {}
        return dict(items=rows[:100], folders=folders, trash_count=trash_count, next_offset=offset+100 if len(rows)>100 else None,
                    matches=[dict(id=identity, matches=values) for identity, values in passages.items()])


@router.get("/inventory")
def listing(request: Request, after: UUID | None = None,
            limit: int = Query(200, ge=1, le=500), user=Depends(device_user)):
    require(user, "drive")
    from .sync_migration import reject_scope
    reject_scope(request)
    return inventory(user, after, limit)


@router.get("/search")
def search(query: str = Query("", max_length=200), offset: int = Query(0, ge=0, le=5000),
           user=Depends(device_user)):
    require(user, "drive")
    return files.search(user, query, offset)


@router.get("/changes")
def changes(request: Request, cursor: str = Query(max_length=150), user=Depends(device_user)):
    require(user, "drive")
    from .sync_migration import reject_scope
    reject_scope(request)
    try:
        version, stamp, value = cursor.split(":")
        after = int(value)
        if version != "3" or after < 0:
            raise ValueError()
    except ValueError:
        raise HTTPException(409, "Drive-Bestand erneut vollständig laden.") from None
    hide_photos = user.get('device_kind') == 'mobile' and 'photos' not in user['capabilities']
    with connection(user["id"]) as db:
        if stamp != account_stamp(db, user):
            raise HTTPException(409, "Drive-Freigaben geändert. Bestand erneut vollständig laden.")
        high = db.execute("SELECT coalesce(max(id),0) n FROM events").fetchone()["n"]
        if after > high:
            raise HTTPException(409, "Drive-Bestand erneut vollständig laden.")
        events = db.execute("SELECT * FROM events WHERE id>%s ORDER BY id LIMIT 201", (after,)).fetchall()
        page = events[:200]
        family, folders = set(), set()
        for item in page:
            payload = item["payload"]
            if item["kind"].startswith("file."):
                key = payload.get("family")
                if not key and payload.get("id"):
                    record = db.execute("SELECT family FROM files WHERE id=%s", (payload["id"],)).fetchone()
                    key = record["family"] if record else None
                if key:
                    family.add(UUID(str(key)))
            elif item["kind"].startswith("folder."):
                folders.add(UUID(payload["id"]))
        rows = db.execute("SELECT *,(coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR family IN(SELECT family FROM lumen_drive_shared_families(true))) AS can_write FROM files WHERE purpose='user' AND current AND family=ANY(%s) AND (NOT %s OR NOT lumen_photo_contains(data_owner,folder_id))", (list(family), hide_photos)).fetchall()
        dirs = db.execute("SELECT *,(coalesce(lumen_data_role(data_owner) IN ('manager','editor'),false) OR id IN(SELECT id FROM lumen_drive_shared_folders(true))) AS can_write FROM file_folders WHERE id=ANY(%s) AND (NOT %s OR NOT lumen_photo_contains(data_owner,id))", (list(folders), hide_photos)).fetchall()
    return dict(items=[files.public_file(r) for r in rows], folders=[files.public_file(r) for r in dirs], cursor=f"3:{stamp}:{page[-1]['id'] if page else high}", more=len(events) > 200)


@router.post("/folders")
def create_folder(request: Request, body: files.CreateFolder, user=Depends(device_user)):
    require(user, "drive")
    from .sync_migration import reject_scope
    reject_scope(request)
    target = files.upload_destination(user, folder=body.parent_id)
    return files.public_file(drive_folders.create(body, target, user))


@router.post("/folders/{identity}")
def edit_folder(identity: UUID, body: drive_folders.EditFolder, user=Depends(device_user)):
    require(user, "drive")
    return files.public_file(drive_folders.edit(identity, body, user))


@router.post("/files/{identity}")
def edit_file(identity: UUID, body: files.FileEdit, user=Depends(device_user)):
    require(user, "drive")
    row = files.file_record(identity, user)
    from .drive_sharing import write_access
    with connection(user["id"]) as db:
        write_access(db,row["data_owner"],file=identity)
    # Retries of an already applied mutation don't create another revision.
    if (
        row["current"]
        and row["revision"] > body.revision
        and all(row[k] == v for k, v in body.model_dump(exclude={"revision"}).items())
    ):
        return files.public_file(row)
    return files.edit_file(identity, body, user)


@router.get("/files/{identity}/content")
def download(identity: UUID, user=Depends(device_user), request: Request = None):
    require(user, "drive")
    files.user_file(files.file_record(identity, user))
    return files.download(identity, False, user, request)


@router.post("/upload")
async def upload(
    file: UploadFile,
    request: Request,
    request_id: UUID = Form(),
    sha256: str = Form(min_length=64, max_length=64),
    replaces: UUID | None = Form(None),
    revision: int | None = Form(None, ge=1),
    folder: UUID | None = Form(None),
    user=Depends(device_user),
):
    require(user, "drive")
    if replaces and revision is None:
        await file.close()
        raise HTTPException(422, "Ausgangsrevision fehlt.")
    return await files.upload(request, file, replaces, user, folder, request_id, revision, sha256, False)


@router.post("/documents/read")
async def read_document(request: Request, format: str = Query(pattern=r"^[a-z0-9]{1,16}$"),
                        offset: int = Query(0, ge=0), user=Depends(device_user)):
    """Read an explicitly submitted local original without creating a Drive file."""
    import tempfile
    from starlette.concurrency import run_in_threadpool
    from .resource_text import capability, read_portion

    require(user, "drive")
    reading = capability(dict(name="document."+format, mime="application/octet-stream"))
    if not reading["supported"]:
        raise HTTPException(422, reading["reason"])
    with tempfile.TemporaryFile() as source:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > reading["limits"]["source_bytes"]:
                raise HTTPException(413, "Diese Datei überschreitet das Lesebudget des Servers.")
            await run_in_threadpool(source.write, chunk)
        source.seek(0)
        value = await run_in_threadpool(read_portion, source, reading["format"], offset)
        # A revoked device must not receive an in-flight reading result.
        require(device_user(request), "drive")
        return dict(reading=reading, **{k:v for k,v in value.items() if k != "_resume"})
