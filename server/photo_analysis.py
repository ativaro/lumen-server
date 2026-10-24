"""Local face/motif inference using the same fenced queue as photo previews."""

import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4
from psycopg.types.json import Jsonb
from .photos import original
from .photo_formats import SQL_MIMES
from .files import open_content
from .photo_jobs import root
from .photo_categories import CATEGORIES
from .photo_models import MODEL_FILES

VERSION = "dlib-resnet-v1-clip-laion2b-v1"


def python():
    return os.getenv("LUMEN_PHOTO_AI_PYTHON", "/opt/photo-ai/bin/python")


def models():
    return Path(os.getenv("LUMEN_PHOTO_MODELS", "/opt/photo-models")).resolve()


def ready():
    return Path(python()).is_file() and all((models() / name).is_file() for name in MODEL_FILES)


def check_background(db, task):
    if task.get('photo_background') and not db.execute(
        "SELECT 1 FROM photo_libraries WHERE workspace_id=%s AND enabled AND auto_analysis FOR SHARE",
        (task['workspace_id'],),
    ).fetchone():
        raise RuntimeError('Die automatische Fotoanalyse wurde für diese Bibliothek deaktiviert.')


def validate(data):
    faces, categories = data.get("faces"), data.get("categories")
    if (
        not isinstance(faces, list)
        or len(faces) > 100
        or not isinstance(categories, list)
        or len(categories) > 10
    ):
        raise RuntimeError("Ungültiges Analyseergebnis.")
    for face in faces:
        for key, length in (("box", 4), ("embedding", 128)):
            values = face.get(key)
            if (
                not isinstance(values, list)
                or len(values) != length
                or any(type(v) not in (float, int) or not math.isfinite(v) for v in values)
            ):
                raise RuntimeError("Ungültiges Gesichtsergebnis.")
        x, y, w, h = face["box"]
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1.001 or y + h > 1.001:
            raise RuntimeError("Ungültiger Gesichtsausschnitt.")
    if len({c.get("category") for c in categories}) != len(categories):
        raise RuntimeError("Doppelte Motive.")
    for c in categories:
        if (
            c.get("category") not in CATEGORIES
            or type(c.get("confidence")) not in (int, float)
            or not 0 <= c["confidence"] <= 1
        ):
            raise RuntimeError("Ungültiges Motiv.")
    return data


def process(task, check, progress):

    user = {"id": task["actor_id"]}
    row = original(task["media_file"], user, task["workspace_id"])
    from .db import connection

    with connection(user["id"]) as db:
        if db.execute("SELECT 1 FROM photo_analysis WHERE file_id=%s", (row["id"],)).fetchone():
            return None  # Preserve names and user corrections on retries.
    check()
    progress("Personen und Motive werden lokal erkannt …")
    root().mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=str(task["id"]) + "-", dir=root()) as temporary:
        directory = Path(temporary)
        from .source_stream import verified_copy
        with open_content(row["id"]) as source, (directory / "original").open("xb") as out:
            verified_copy(source, out, row, directory, check)
        (directory / 'source-mime.json').write_text(json.dumps({'mime':row['mime']}))
        with (directory / "result.json").open("wb") as output:
            child = subprocess.Popen(
                [python(), "-m", "server.photo_inference", temporary, str(models()), str(os.getpid())],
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
                    "HF_HUB_OFFLINE": "1",
                    "TRANSFORMERS_OFFLINE": "1",
                },
            )
            began = time.monotonic()
            try:
                while child.poll() is None:
                    check()
                    original(row["id"], user, task["workspace_id"])
                    if time.monotonic() - began > 180:
                        raise RuntimeError("Die Fotoanalyse hat das Zeitlimit erreicht.")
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
        path = directory / "result.json"
        if child.returncode or path.stat().st_size > 512 * 1024:
            raise RuntimeError("Die lokale Fotoanalyse ist fehlgeschlagen. Prüfe Modelle und Serverspeicher.")
        return validate(json.loads(path.read_text()))


def publish(db, task, data):
    from .photo_discover import lock

    lock(db, task["workspace_id"])
    check_background(db, task)
    row = db.execute(
        f"SELECT id FROM files WHERE id=%s AND workspace_id=%s AND current AND NOT trashed AND purpose='user' AND mime IN ({SQL_MIMES}) AND lumen_photo_contains(workspace_id,folder_id) FOR UPDATE",
        (task["media_file"], task["workspace_id"]),
    ).fetchone()
    if not row:
        raise RuntimeError("Dieses Foto wurde während der Analyse ersetzt oder entfernt.")
    if db.execute("SELECT 1 FROM photo_analysis WHERE file_id=%s", (row["id"],)).fetchone():
        return
    validate(data)
    # bounded household matching; replace with an index above 10,000 visible faces.
    candidates = db.execute(
        """SELECT x.person_id,x.embedding FROM photo_faces x JOIN files f ON f.id=x.file_id
        WHERE x.workspace_id=%s AND NOT x.hidden AND f.current AND NOT f.trashed AND f.purpose='user' AND lumen_photo_contains(f.workspace_id,f.folder_id) ORDER BY x.id LIMIT 10001""",
        (task["workspace_id"],),
    ).fetchall()
    if len(candidates) + len(data["faces"]) > 10000:
        raise RuntimeError(
            "Die Personenerkennung unterstützt derzeit bis zu 10 000 sichtbare Gesichter je Projekt."
        )
    used = set()
    for face in data["faces"]:
        # More conservative than dlib's 0.6 example; never merge two faces in the same photo.
        best = min(
            (
                (sum((a - b) ** 2 for a, b in zip(face["embedding"], c["embedding"])), c["person_id"])
                for c in candidates
                if c["person_id"] not in used
            ),
            default=(1, None),
            key=lambda v: v[0],
        )
        person = best[1] if best[0] < 0.50**2 else uuid4()
        if best[0] >= 0.50**2:
            db.execute(
                "INSERT INTO photo_people(id,workspace_id) VALUES(%s,%s)", (person, task["workspace_id"])
            )
        db.execute(
            "INSERT INTO photo_faces(id,workspace_id,file_id,person_id,box,embedding) VALUES(%s,%s,%s,%s,%s,%s)",
            (uuid4(), task["workspace_id"], row["id"], person, face["box"], face["embedding"]),
        )
        db.execute("UPDATE photo_people SET revision=revision+1 WHERE id=%s", (person,))
        used.add(person)
    db.execute(
        "INSERT INTO photo_analysis(file_id,workspace_id,model,categories) VALUES(%s,%s,%s,%s)",
        (row["id"], task["workspace_id"], VERSION, Jsonb(data["categories"])),
    )
