"""Previewed, resumable copies from explicitly attached read-only sources."""

import os
from uuid import UUID, uuid5

from fastapi import HTTPException

from .db import connection
from .photos import get_album
from .photo_library import destination as library_destination
from .sources import open_source
from .storage import target


def manifest(db, identity, write=False):
    row = db.execute("SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM photo_imports WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Import nicht gefunden.")
    if write and db.execute("SELECT lumen_data_role(%s) AS role", (row["data_owner"],)).fetchone()[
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


def validate(identity, owner, user):
    with connection(user["id"]) as db:
        row = manifest(db, identity, True)
        if row["data_owner"] != owner:
            raise HTTPException(403, "Import gehört zu einem anderen Projekt.")
        copying = db.execute(
            "SELECT 1 FROM photo_import_items WHERE import_id=%s AND state IN ('pending','failed') LIMIT 1",
            (identity,),
        ).fetchone()
        if copying:
            if row["folder_id"] is None:
                raise HTTPException(409, "Dieser Import hat noch kein Photos-Verzeichnis. Bitte eine neue Importvorschau erstellen.")
            library_destination(db, owner, row["folder_id"])
            if row["album_id"]:
                get_album(db, row["album_id"], owner, write=True)
    if copying:
        os.close(source_root(row, user))
        target(row["storage_target"])
    return row


def process(task, check, progress):
    from .rust_tools import _run

    check()
    progress("Fotoimport wird vorbereitet …")
    result = _run("photo-import", dict(task=str(task["id"]), generation=task["generation"]), mode="photo-import")
    check()
    if not isinstance(result, dict) or set(result) != {"summary"} or not isinstance(result["summary"], str):
        raise RuntimeError("Ungültiges Ergebnis des Fotoimports.")
    return result["summary"]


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
