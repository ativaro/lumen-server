"""Bounded photo processing; publication belongs to the fenced task transaction."""

import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import UUID, uuid5
from psycopg.types.json import Jsonb
from .db import connection
from .files import check_quota, open_content
from .photos import binary, original
from .storage import Objects, target

VERSION = 1


def root():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "photo-jobs"


def process(task, check, progress):
    user = {"id": task["actor_id"]}
    row = original(task["media_file"], user, task["workspace_id"])
    check()
    progress("Foto wird auf deinem Server verarbeitet …")
    root().mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=str(task["id"]) + "-", dir=root()) as temporary:
        directory = Path(temporary)
        digest, count = hashlib.sha256(), 0
        with open_content(row["id"]) as source, (directory / "original").open("xb") as out:
            while block := source.read(1024 * 1024):
                check()
                count += len(block)
                if count > 64 * 1024**2:
                    raise RuntimeError("Das Foto überschreitet das Größenlimit von 64 MiB.")
                digest.update(block)
                out.write(block)
        if count != row["size"] or digest.hexdigest() != row["sha256"]:
            raise RuntimeError("Der Foto-Inhalt stimmt nicht mit dieser Dateiversion überein.")
        with (directory / "metadata.json").open("wb") as output:
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "server.photo_exec",
                    temporary,
                    str(Path(binary()).resolve()),
                    str(os.getpid()),
                ],
                stdout=output,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": temporary},
            )
            began = time.monotonic()
            try:
                while child.poll() is None:
                    check()
                    original(row["id"], user, task["workspace_id"])
                    if time.monotonic() - began > 90:
                        raise RuntimeError("Die Bildverarbeitung hat das Zeitlimit erreicht.")
                    time.sleep(0.2)
                check()
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)
        output = directory / "metadata.json"
        if output.stat().st_size > 16384:
            raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
        try:
            data = json.loads(output.read_text())
        except (ValueError, UnicodeError):
            data = {}
        if child.returncode:
            if data.get("error") == "pixel_limit":
                raise RuntimeError("Dieses Bild überschreitet die Grenze von 40 Megapixeln für Vorschauen.")
            raise RuntimeError(
                "Das Bild konnte nicht verarbeitet werden. Prüfe JPEG/PNG-Datei und Serverspeicher."
            )
        if (
            data.get("format") not in ("jpeg", "png")
            or type(data.get("width")) is not int
            or type(data.get("height")) is not int
            or data["width"] <= 0
            or data["height"] <= 0
            or data["width"] * data["height"] > 40000000
        ):
            raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
        images = {}
        for kind in ("thumbnail", "preview"):
            path = directory / (kind + ".jpg")
            if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8 * 1024**2:
                raise RuntimeError("Die erzeugte Bildvorschau ist ungültig.")
            images[kind] = path.read_bytes()
            if not images[kind].startswith(b"\xff\xd8"):
                raise RuntimeError("Die erzeugte Bildvorschau ist ungültig.")
        return {"metadata": data, "images": images}


def output_ids(task):
    return {
        kind: uuid5(UUID(str(task["id"])), f"photos:{task['generation']}:{kind}")
        for kind in ("thumbnail", "preview")
    }


def publish(db, task, processed):
    # The caller holds the successful generation/state transition on the task.
    # Lock the current original until metadata and both previews commit together.
    row = db.execute(
        """SELECT * FROM files WHERE id=%s AND workspace_id=%s AND current AND NOT trashed
                        AND purpose='user' AND mime IN ('image/jpeg','image/png') FOR UPDATE""",
        (task["media_file"], task["workspace_id"]),
    ).fetchone()
    if not row:
        raise RuntimeError("Dieses Foto wurde während der Verarbeitung ersetzt oder entfernt.")
    data, images = processed["metadata"], processed["images"]
    previous = db.execute("SELECT * FROM photos WHERE file_id=%s", (row["id"],)).fetchone()
    if previous and previous["processor_version"] == VERSION:
        # Repeats verify/repair the same immutable previews instead of accumulating copies.
        # a processor version upgrade needs the retention migration planned in B8.
        for kind, content in images.items():
            old = db.execute("SELECT * FROM files WHERE id=%s", (previous[kind + "_id"],)).fetchone()
            Objects(target(old["storage_target"])).put(
                old["storage_key"] or str(old["id"]), io.BytesIO(content)
            )
        return
    check_quota(db, task["workspace_id"], sum(map(len, images.values())))
    destination = target(category="app_data")
    identities = output_ids(task)
    for kind, content in images.items():
        identity = identities[kind]
        Objects(destination).put(str(identity), io.BytesIO(content))
        db.execute(
            """INSERT INTO files(id,workspace_id,author_id,name,mime,size,sha256,family,
                      storage_target,purpose,saved_from)
                      VALUES(%s,%s,%s,%s,'image/jpeg',%s,%s,%s,%s,'photo_preview',%s)""",
            (
                identity,
                task["workspace_id"],
                task["actor_id"],
                kind + ".jpg",
                len(content),
                hashlib.sha256(content).hexdigest(),
                identity,
                destination["id"],
                row["id"],
            ),
        )
    db.execute(
        """INSERT INTO photos(file_id,workspace_id,thumbnail_id,preview_id,width,height,metadata,processor_version)
                  VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(file_id) DO UPDATE SET
                  thumbnail_id=excluded.thumbnail_id,preview_id=excluded.preview_id,width=excluded.width,
                  height=excluded.height,metadata=excluded.metadata,processor_version=excluded.processor_version,
                  processed_at=now()""",
        (
            row["id"],
            row["workspace_id"],
            identities["thumbnail"],
            identities["preview"],
            data["width"],
            data["height"],
            Jsonb(data),
            VERSION,
        ),
    )


def cleanup(identity):
    for directory in root().glob(str(identity) + "-*"):
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory)
    # Only this task's unpublished objects; never guess at other orphaned files.
    with connection() as db:
        task = db.execute("SELECT id,generation FROM tasks WHERE id=%s", (identity,)).fetchone()
        if task:
            keys = [str(key) for key in output_ids(task).values()]
            db.execute(
                """INSERT INTO storage_gc(target_id,key)
                          SELECT o.target_id,o.key FROM storage_objects o WHERE o.key=ANY(%s)
                          AND NOT EXISTS(SELECT 1 FROM files f WHERE f.storage_target=o.target_id
                          AND coalesce(f.storage_key,f.id::text)=o.key) ON CONFLICT DO NOTHING""",
                (keys,),
            )


def cleanup_finished(db):
    # Cancel may commit before a worker dies, so running-only recovery is insufficient.
    # A terminal task can no longer publish; wait out its lease before removing its files.
    rows = db.execute(
        """SELECT id FROM tasks WHERE kind='photo_process'
           AND state IN ('completed','cancelled','failed','interrupted') AND lease_until<now()
           ORDER BY lease_until FOR UPDATE SKIP LOCKED LIMIT 100"""
    ).fetchall()
    for row in rows:
        cleanup(row["id"])
        db.execute("UPDATE tasks SET lease_until=NULL WHERE id=%s", (row["id"],))
