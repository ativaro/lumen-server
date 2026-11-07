"""Local face/motif inference using the same fenced queue as photo previews."""

import math
import os
from pathlib import Path
import tempfile
from .photos import original
from .files import open_content
from .photo_jobs import root, run_codec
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
        "SELECT 1 FROM photo_libraries WHERE data_owner=%s AND enabled AND auto_analysis FOR SHARE",
        (task['data_owner'],),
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
    row = original(task["media_file"], user, task["data_owner"])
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
        _, result = run_codec(task, row, directory, "analysis", check, progress)
        return validate(result)
