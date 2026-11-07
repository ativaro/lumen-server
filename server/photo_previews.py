"""Bounded local Photos work for enabled libraries, independent of open clients."""
import logging
import os

from fastapi import HTTPException
from .db import connection
from . import photos


# Retry accounting resets only after an explicit manual attempt, not after a tick/restart.
ANALYSIS_HISTORY = """LEFT JOIN LATERAL (
  SELECT t.*, (SELECT count(*) FROM tasks retry WHERE retry.media_file=f.id
    AND retry.kind='photo_analyze' AND retry.photo_background AND retry.state IN ('failed','interrupted')
    AND retry.created>coalesce((SELECT max(manual.created) FROM tasks manual
      WHERE manual.media_file=f.id AND manual.kind='photo_analyze' AND NOT manual.photo_background),'-infinity')) AS attempts
  FROM tasks t WHERE t.media_file=f.id AND t.kind='photo_analyze'
  ORDER BY t.created DESC,t.id DESC LIMIT 1
) analysis_task ON true"""
ANALYSIS_STATE = """CASE
  WHEN NOT library.auto_analysis THEN 'disabled'
  WHEN analysis_task.state IN ('paused','pause_requested') THEN 'paused'
  WHEN analysis_task.state='cancelled' THEN 'cancelled'
  WHEN analysis_task.state IN ('queued','running') THEN analysis_task.state
  WHEN analysis_task.state IN ('failed','interrupted') AND analysis_task.attempts>=3 THEN 'failed'
  WHEN analysis_task.state IN ('failed','interrupted')
    AND analysis_task.updated+interval '1 minute'*power(2,greatest(0,analysis_task.attempts-1))>now() THEN 'retry_waiting'
  ELSE 'pending' END"""


def producer_paused():
    with connection() as db:
        row = db.execute("""SELECT name FROM service_health
          WHERE name IN ('photos-producer-enabled','photos-producer-paused') AND seen>now()-interval '45 seconds'
          ORDER BY seen DESC LIMIT 1""").fetchone()
    return row['name']=='photos-producer-paused' if row else None


def analysis_task(db, photo, user, *, key, background=False):
    from .jobs import NewTask, submit

    replay = db.execute('SELECT 1 FROM tasks WHERE actor_id=%s AND idempotency_key=%s', (user['id'], key)).fetchone()
    existing = db.execute("""SELECT * FROM tasks WHERE media_file=%s AND kind='photo_analyze'
      AND state IN ('queued','running','paused','pause_requested') ORDER BY created DESC,id DESC LIMIT 1""",
      (photo['id'],)).fetchone() if not replay else None
    return existing or submit(NewTask(data_owner=photo['data_owner'], kind='photo_analyze',
        prompt='Personen und Motive erkennen: ' + photo['name'], media_file=photo['id'],
        idempotency_key=key, photo_background=background), user, transaction=db)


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
        from .photo_analysis import ready as analysis_ready
        candidates = scheduler.execute(
            """SELECT chosen.* FROM (
              SELECT DISTINCT ON (actor.id) f.id,actor.id AS actor_id,f.created,
                CASE WHEN p.file_id IS NULL THEN 'photo_process' ELSE 'photo_analyze' END AS kind,
                CASE WHEN p.file_id IS NULL THEN 0 ELSE 1 END AS priority,
                (SELECT max(prior.created) FROM tasks prior WHERE prior.actor_id=actor.id AND prior.photo_background) AS last_scheduled
              FROM files f
              JOIN photo_libraries library ON library.data_owner=f.data_owner AND library.enabled
              LEFT JOIN photos p ON p.file_id=f.id
              LEFT JOIN photo_analysis a ON a.file_id=f.id
              """ + ANALYSIS_HISTORY + """
              JOIN LATERAL (SELECT u.id FROM users u
                WHERE u.active AND lumen_data_actor_role(f.data_owner,u.id)='manager'
                ORDER BY (u.id=(f.data_owner).user_id) DESC,u.id LIMIT 1) actor ON true
              WHERE """ + photos.ELIGIBLE + """ AND f.mime LIKE 'image/%%'
              AND ((p.file_id IS NULL AND NOT EXISTS(SELECT 1 FROM tasks t WHERE
                  (t.media_file=f.id AND t.kind IN ('photo_process','photo_analyze','photo_ocr'))
                  OR (t.kind='photo_import' AND EXISTS(SELECT 1 FROM photo_import_items i
                    WHERE i.file_id=f.id AND i.import_id=t.photo_import_id))))
                OR (p.file_id IS NOT NULL AND a.file_id IS NULL AND %s AND (""" + ANALYSIS_STATE + """)='pending'
                  AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.media_file=f.id
                    AND t.kind IN ('photo_process','photo_ocr') AND t.state IN ('queued','running','paused','pause_requested'))))
              AND NOT EXISTS(SELECT 1 FROM tasks busy WHERE busy.actor_id=actor.id AND busy.photo_background
                AND busy.state NOT IN ('completed','failed','cancelled','interrupted'))
              ORDER BY actor.id,priority,f.created,f.id
            ) chosen ORDER BY priority,last_scheduled NULLS FIRST,created,id LIMIT %s""", (analysis_ready(), 2 - len(active)),
        ).fetchall()
        created = False
        for candidate in candidates:
            if candidate["actor_id"] in actors:
                continue
            user = {"id": candidate["actor_id"]}
            try:
                with connection(user["id"]) as db:
                    if os.getenv("LUMEN_PHOTO_PREVIEWS", "true") != "true":
                        return
                    photo = photos.processing_original(db, candidate["id"], user)
                    if candidate['kind']=='photo_process':
                        if db.execute("SELECT 1 FROM photos WHERE file_id=%s", (photo["id"],)).fetchone():
                            continue
                        task = photos.submit_preview(db, photo, user,
                            key="photo-auto-v1:" + str(photo["id"]), background=True)
                    else:
                        if not db.execute("SELECT 1 FROM photo_libraries WHERE data_owner=%s AND enabled AND auto_analysis",
                                          (photo['data_owner'],)).fetchone():
                            continue
                        if not db.execute("SELECT 1 FROM files f JOIN photo_libraries library ON library.data_owner=f.data_owner "
                                          + ANALYSIS_HISTORY + " WHERE f.id=%s AND (" + ANALYSIS_STATE + ")='pending'"
                                          " AND NOT EXISTS(SELECT 1 FROM photo_analysis a WHERE a.file_id=f.id)",
                                          (photo['id'],)).fetchone():
                            continue
                        from uuid import uuid4
                        task = analysis_task(db, photo, user, key='photo-auto-analysis:' + str(uuid4()), background=True)
                    if task["photo_background"]:
                        actors.add(user["id"])
                        created = True
            except HTTPException:
                # Source rights or library availability may change after candidate selection.
                logging.getLogger("lumen.photos").info("photo.preview.skipped file_id=%s", candidate["id"])
        return created
