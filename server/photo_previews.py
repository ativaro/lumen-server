"""Bounded durable previews for enabled libraries, independent of open clients."""
import logging
import os

from fastapi import HTTPException
from .db import connection
from . import photos


def tick():
    if os.getenv("LUMEN_PHOTO_PREVIEWS", "true") != "true" or not photos.ready():
        return
    with connection() as scheduler:
        if not scheduler.execute("SELECT pg_try_advisory_xact_lock(86249053) AS acquired").fetchone()["acquired"]:
            return
        active = scheduler.execute(
            "SELECT actor_id FROM tasks WHERE photo_background AND state NOT IN ('completed','failed','cancelled','interrupted')"
        ).fetchall()
        if len(active) >= 2:
            return
        actors = {row["actor_id"] for row in active}
        candidates = scheduler.execute(
            """SELECT chosen.* FROM (
              SELECT DISTINCT ON (actor.id) f.id,actor.id AS actor_id,f.created
              FROM files f JOIN workspaces w ON w.id=f.workspace_id
              JOIN LATERAL (SELECT u.id FROM memberships m JOIN users u ON u.id=m.user_id
                WHERE m.workspace_id=w.id AND m.role='manager' AND u.active
                ORDER BY (u.id=w.owner_id) DESC,u.id LIMIT 1) actor ON true
              WHERE """ + photos.ELIGIBLE + """ AND f.mime LIKE 'image/%%'
              AND NOT EXISTS(SELECT 1 FROM photos p WHERE p.file_id=f.id)
              AND NOT EXISTS(SELECT 1 FROM tasks t WHERE
                (t.media_file=f.id AND t.kind IN ('photo_process','photo_analyze','photo_ocr'))
                OR (t.kind='photo_import' AND EXISTS(SELECT 1 FROM photo_import_items i
                  WHERE i.file_id=f.id AND i.import_id=t.photo_import_id)))
              AND NOT EXISTS(SELECT 1 FROM tasks busy WHERE busy.actor_id=actor.id AND busy.photo_background
                AND busy.state NOT IN ('completed','failed','cancelled','interrupted'))
              ORDER BY actor.id,f.created,f.id
            ) chosen ORDER BY chosen.created,chosen.id LIMIT %s""", (2 - len(active),),
        ).fetchall()
        for candidate in candidates:
            if candidate["actor_id"] in actors:
                continue
            user = {"id": candidate["actor_id"]}
            try:
                with connection(user["id"]) as db:
                    photo = photos.processing_original(db, candidate["id"], user)
                    if db.execute("SELECT 1 FROM photos WHERE file_id=%s", (photo["id"],)).fetchone():
                        continue
                    task = photos.submit_preview(db, photo, user,
                        key="photo-auto-v1:" + str(photo["id"]), background=True)
                    if task["photo_background"]:
                        actors.add(user["id"])
            except HTTPException:
                # Source rights or library availability may change after candidate selection.
                logging.getLogger("lumen.photos").info("photo.preview.skipped file_id=%s", candidate["id"])
