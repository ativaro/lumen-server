"""Bounded photo processing; publication belongs to the fenced task transaction."""

import hashlib
import io
import json
import os
from pathlib import Path
import selectors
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
from .photo_formats import SQL_MIMES
from .storage import Objects, target

VERSION = 1


def root():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "photo-jobs"


def run_codec(task, row, directory, mode, check, progress):
    from .photo_analysis import python, models
    from .photo_edit_models import root as model_root
    from .photo_ocr import binary as ocr_binary

    native = Path(os.getenv("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not native.is_absolute():
        raise RuntimeError("Der Pfad zur Fotoverarbeitung ist ungültig.")
    env = {"LUMEN_CODEC_PYTHON": sys.executable, "LUMEN_PHOTO_AI_PYTHON": python(),
           "LUMEN_PHOTO_BIN": str(Path(binary()).resolve()), "LUMEN_PHOTO_MODELS": str(models()),
           "LUMEN_PHOTO_EDIT_MODELS": str(model_root()),
           "LUMEN_PHOTO_OCR_BIN": ocr_binary()}
    stages = {
        "edit_source": "Bildbearbeitung wird farbtreu und speicherschonend vorbereitet …",
        "preview_source": "Vorschau wird speicherschonend vorbereitet …",
        "model": "Bild wird mit lokalen Modellen bearbeitet …",
        "ocr": "Text wird lokal erkannt (Deutsch und Englisch) …",
    }
    with subprocess.Popen([str(native), "photo-codec", str(directory), str(os.getpid()), mode, row["mime"]],
                          env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0) as child:
        report = None
        began = time.monotonic()
        budget = 90 + 90 + (900 if row["mime"].startswith("video/") else 90)
        budget = 180 if mode == "analysis" else budget
        report_limit = 1024 * 1024 if mode == "analysis" else 32768
        budget += 900 if mode == "enhanced" else 150 if mode == "ocr" else 0
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(child.stdout, selectors.EVENT_READ)
                while True:
                    check()
                    original(row["id"], {"id": task["actor_id"]}, task["data_owner"])
                    if time.monotonic() - began > budget + 5:
                        raise RuntimeError("Die Bildverarbeitung hat das Zeitlimit erreicht.")
                    if ready.select(.2):
                        line = child.stdout.readline(report_limit + 1)
                        if not line:
                            break
                        if len(line) > report_limit or not line.endswith(b"\n"):
                            raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
                        if line.startswith(b"result:"):
                            if report is not None:
                                raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
                            report = json.loads(line[7:])
                            continue
                        phase = line.decode("ascii").strip()
                        if phase in stages:
                            progress(stages[phase])
            child.wait(timeout=3)
            check()
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)
    errors = {
        10: ("Das Bild konnte nicht für die Bearbeitung vorbereitet werden. Das Original bleibt erhalten."
             if mode in ("edit", "enhanced") else "Die Bildvorschau konnte nicht erstellt werden. Prüfe Bildformat, Arbeitsspeicher und Verarbeitungszeit. Das Original bleibt erhalten."),
        11: "Die lokale KI-Bearbeitung ist fehlgeschlagen. Eingabe höchstens 8 MP, Ausgabe höchstens 40 MP; prüfe Modelle und Serverspeicher.",
        13: "Die Bildvorschau konnte nicht für die Anzeige aufbereitet werden. Das Original bleibt erhalten.",
        14: "Die Texterkennung ist fehlgeschlagen. Prüfe Bild und lokale Sprachdaten.",
        16: "Die lokale Fotoanalyse ist fehlgeschlagen. Prüfe Modelle und Serverspeicher.",
        15: "Die Bildverarbeitung lieferte ungültige Metadaten.",
        124: "Die Bildverarbeitung hat das Zeitlimit erreicht.",
    }
    if child.returncode not in (0, 12):
        raise RuntimeError(errors.get(child.returncode, "Die sichere Fotoverarbeitung ist nicht verfügbar."))
    if not isinstance(report, dict):
        raise RuntimeError("Die Bildverarbeitung lieferte ungültige Metadaten.")
    return child.returncode, report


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

        enhanced = (task.get("photo_recipe") or {}).get("operation") in ("cutout", "upscale", "restore")
        mode = "ocr" if task["kind"] == "photo_ocr" else "enhanced" if enhanced else "edit" if task.get("photo_recipe") else "preview"
        code, data = run_codec(task, row, directory, mode, check, progress)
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
            if model_report.is_symlink() or not model_report.is_file() or model_report.stat().st_size > 16384:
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
            if variant.is_symlink() or not variant.is_file() or not 0 < variant.stat().st_size <= 64 * 1024**2:
                raise RuntimeError("Die Bildvariante überschreitet die Ausgabegrenze von 64 MiB.")
            result["variant"] = variant.read_bytes()
            if not result["variant"].startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Die Bildvariante ist ungültig.")
        if task["kind"] == "photo_ocr":
            output = directory / "text.txt"
            if output.is_symlink() or not output.is_file() or output.stat().st_size > 1024**2:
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
