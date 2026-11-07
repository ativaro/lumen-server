"""Bounded local Photos work for enabled libraries, independent of open clients."""
import os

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
        return False
    import json
    from pathlib import Path
    import subprocess
    import tempfile
    from .desktop_app_session import origin
    from .photo_analysis import ready as analysis_ready

    binary = Path(os.environ.get("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not binary.is_absolute():
        raise RuntimeError("The native photo executable must be an absolute operator path")
    env = {key: os.environ[key] for key in ("LUMEN_DATABASE_URL", "LUMEN_PHOTO_BIN", "LUMEN_PHOTO_PREVIEWS") if key in os.environ}
    env["LUMEN_ORIGIN"] = origin()
    from .rust_tools import database_url
    env["LUMEN_DATABASE_URL"] = database_url(env["LUMEN_DATABASE_URL"])
    with tempfile.TemporaryFile() as output:
        subprocess.run([str(binary), "photo-produce"],
            input=json.dumps({"previews_ready": True, "analysis_ready": analysis_ready()}).encode(),
            stdout=output, stderr=subprocess.DEVNULL, env=env, check=True, timeout=20)
        output.seek(0)
        raw = output.read(257)
    if len(raw) > 256:
        raise RuntimeError("Native photo response exceeds its bound")
    reply = json.loads(raw)
    if set(reply) != {"created"} or not isinstance(reply["created"], bool):
        raise RuntimeError("Invalid native photo response")
    return reply["created"]
