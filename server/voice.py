"""Explicit CPU TTS: pinned model, private chunks, cancellable durable audio artifact."""

import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import wave
from fastapi import APIRouter, Depends, HTTPException
from .auth import admin_user
from .db import connection
from .speech import install_model, admin_user_check
from .voice_model import MODELS, BASE_URL, LANGUAGES, VERSION

router = APIRouter(prefix="/api/voice")


def root():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "voice-models"


def binary():
    return os.getenv("LUMEN_TTS_BIN", "/usr/local/bin/llama-tts")


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def resources():
    try:
        memory = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        return int(memory["MemTotal"].split()[0]) * 1024 >= 8 * 1024**3
    except (OSError, ValueError, KeyError):
        return False


def ready():
    return Path(binary()).is_file() and all(
        (root() / name).is_file() and (root() / name).stat().st_size == size for name, size, _ in MODELS
    )


def status():
    """Setup reply; GET /api/voice/status is served natively (R21)."""
    return {
        "ready": ready(),
        "resources": resources(),
        "engine": "llama.cpp " + VERSION,
        "download_bytes": sum(size for _, size, _ in MODELS),
        "languages": LANGUAGES,
        "local": True,
    }


@router.post("/setup")
def setup(user=Depends(admin_user)):
    if not Path(binary()).is_file():
        raise HTTPException(503, "Die Sprachausgabe fehlt im Server-Image. Bitte aktualisieren.")
    if not resources():
        raise HTTPException(409, "Die lokale Sprachausgabe benötigt mindestens 8 GB Server-RAM.")
    root().mkdir(mode=0o700, parents=True, exist_ok=True)
    with connection() as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86249005) ok").fetchone()["ok"]:
            raise HTTPException(409, "Ein Sprachmodell wird bereits installiert.")
        for partial in root().glob(".download-*"):
            partial.unlink(missing_ok=True)
        for name, size, expected in MODELS:
            path = root() / name
            if path.is_file() and path.stat().st_size == size and digest(path) == expected:
                continue
            if shutil.disk_usage(root()).free < size + 256 * 1024**2:
                raise HTTPException(507, "Nicht genug Speicher für das Sprachmodell.")
            install_model(path, BASE_URL + name, size, expected, lambda: admin_user_check(user))
    return status()


def chunks(text):
    # fixed small Unicode chunks bound vocoder memory; streaming engine when upstream matures.
    return textwrap.wrap(text, width=100, break_long_words=True, break_on_hyphens=False)


def render(task, check, progress):
    if not ready() or not resources():
        raise RuntimeError("Die lokale Sprachausgabe ist noch nicht bereit.")
    if task["speech_language"] not in LANGUAGES or not task["prompt"].strip() or len(task["prompt"]) > 18000:
        raise RuntimeError("Text oder Sprache ist für die Vertonung ungültig.")
    limit_file = Path("/sys/fs/cgroup/memory.max")
    if limit_file.is_file():
        limit_value = limit_file.read_text().strip()
        if limit_value != "max" and int(limit_value) < 6 * 1024**3:
            raise RuntimeError("Die Sprachausgabe benötigt ein Worker-Speicherlimit von mindestens 6 GB.")
    paths = [root() / name for name, _, _ in MODELS]
    if any(digest(path) != model[2] for path, model in zip(paths, MODELS)):
        raise RuntimeError("Das Sprachmodell ist beschädigt. Bitte erneut einrichten.")
    with connection() as limit:
        if not limit.execute("SELECT pg_try_advisory_xact_lock(86249006) ok").fetchone()["ok"]:
            raise RuntimeError("Eine Vertonung läuft bereits. Bitte danach erneut starten.")
        jobs = root().parent / "voice-jobs"
        jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=str(task["id"]) + "-", dir=jobs) as temporary:
            directory = Path(temporary)
            output = io.BytesIO()
            started = time.monotonic()
            parts = chunks(task["prompt"])
            with wave.open(output, "wb") as merged:
                merged.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                for index, part in enumerate(parts):
                    check()
                    progress(f"Vertonung · {index + 1}/{len(parts)}")
                    (directory / "text.txt").write_text(part)
                    with (directory / "engine.log").open("wb") as log:
                        process = subprocess.Popen(
                            [
                                sys.executable,
                                "-m",
                                "server.voice_exec",
                                str(directory),
                                binary(),
                                *(str(p) for p in paths),
                                task["speech_language"],
                                str(os.getpid()),
                            ],
                            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(directory)},
                            stdout=subprocess.DEVNULL,
                            stderr=log,
                            start_new_session=True,
                        )
                        chunk_start = time.monotonic()
                        try:
                            while process.poll() is None:
                                check()
                                if time.monotonic() - chunk_start > 120 or time.monotonic() - started > 1800:
                                    raise RuntimeError("Die Vertonung hat das Zeitlimit erreicht.")
                                time.sleep(0.5)
                            if process.returncode:
                                raise RuntimeError(
                                    "Die lokale Vertonung ist fehlgeschlagen. Prüfe den Serverspeicher."
                                )
                        finally:
                            if process.poll() is None:
                                process.terminate()
                                try:
                                    process.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    process.kill()
                                    process.wait(timeout=5)
                    # llama-tts returns success even at its generation cap. Never call a cut-off result complete.
                    log = (directory / "engine.log").read_text(errors="replace")
                    frames = re.search(r"generated (\d+) frames", log)
                    if not frames or int(frames[1]) >= 256:
                        raise RuntimeError(
                            "Die Stimme konnte einen Abschnitt nicht vollständig lesen. Bitte den Text kürzen."
                        )
                    with wave.open(str(directory / "audio.wav"), "rb") as audio:
                        if (
                            audio.getnchannels(),
                            audio.getsampwidth(),
                            audio.getframerate(),
                            audio.getcomptype(),
                        ) != (1, 2, 24000, "NONE"):
                            raise RuntimeError("Ungültiges Audioergebnis.")
                        count = audio.getnframes()
                        if not 0 < count <= 24000 * 21:
                            raise RuntimeError("Ungültige Audiolänge.")
                        content = audio.readframes(count)
                        if len(content) != count * 2 or output.tell() + len(content) > 64 * 1024**2:
                            raise RuntimeError("Das Audioergebnis überschreitet die sichere Dateigröße.")
                        merged.writeframes(content)
            check()
            return output.getvalue()


def cleanup(identity):
    for directory in (root().parent / "voice-jobs").glob(str(identity) + "-*"):
        if directory.is_dir() and not directory.is_symlink():
            shutil.rmtree(directory, ignore_errors=True)
