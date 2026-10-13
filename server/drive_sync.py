"""Drive transport for paired desktops; existing Files operations remain authoritative."""

from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query, Form, UploadFile, Request
from . import files, drive_folders
from .auth import current_user
from .content import access
from .db import connection
from .devices import device_user, require

router = APIRouter(prefix="/bridge/drive")
web_router = APIRouter(prefix="/api/drive")
from .drive_uploads import router as uploads_router

router.include_router(uploads_router)
web_router.include_router(uploads_router)


def authorized(user, workspace, write=False):
    require(user, "drive")
    return access(user, workspace, write)


def inventory(workspace, user, after=None, limit=200):
    access(user, workspace)
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(workspace),))
        cursor = db.execute(
            "SELECT coalesce(max(id),0) n FROM events WHERE workspace_id=%s", (workspace,)
        ).fetchone()["n"]
        rows = db.execute(
            """SELECT f.*, EXISTS(SELECT 1 FROM file_favorites v WHERE v.family=f.family AND v.user_id=%s) AS favorite
            FROM files f WHERE workspace_id=%s AND purpose='user' AND current AND family>%s ORDER BY family LIMIT %s""",
            (user["id"], workspace, after or UUID(int=0), limit + 1),
        ).fetchall()
        folders = (
            db.execute(
                "SELECT * FROM file_folders WHERE workspace_id=%s ORDER BY id", (workspace,)
            ).fetchall()
            if after is None
            else []
        )
    return dict(
        items=rows[:limit],
        folders=folders,
        next=str(rows[limit - 1]["family"]) if len(rows) > limit else None,
        cursor=f"1:{workspace}:{cursor}",
    )


@web_router.get("/inventory")
def web_inventory(
    workspace: UUID,
    after: UUID | None = None,
    limit: int = Query(200, ge=1, le=500),
    user=Depends(current_user),
):
    return inventory(workspace, user, after, limit)


@router.get("/spaces")
def spaces(user=Depends(device_user)):
    require(user, "drive")
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT id,title,private,lumen_role(id) role FROM workspaces ORDER BY private DESC,created"
        ).fetchall()


@router.get("/inventory")
def listing(
    workspace: UUID,
    after: UUID | None = None,
    limit: int = Query(200, ge=1, le=500),
    user=Depends(device_user),
):
    authorized(user, workspace)
    return inventory(workspace, user, after, limit)


@router.get("/changes")
def changes(workspace: UUID, cursor: str = Query(max_length=100), user=Depends(device_user)):
    authorized(user, workspace)
    try:
        version, space, value = cursor.split(":")
        after = int(value)
        if version != "1" or UUID(space) != workspace or after < 0:
            raise ValueError()
    except ValueError:
        raise HTTPException(409, "Drive-Bestand erneut vollständig laden.") from None
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))", (str(workspace),))
        high = db.execute(
            "SELECT coalesce(max(id),0) n FROM events WHERE workspace_id=%s", (workspace,)
        ).fetchone()["n"]
        if after > high:
            raise HTTPException(409, "Drive-Bestand erneut vollständig laden.")
        events = db.execute(
            "SELECT * FROM events WHERE workspace_id=%s AND id>%s ORDER BY id LIMIT 201", (workspace, after)
        ).fetchall()
        page = events[:200]
        family = set()
        folders = set()
        for item in page:
            if item["kind"].startswith("file."):
                payload = item["payload"]
                key = payload.get("family")
                if not key and payload.get("id"):
                    record = db.execute(
                        "SELECT family FROM files WHERE id=%s AND workspace_id=%s", (payload["id"], workspace)
                    ).fetchone()
                    key = record["family"] if record else None
                if key:
                    family.add(UUID(str(key)))
            elif item["kind"].startswith("folder."):
                folders.add(UUID(item["payload"]["id"]))
        rows = db.execute(
            "SELECT * FROM files WHERE workspace_id=%s AND purpose='user' AND current AND family=ANY(%s)",
            (workspace, list(family)),
        ).fetchall()
        dirs = db.execute(
            "SELECT * FROM file_folders WHERE workspace_id=%s AND id=ANY(%s)", (workspace, list(folders))
        ).fetchall()
    # Events and tombstones are retained; no expiration or permanent deletion is performed here.
    return dict(
        items=rows,
        folders=dirs,
        cursor=f"1:{workspace}:{page[-1]['id'] if page else high}",
        more=len(events) > 200,
    )


@router.post("/folders")
def create_folder(body: files.CreateFolder, workspace: UUID, user=Depends(device_user)):
    authorized(user, workspace, True)
    return drive_folders.create(body, workspace, user)


@router.post("/folders/{identity}")
def edit_folder(identity: UUID, body: drive_folders.EditFolder, user=Depends(device_user)):
    require(user, "drive")
    return drive_folders.edit(identity, body, user)


@router.post("/files/{identity}")
def edit_file(identity: UUID, body: files.FileEdit, user=Depends(device_user)):
    require(user, "drive")
    row = files.file_record(identity, user)
    access(user, row["workspace_id"], True)
    # Retries of an already applied mutation don't create another revision.
    if (
        row["current"]
        and row["revision"] > body.revision
        and all(row[k] == v for k, v in body.model_dump(exclude={"revision"}).items())
    ):
        return row
    return files.edit_file(identity, body, user)


@router.get("/files/{identity}/content")
def download(identity: UUID, user=Depends(device_user), request: Request = None):
    require(user, "drive")
    files.user_file(files.file_record(identity, user))
    return files.download(identity, False, user, request)


@router.post("/upload")
async def upload(
    file: UploadFile,
    workspace: UUID = Form(),
    request_id: UUID = Form(),
    sha256: str = Form(min_length=64, max_length=64),
    replaces: UUID | None = Form(None),
    revision: int | None = Form(None, ge=1),
    folder: UUID | None = Form(None),
    user=Depends(device_user),
):
    authorized(user, workspace, True)
    if replaces and revision is None:
        raise HTTPException(422, "Ausgangsrevision fehlt.")
    return await files.upload(file, workspace, replaces, user, folder, request_id, revision, sha256)
