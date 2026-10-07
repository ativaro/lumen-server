"""Read-only server/NAS mounts, explicitly attached by an administrator to a workspace."""

import json
import mimetypes
import os
from pathlib import PurePosixPath
import stat
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from urllib.parse import quote
from pydantic import BaseModel, Field
from .auth import current_user, admin_user
from .content import access
from .db import connection

router = APIRouter(prefix="/api")


def roots():
    # Admin deployment configuration, never a browser-supplied filesystem path.
    return json.loads(os.getenv("LUMEN_SOURCE_ROOTS") or "{}")


@router.get("/source-options")
def options(user=Depends(admin_user)):
    return [{"key": key, "title": value.get("title", key)} for key, value in roots().items()]


class Source(BaseModel):
    workspace_id: UUID
    root_key: str = Field(min_length=1, max_length=80)


@router.post("/sources")
def attach(body: Source, user=Depends(admin_user)):
    if access(user, body.workspace_id) != "manager":
        raise HTTPException(403, "Nur für die Bereichsverwaltung.")
    configured = roots().get(body.root_key)
    if not configured:
        raise HTTPException(400, "Diese Quelle ist nicht vom Server freigegeben.")
    with connection(user["id"]) as db:
        return db.execute(
            "INSERT INTO sources(id,workspace_id,root_key,title) VALUES(%s,%s,%s,%s) ON CONFLICT(workspace_id,root_key) DO UPDATE SET title=excluded.title RETURNING id,title",
            (uuid4(), body.workspace_id, body.root_key, configured.get("title", body.root_key)),
        ).fetchone()


@router.get("/sources")
def sources(workspace: UUID, user=Depends(current_user)):
    access(user, workspace)
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT id,title FROM sources WHERE workspace_id=%s ORDER BY title", (workspace,)
        ).fetchall()


@router.delete("/sources/{identity}")
def detach(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("DELETE FROM sources WHERE id=%s RETURNING id", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Quelle nicht gefunden oder nicht freigegeben.")
    return {"ok": True}


def open_source(identity, path, user, directory=False):
    with connection(user["id"]) as db:
        source = db.execute("SELECT * FROM sources WHERE id=%s", (identity,)).fetchone()
    if not source:
        raise HTTPException(404, "Quelle nicht gefunden.")
    raw = path.split("/") if path else []
    if any(part in ("", "..", ".") or "\x00" in part for part in raw) or path.startswith("/"):
        raise HTTPException(400, "Ungültiger relativer Pfad.")
    configured = roots().get(source["root_key"])
    if not configured:
        raise HTTPException(503, "Die Quelle ist momentan nicht verbunden.")
    fd = None
    try:
        fd = os.open(configured["path"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for index, part in enumerate(raw):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if directory or index < len(raw) - 1:
                flags |= os.O_DIRECTORY
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise OSError("Unsupported file")
        result = fd
        fd = None
        return result, source, info
    except OSError:
        raise HTTPException(
            503, "Die Quelle oder Datei ist nicht erreichbar. Symlinks werden nicht geöffnet."
        ) from None
    finally:
        if fd is not None:
            os.close(fd)


@router.get("/sources/{identity}/browse")
def browse(identity: UUID, path: str = Query("", max_length=2048), user=Depends(current_user)):
    fd, source, _ = open_source(identity, path, user, True)
    entries = []
    truncated = False
    try:
        with os.scandir(fd) as items:
            for item in items:
                if len(entries) >= 1000:
                    truncated = True
                    break
                try:
                    info = item.stat(follow_symlinks=False)
                    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                        continue
                    item.name.encode("utf-8")
                    entries.append(
                        dict(
                            name=item.name,
                            path=str(PurePosixPath(path) / item.name),
                            directory=stat.S_ISDIR(info.st_mode),
                            size=info.st_size,
                            modified=info.st_mtime,
                        )
                    )
                except (OSError, UnicodeError):
                    continue
    finally:
        os.close(fd)
    return {
        "source": source["title"],
        "path": path,
        "entries": sorted(entries, key=lambda e: (not e["directory"], e["name"].casefold())),
        "truncated": truncated,
    }


@router.get("/sources/{identity}/content")
def content(
    identity: UUID,
    path: str = Query(min_length=1, max_length=2048),
    preview: bool = False,
    user=Depends(current_user),
):
    fd, _, info = open_source(identity, path, user)
    if info.st_size > 64 * 1024**2:
        os.close(fd)
        raise HTTPException(413, "Die Web-Vorschau ist auf 64 MB begrenzt.")
    source = os.fdopen(fd, "rb")
    name = PurePosixPath(path).name
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    inline = preview and mime in ("image/png", "image/jpeg", "image/webp", "image/gif", "text/plain")

    def chunks():
        remaining = info.st_size
        while remaining > 0:
            chunk = source.read(min(128 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk

    return StreamingResponse(
        chunks(),
        media_type=mime if inline else "application/octet-stream",
        headers={
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": ("inline" if inline else "attachment")
            + "; filename*=UTF-8''"
            + quote(name),
        },
        background=BackgroundTask(source.close),
    )
