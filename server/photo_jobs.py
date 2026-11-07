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
from .content import event
from .db import connection
from .files import check_quota, open_content
from .photos import binary, original
from .photo_formats import PREVIEW_FORMATS, SQL_MIMES
from .storage import Objects, target

VERSION = 1


def root():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "photo-jobs"


def process(task, check, progress):
    user = {"id": task["actor_id"]}
    row = original(task["media_file"], user, task["data_owner"])
    check()
    progress("Foto wird auf deinem Server verarbeitet …")
    root().mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=str(task["id"]) + "-", dir=root()) as temporary:
        directory = Path(temporary)
        from .source_stream import verified_copy
        with open_content(row["id"]) as source, (directory / "original").open("xb") as out:
            verified_copy(source, out, row, directory, check)
        if task.get("photo_recipe"):
            (directory / "recipe.json").write_text(json.dumps(task["photo_recipe"]))

        def run(command, output_name, timeout):
            with (directory / output_name).open("wb") as output:
                child = subprocess.Popen(
                    command,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    env={
                        "PATH": "/usr/local/bin:/usr/bin:/bin",
                        "LANG": "C.UTF-8",
                        "HOME": temporary,
                        "PYTHONDONTWRITEBYTECODE": "1",
                        "OMP_NUM_THREADS": "2",
                        "OPENBLAS_NUM_THREADS": "1",
                    },
                )
                began = time.monotonic()
                try:
                    while child.poll() is None:
                        check()
                        original(row["id"], user, task["data_owner"])
                        if time.monotonic() - began > timeout:
                            raise RuntimeError("Die Bildverarbeitung hat das Zeitlimit erreicht.")
                        try:
                            child.wait(timeout=0.2)
                        except subprocess.TimeoutExpired:
                            pass
                    check()
                finally:
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait(timeout=3)
                return child.returncode

        enhanced = (
            task.get("photo_recipe", {}).get("operation", "basic") in ("cutout", "upscale", "restore")
            if task.get("photo_recipe")
            else False
        )
        if task.get("photo_recipe"):
            from .photo_analysis import python
            progress("Bildbearbeitung wird farbtreu und speicherschonend vorbereitet …")
            if run([python(), "-m", "server.photo_decode", temporary, str(os.getpid()), row["mime"], "edit"], "decode.log", 90):
                raise RuntimeError("Das Bild konnte nicht für die Bearbeitung vorbereitet werden. Das Original bleibt erhalten.")
        if enhanced:
            from .photo_analysis import python
            from .photo_edit_models import root as model_root

            progress("Bild wird mit lokalen Modellen bearbeitet …")
            code = run(
                [
                    python(),
                    "-m",
                    "server.photo_edit_inference",
                    temporary,
                    str(model_root()),
                    str(os.getpid()),
                ],
                "model.json",
                900,
            )
            if code:
                raise RuntimeError(
                    "Die lokale KI-Bearbeitung ist fehlgeschlagen. Eingabe höchstens 8 MP, Ausgabe höchstens 40 MP; prüfe Modelle und Serverspeicher."
                )
            (directory / "recipe.json").rename(directory / "applied-recipe.json")
        if task["kind"] == "photo_ocr":
            (directory / "ocr.request").touch()
        if not task.get('photo_recipe'):
            from .photo_analysis import python
            progress('Vorschau wird speicherschonend vorbereitet …')
            video = row['mime'].startswith('video/')
            command = [python(), '-m', 'server.photo_video_exec', temporary, str(os.getpid())] if video else [python(), '-m', 'server.photo_decode', temporary, str(os.getpid()), row['mime']]
            if run(command, 'decode.log', 900 if video else 90):
                raise RuntimeError('Die Bildvorschau konnte nicht erstellt werden. Prüfe Bildformat, Arbeitsspeicher und Verarbeitungszeit. Das Original bleibt erhalten.')
        code = run(
            [
                sys.executable,
                "-m",
                "server.photo_exec",
                temporary,
                str(Path(binary()).resolve()),
                str(os.getpid()),
                "ocr"
                if task["kind"] == "photo_ocr"
                else "enhanced"
                if enhanced
                else "edit"
                if task.get("photo_recipe")
                else "preview",
            ],
            "metadata.json",
            90,
        )
        output = directory / "metadata.json"
        if output.stat().st_size > 16384:
            raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
        try:
            data = json.loads(output.read_text())
        except (ValueError, UnicodeError):
            data = {}
        if code:
            if data.get("error") == "color_profile":
                raise RuntimeError(
                    "Dieses Foto enthält ein Farbprofil oder mehr als 8 Bit Farbtiefe. Diese Bearbeitung ist noch nicht freigegeben; das Original bleibt unverändert."
                )
            if data.get("error") == "invalid_recipe":
                raise RuntimeError(
                    "Die gewählte Bearbeitung ist ungültig oder überschreitet die Grenze für Ausschnitt oder Pinselarbeit."
                )
            if data.get("error") == "resource_budget":
                raise RuntimeError('Für diese Bearbeitung reicht der verfügbare Arbeitsspeicher nicht aus. Das Original bleibt erhalten.')
            raise RuntimeError(
                "Das Bild konnte nicht verarbeitet werden. Prüfe JPEG/PNG-Datei und Serverspeicher."
            )
        if (
            data.get("format") not in PREVIEW_FORMATS
            or type(data.get("width")) is not int
            or type(data.get("height")) is not int
            or data["width"] <= 0
            or data["height"] <= 0
        ):
            raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
        from .photo_analysis import python
        if run([python(), "-m", "server.photo_decode", temporary, str(os.getpid()), row["mime"], "delivery"], "delivery.log", 90):
            raise RuntimeError("Die Bildvorschau konnte nicht für die Anzeige aufbereitet werden. Das Original bleibt erhalten.")
        images = {}
        for kind in ("thumbnail", "preview"):
            path = directory / (kind + ".webp")
            if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 8 * 1024**2:
                raise RuntimeError("Die erzeugte Bildvorschau ist ungültig.")
            images[kind] = path.read_bytes()
            if images[kind][:4] != b"RIFF" or images[kind][8:12] != b"WEBP":
                raise RuntimeError("Die erzeugte Bildvorschau ist ungültig.")
        result = {"metadata": data, "images": images}
        if row['mime'].startswith('video/'):
            report = json.loads((directory / 'preview-source.json').read_text())
            data.update({key: report[key] for key in ('duration_ms', 'video_codec')})
            playback = directory / 'playback.mp4'
            if playback.is_symlink() or not playback.is_file() or not 0 < playback.stat().st_size <= 128 * 1024**2:
                raise RuntimeError('Die Videowiedergabe konnte nicht vorbereitet werden. Das Original bleibt erhalten.')
            result['playback'] = playback.read_bytes()
            if result['playback'][4:8] != b'ftyp':
                raise RuntimeError('Die erzeugte Videodatei ist ungültig.')
        if enhanced:
            from .photo_edit_models import MODEL_FILES

            model_report = directory / "model.json"
            if model_report.stat().st_size > 16384:
                raise RuntimeError("Ungültiger Modellbericht.")
            report = json.loads(model_report.read_text())
            expected = {
                name: MODEL_FILES[name]
                for name in (
                    ["u2net.pth"]
                    if task["photo_recipe"]["operation"] == "cutout"
                    else ["realesr-general-x4v3.pth", "realesr-general-wdn-x4v3.pth"]
                )
            }
            if (
                report.get("models") != expected
                or report.get("width") != data["width"]
                or report.get("height") != data["height"]
            ):
                raise RuntimeError("Modellbericht und Bildvariante stimmen nicht überein.")
            result["models"] = expected
        if task.get("photo_recipe"):
            variant = directory / "variant.png"
            if not variant.is_file() or not 0 < variant.stat().st_size <= 64 * 1024**2:
                raise RuntimeError("Die Bildvariante überschreitet die Ausgabegrenze von 64 MiB.")
            result["variant"] = variant.read_bytes()
            if not result["variant"].startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Die Bildvariante ist ungültig.")
        if task["kind"] == "photo_ocr":
            from .photo_ocr import binary as ocr_binary

            progress("Text wird lokal erkannt (Deutsch und Englisch) …")
            code = run(
                [sys.executable, "-m", "server.photo_ocr_exec", temporary, ocr_binary(), str(os.getpid())],
                "text.txt",
                150,
            )
            output = directory / "text.txt"
            if code or output.stat().st_size > 1024**2:
                raise RuntimeError("Die Texterkennung ist fehlgeschlagen. Prüfe Bild und lokale Sprachdaten.")
            text = output.read_text(encoding="utf-8").strip()
            if len(text) > 160000:
                raise RuntimeError("Der erkannte Text überschreitet die Grenze von 160.000 Zeichen.")
            result["text"] = text
        return result


def output_ids(task):
    return {
        kind: uuid5(UUID(str(task["id"])), f"photos:{task['generation']}:{kind}")
        for kind in ("thumbnail", "preview", "playback")
    }


def publish(db, task, processed):
    check_quota(db, task["data_owner"], 0)
    # The caller holds the successful generation/state transition on the task.
    # Lock the current original until metadata and both previews commit together.
    row = db.execute(
        f"""SELECT * FROM files WHERE id=%s AND data_owner=%s AND current AND NOT trashed
                        AND purpose='user' AND mime IN ({SQL_MIMES}) AND lumen_photo_contains(data_owner,folder_id) FOR UPDATE""",
        (task["media_file"], task["data_owner"]),
    ).fetchone()
    if not row:
        raise RuntimeError("Dieses Foto wurde während der Verarbeitung ersetzt oder entfernt.")
    data, images = processed["metadata"], processed["images"]
    previous = db.execute("SELECT * FROM photos WHERE file_id=%s", (row["id"],)).fetchone()
    if 'playback' in processed:
        content = processed['playback']
        identity = (previous['metadata'].get('playback_id') if previous else None) or output_ids(task)['playback']
        old = db.execute('SELECT * FROM files WHERE id=%s FOR UPDATE', (identity,)).fetchone()
        digest = hashlib.sha256(content).hexdigest()
        check_quota(db, task['data_owner'], max(0, len(content) - (old['size'] if old else 0)))
        destination = target(old['storage_target']) if old else target(category='photos')
        old_key = (old['storage_key'] or str(old['id'])) if old else None
        key = old_key if old and old['sha256'] == digest else str(output_ids(task)['playback'])
        Objects(destination).put(key, io.BytesIO(content))
        if old:
            db.execute('UPDATE files SET storage_key=%s,sha256=%s,size=%s,version=version+1,revision=revision+1,updated=now() WHERE id=%s',
                       (key, digest, len(content), identity))
            if key != old_key:
                db.execute('INSERT INTO storage_gc(target_id,key) VALUES(%s,%s) ON CONFLICT DO NOTHING', (destination['id'], old_key))
        else:
            db.execute("""INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,storage_target,purpose,saved_from)
                          VALUES(%s,%s,%s,'playback.mp4','video/mp4',%s,%s,%s,%s,'photo_preview',%s)""",
                       (identity, task['data_owner'], task['actor_id'], len(content), digest, identity, destination['id'], row['id']))
        data['playback_id'] = str(identity)
    if previous:
        old_images = {
            kind: db.execute(
                "SELECT * FROM files WHERE id=%s FOR UPDATE", (previous[kind + "_id"],)
            ).fetchone()
            for kind in images
        }
        check_quota(
            db, task["data_owner"], max(0, sum(len(images[k]) - old_images[k]["size"] for k in images))
        )
        for kind, content in images.items():
            old = old_images[kind]
            digest = hashlib.sha256(content).hexdigest()
            old_key = old["storage_key"] or str(old["id"])
            new_key = old_key if digest == old["sha256"] else str(output_ids(task)[kind])
            Objects(target(old["storage_target"])).put(new_key, io.BytesIO(content))
            if new_key != old_key:
                db.execute(
                    "UPDATE files SET storage_key=%s,sha256=%s,size=%s,name=%s,mime='image/webp',version=version+1,revision=revision+1,updated=now() WHERE id=%s",
                    (new_key, digest, len(content), kind + ".webp", old["id"]),
                )
                db.execute(
                    "INSERT INTO storage_gc(target_id,key) SELECT %s,%s WHERE NOT EXISTS(SELECT 1 FROM files WHERE storage_target=%s AND coalesce(storage_key,id::text)=%s) ON CONFLICT DO NOTHING",
                    (old["storage_target"], old_key, old["storage_target"], old_key),
                )
        db.execute(
            "UPDATE photos SET width=%s,height=%s,metadata=%s,processor_version=%s,processed_at=now() WHERE file_id=%s",
            (data["width"], data["height"], Jsonb(data), VERSION, row["id"]),
        )
        event(db, task["data_owner"], "photos.changed", {"id": str(row["id"])})
        return
    check_quota(db, task["data_owner"], sum(map(len, images.values())))
    destination = target(category="photos")
    identities = output_ids(task)
    for kind, content in images.items():
        identity = identities[kind]
        Objects(destination).put(str(identity), io.BytesIO(content))
        db.execute(
            """INSERT INTO files(id,data_owner,author_id,name,mime,size,sha256,family,
                      storage_target,purpose,saved_from)
                      VALUES(%s,%s,%s,%s,'image/webp',%s,%s,%s,%s,'photo_preview',%s)""",
            (
                identity,
                task["data_owner"],
                task["actor_id"],
                kind + ".webp",
                len(content),
                hashlib.sha256(content).hexdigest(),
                identity,
                destination["id"],
                row["id"],
            ),
        )
    db.execute(
        """INSERT INTO photos(file_id,data_owner,thumbnail_id,preview_id,width,height,metadata,processor_version)
                  VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(file_id) DO UPDATE SET
                  thumbnail_id=excluded.thumbnail_id,preview_id=excluded.preview_id,width=excluded.width,
                  height=excluded.height,metadata=excluded.metadata,processor_version=excluded.processor_version,
                  processed_at=now()""",
        (
            row["id"],
            row["data_owner"],
            identities["thumbnail"],
            identities["preview"],
            data["width"],
            data["height"],
            Jsonb(data),
            VERSION,
        ),
    )
    event(db, task["data_owner"], "photos.changed", {"id": str(row["id"])})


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
        """SELECT id,kind FROM tasks WHERE kind IN ('photo_process','photo_analyze','photo_import','photo_edit','photo_ocr')
           AND state IN ('completed','cancelled','failed','interrupted') AND lease_until<now()
           ORDER BY lease_until FOR UPDATE SKIP LOCKED LIMIT 100"""
    ).fetchall()
    for row in rows:
        if row["kind"] == "photo_edit":
            from .photo_edits import cleanup as cleanup_edit

            cleanup_edit(row["id"])
        elif row["kind"] == "photo_import":
            from .photo_import import cleanup as cleanup_import

            cleanup_import(row["id"])
        else:
            cleanup(row["id"])
        db.execute("UPDATE tasks SET lease_until=NULL WHERE id=%s", (row["id"],))
