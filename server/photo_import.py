"""Previewed, resumable copies from explicitly attached read-only sources."""

import os
from pathlib import PurePosixPath
import stat
import tempfile
import time
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from .auth import current_user
from .content import event
from .db import connection
from .files import FolderName, check_quota, upload_destination
from .photos import get_album, ELIGIBLE
from .photo_library import destination as library_destination
from .sources import open_source
from .storage import Objects, target

router = APIRouter(prefix="/api/photos/imports")
FORMATS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def stamp(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


class Scan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: UUID
    path: str = Field(default="", max_length=2048)
    recursive: bool = True
    folder_id: UUID | None = None
    album_id: UUID | None = None


def manifest(db, identity, write=False):
    row = db.execute("SELECT *,lumen_role(workspace_id) IN ('manager','editor') AS can_write FROM photo_imports WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Import nicht gefunden.")
    if write and db.execute("SELECT lumen_role(%s) AS role", (row["workspace_id"],)).fetchone()[
        "role"
    ] not in ("manager", "editor"):
        raise HTTPException(403, "Dieser Bereich ist schreibgeschützt.")
    return row


def source_root(row, user):
    fd, source, info = open_source(row["source_id"], row["source_path"], user, True)
    if (info.st_dev, info.st_ino) != (
        row["source_device"],
        row["source_inode"],
    ):
        os.close(fd)
        raise HTTPException(409, "Die Importquelle wurde geändert. Bitte Vorschau neu erstellen.")
    return fd


@router.post("")
def scan(body: Scan, user=Depends(current_user)):
    workspace = upload_destination(user, body.folder_id)
    destination = target(category="photos")
    with connection(user["id"]) as db:
        body.folder_id = library_destination(db, workspace, body.folder_id)
        if body.album_id:
            get_album(db, body.album_id, write=True)
    fd, source, root_info = open_source(body.source_id, body.path, user, True)
    items, began = [], time.monotonic()

    def walk(directory, prefix, depth=0):
        if depth > 32:
            raise HTTPException(413, "Zu viele Unterordner. Bitte einen kleineren Ordner wählen.")
        with os.scandir(directory) as entries:
            for entry in entries:
                # A bounded preview is complete or rejected, never silently truncated.
                if len(items) >= 10000 or time.monotonic() - began > 20:
                    raise HTTPException(413, "Die Vorschau ist zu groß. Bitte einen Unterordner wählen.")
                path = str(PurePosixPath(prefix) / entry.name)
                try:
                    path.encode("utf-8")
                    if len(path) > 2048:
                        raise OSError("long path")
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        if body.recursive:
                            child = os.open(
                                entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory
                            )
                            try:
                                walk(child, path, depth + 1)
                            finally:
                                os.close(child)
                        continue
                    mime = FORMATS.get(PurePosixPath(path).suffix.lower(), "")
                    error = ""
                    if not stat.S_ISREG(info.st_mode):
                        error = "Symlinks und Spezialdateien werden nicht importiert."
                    elif not mime:
                        error = "Dieses Format wird noch nicht unterstützt."
                    elif info.st_size <= 0:
                        error = "Die Datei ist leer."
                    try:
                        FolderName(name=entry.name)
                    except ValueError:
                        error = "Ungültiger Dateiname."
                    items.append(
                        dict(path=path, size=info.st_size, stamp=stamp(info), mime=mime, error=error)
                    )
                except (OSError, UnicodeError):
                    items.append(
                        dict(
                            path=path.encode("utf-8", "replace").decode(),
                            size=0,
                            stamp=[],
                            mime="",
                            error="Datei oder Ordner nicht lesbar.",
                        )
                    )

    try:
        from .context import ensure_audience
        with connection(user["id"]) as db:
            ensure_audience(db, [source["workspace_id"]], workspace)
        walk(fd, body.path)
    finally:
        os.close(fd)
    identity = uuid4()
    with connection(user["id"]) as db:
        check_quota(db, workspace, 0)
        db.execute(
            "INSERT INTO photo_imports(id,workspace_id,source_id,source_path,source_device,source_inode,storage_target,folder_id,album_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                identity,
                workspace,
                body.source_id,
                body.path,
                root_info.st_dev,
                root_info.st_ino,
                destination["id"],
                body.folder_id,
                body.album_id,
            ),
        )
        for position, item in enumerate(sorted(items, key=lambda v: v["path"])):
            db.execute(
                "INSERT INTO photo_import_items(import_id,workspace_id,position,path,size,stamp,mime,state,error) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    identity,
                    workspace,
                    position,
                    item["path"],
                    item["size"],
                    Jsonb(item["stamp"]),
                    item["mime"],
                    "skipped" if item["error"] else "pending",
                    item["error"],
                ),
            )
    return report(identity, user=user)


@router.get("")
def listing(user=Depends(current_user)):
    with connection(user["id"]) as db:
        return db.execute(
            "SELECT id,source_path,created FROM photo_imports ORDER BY created DESC,id DESC LIMIT 50",
        ).fetchall()


@router.get("/{identity}")
def report(identity: UUID, after: int = Query(-1, ge=-1), user=Depends(current_user)):
    after = after if isinstance(after, int) else -1
    with connection(user["id"]) as db:
        row = manifest(db, identity)
        summary = db.execute(
            "SELECT state,count(*) AS count,coalesce(sum(size),0) AS bytes FROM photo_import_items WHERE import_id=%s GROUP BY state",
            (identity,),
        ).fetchall()
        items = db.execute(
            "SELECT position,path,size,mime,state,error,file_id,sha256 FROM photo_import_items WHERE import_id=%s AND position>%s ORDER BY position LIMIT 101",
            (identity, after),
        ).fetchall()
        task = db.execute(
            "SELECT id,state,error FROM tasks WHERE photo_import_id=%s ORDER BY created DESC,id DESC LIMIT 1",
            (identity,),
        ).fetchone()
        pending_previews = db.execute(
            "SELECT count(DISTINCT i.file_id) AS n FROM photo_import_items i JOIN files f ON f.id=i.file_id LEFT JOIN photos p ON p.file_id=f.id WHERE i.import_id=%s AND " + ELIGIBLE + " AND p.file_id IS NULL",
            (identity,),
        ).fetchone()["n"]
    with connection() as db:
        storage = db.execute(
            "SELECT name FROM storage_targets WHERE id=%s", (row["storage_target"],)
        ).fetchone()
    return {
        **{key:value for key,value in row.items() if key != "workspace_id"},
        "storage_name": storage["name"],
        "summary": summary,
        "previews_pending": pending_previews,
        "items": items[:100],
        "next_cursor": items[99]["position"] if len(items) > 100 else None,
        "task": task,
    }


class Start(BaseModel):
    request_id: UUID


@router.post("/{identity}/start")
def start(identity: UUID, body: Start, user=Depends(current_user)):
    from .jobs import NewTask, submit, get_task, public_task
    from .desktop_app_tasks import check_reader, read_result

    with connection(user["id"]) as db:
        check_reader(db, user)
        row = manifest(db, identity, True)
        task = submit(
            NewTask(
                workspace_id=row["workspace_id"],
                kind="photo_import",
                photo_import_id=identity,
                prompt="Lumen Fotos: Ordner importieren",
                idempotency_key="photo-import:" + str(body.request_id),
            ),
            user, transaction=db,
        )
        result = public_task(get_task(task['id'], user, transaction=db))
        read_result(db, task['id'], user)
        return result


def validate(identity, workspace, user):
    with connection(user["id"]) as db:
        row = manifest(db, identity, True)
        if row["workspace_id"] != workspace:
            raise HTTPException(403, "Import gehört zu einem anderen Projekt.")
        copying = db.execute(
            "SELECT 1 FROM photo_import_items WHERE import_id=%s AND state IN ('pending','failed') LIMIT 1",
            (identity,),
        ).fetchone()
        if copying:
            if row["folder_id"] is None:
                raise HTTPException(409, "Dieser Import hat noch kein Photos-Verzeichnis. Bitte eine neue Importvorschau erstellen.")
            library_destination(db, workspace, row["folder_id"])
            if row["album_id"]:
                get_album(db, row["album_id"], workspace, write=True)
    if copying:
        os.close(source_root(row, user))
        target(row["storage_target"])
    return row


def process(task, check, progress):
    user = {"id": task["actor_id"]}
    row = validate(task["photo_import_id"], task["workspace_id"], user)
    with connection(user["id"]) as db:
        items = db.execute(
            "SELECT * FROM photo_import_items WHERE import_id=%s AND state IN ('pending','failed') ORDER BY position",
            (row["id"],),
        ).fetchall()
    for index, item in enumerate(items):
        check()
        progress(f"Fotoimport: {index + 1} / {len(items)} – {item['path']}")
        try:
            copy_item(row, item, task, user, check)
        except HTTPException as error:
            check()
            if error.status_code in (401, 403, 404):
                raise
            with connection(user["id"]) as db:
                db.execute(
                    "UPDATE photo_import_items SET state='failed',error=%s WHERE import_id=%s AND position=%s AND state IN ('pending','failed')",
                    (str(error.detail), row["id"], item["position"]),
                )
    from . import photo_jobs

    with connection(user["id"]) as db:
        pending = db.execute(
            "SELECT DISTINCT i.file_id FROM photo_import_items i JOIN files f ON f.id=i.file_id LEFT JOIN photos p ON p.file_id=f.id WHERE i.import_id=%s AND " + ELIGIBLE + " AND p.file_id IS NULL",
            (row["id"],),
        ).fetchall()
    for item in pending:
        check()
        file_id = item["file_id"]
        preview_task = {**task, "media_file": file_id}
        try:
            data = photo_jobs.process(preview_task, check, progress)
            check()
            with connection(user["id"]) as db:
                valid = db.execute(
                    "SELECT id FROM tasks WHERE id=%s AND generation=%s AND state='running' AND lease_until>now() FOR UPDATE",
                    (task["id"], task["generation"]),
                ).fetchone()
                if not valid:
                    raise RuntimeError("Auftrag abgebrochen.")
                photo_jobs.publish(
                    db, {**preview_task, "id": uuid5(UUID(str(task["id"])), str(file_id))}, data
                )
                db.execute(
                    "UPDATE photo_import_items SET error='' WHERE import_id=%s AND file_id=%s",
                    (row["id"], file_id),
                )
        except (HTTPException, RuntimeError):
            check()
            with connection(user["id"]) as db:
                db.execute(
                    "UPDATE photo_import_items SET error='Original übernommen, Vorschau fehlgeschlagen. Import fortsetzen versucht die Vorschau erneut.' WHERE import_id=%s AND file_id=%s",
                    (row["id"], file_id),
                )
    result = report(row["id"], user=user)
    counts = {r["state"]: r["count"] for r in result["summary"]}
    return f"Fotoimport: {counts.get('imported', 0)} übernommen, {counts.get('duplicate', 0)} bereits vorhanden, {counts.get('skipped', 0)} übersprungen, {counts.get('failed', 0)} fehlgeschlagen; {result['previews_pending']} Vorschauen noch offen. Der Importbericht bleibt in Lumen Fotos verfügbar."


def copy_item(row, item, task, user, check):
    os.close(source_root(row, user))
    from .photo_jobs import root
    from .source_stream import verified_copy
    root().mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, _, info = open_source(row["source_id"], item["path"], user)
    with os.fdopen(fd, "rb") as source, tempfile.TemporaryFile(dir=root()) as out:
        if stamp(info) != item["stamp"]:
            raise HTTPException(409, "Die Datei hat sich seit der Vorschau geändert. Bitte neu scannen.")
        size = item['size']
        try:
            # Unmanaged sources are pinned by their pre/post filesystem stamp.
            digest = verified_copy(source, out, dict(size=size,sha256=None), root(), check)
        except ValueError:
            raise HTTPException(409, 'Die Datei wurde während des Imports geändert.') from None
        except OSError:
            raise HTTPException(503, 'Für den Import fehlt freier temporärer Speicher oder die Quelle ist nicht erreichbar.') from None
        if stamp(os.fstat(source.fileno())) != item["stamp"]:
            raise HTTPException(409, "Die Datei wurde während des Imports geändert.")
        out.seek(0)
        header = out.read(8)
        if not (
            item["mime"] == "image/jpeg"
            and header.startswith(b"\xff\xd8\xff")
            or item["mime"] == "image/png"
            and header == b"\x89PNG\r\n\x1a\n"
        ):
            raise HTTPException(422, "Dateiinhalt passt nicht zum Bildformat.")
        out.seek(0)
        check()
        with connection(user["id"]) as db:
            # The task lock fences each committed file against cancellation and old workers.
            valid = db.execute(
                "SELECT id FROM tasks WHERE id=%s AND generation=%s AND state='running' AND lease_until>now() FOR UPDATE",
                (task["id"], task["generation"]),
            ).fetchone()
            if not valid:
                raise RuntimeError("Auftrag abgebrochen.")
            check_quota(db, row["workspace_id"], 0)
            source_row = db.execute(
                "SELECT id,workspace_id FROM sources WHERE id=%s FOR SHARE",
                (row["source_id"],),
            ).fetchone()
            if not source_row:
                raise HTTPException(403, "Die Importquelle ist nicht mehr freigegeben.")
            from .context import ensure_audience
            ensure_audience(db, [source_row["workspace_id"]], row["workspace_id"])
            os.close(source_root(row, user))
            current = db.execute(
                "SELECT state FROM photo_import_items WHERE import_id=%s AND position=%s FOR UPDATE",
                (row["id"], item["position"]),
            ).fetchone()
            if current["state"] not in ("pending", "failed"):
                return
            library_destination(db, row["workspace_id"], row["folder_id"])
            if row["album_id"]:
                get_album(db, row["album_id"], write=True)
            old = db.execute(
                "SELECT id,family FROM files WHERE workspace_id=%s AND current AND NOT trashed AND purpose='user' AND mime IN ('image/jpeg','image/png') AND lumen_photo_contains(workspace_id,folder_id) AND sha256=%s ORDER BY created,id LIMIT 1",
                (row["workspace_id"], digest),
            ).fetchone()
            state = "duplicate" if old else "imported"
            if not old:
                name = PurePosixPath(item["path"]).name
                if db.execute(
                    "SELECT id FROM files WHERE workspace_id=%s AND name=%s AND folder_id IS NOT DISTINCT FROM %s AND current AND NOT trashed AND purpose='user'",
                    (row["workspace_id"], name, row["folder_id"]),
                ).fetchone():
                    raise HTTPException(
                        409, "Dateiname bereits vorhanden. Bitte einen anderen Zielordner wählen."
                    )
                identity = uuid5(row["id"], str(item["position"]))
                check_quota(db, row["workspace_id"], size)
                object_key = str(
                    uuid5(UUID(str(task["id"])), f"import:{task['generation']}:{item['position']}")
                )
                Objects(target(row["storage_target"])).put(object_key, out)
                old = db.execute(
                    "INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,folder_id,storage_target,storage_key) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id,family",
                    (
                        identity,
                        row["workspace_id"],
                        user["id"],
                        name,
                        item["mime"],
                        size,
                        digest,
                        identity,
                        row["folder_id"],
                        row["storage_target"],
                        object_key,
                    ),
                ).fetchone()
                event(db, row["workspace_id"], "file.created", {"id": str(identity)})
            if row["album_id"]:
                changed = db.execute(
                    "INSERT INTO photo_album_items(album_id,workspace_id,family,source_id) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    (row["album_id"], row["workspace_id"], old["family"], old["id"]),
                ).rowcount
                if changed:
                    db.execute("UPDATE photo_albums SET revision=revision+1 WHERE id=%s", (row["album_id"],))
            db.execute(
                "UPDATE photo_import_items SET state=%s,error='',file_id=%s,sha256=%s WHERE import_id=%s AND position=%s",
                (state, old["id"], digest, row["id"], item["position"]),
            )


def cleanup(identity):
    from . import photo_jobs

    photo_jobs.cleanup(identity)
    with connection() as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
        if not task:
            return
        items = db.execute(
            "SELECT position,file_id FROM photo_import_items WHERE import_id=%s", (task["photo_import_id"],)
        ).fetchall()
        keys = []
        for item in items:
            keys.append(str(uuid5(UUID(str(identity)), f"import:{task['generation']}:{item['position']}")))
            if item["file_id"]:
                preview = {**task, "id": uuid5(UUID(str(identity)), str(item["file_id"]))}
                keys.extend(str(key) for key in photo_jobs.output_ids(preview).values())
        db.execute(
            "INSERT INTO storage_gc(target_id,key) SELECT o.target_id,o.key FROM storage_objects o WHERE o.key=ANY(%s) AND NOT EXISTS(SELECT 1 FROM files f WHERE f.storage_target=o.target_id AND coalesce(f.storage_key,f.id::text)=o.key) ON CONFLICT DO NOTHING",
            (keys,),
        )
