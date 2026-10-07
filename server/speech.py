"""Optional local speech model and bounded cancellable WAV transcription."""

import asyncio
from contextlib import contextmanager
import threading
from uuid import UUID
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
import wave
from fastapi import APIRouter, Depends, HTTPException, Request
from .auth import current_user, admin_user
from .db import connection
from .files import file_record, open_content
from .speech_model import MODEL_URL, MODEL_HASH, MODEL_SIZE, VERSION

router = APIRouter(prefix="/api/speech")


def model_path():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "speech-models" / "small-q5_1.bin"


def binary():
    return os.getenv("LUMEN_WHISPER_BIN", "/usr/local/bin/whisper-cli")


def ready():
    model = model_path()
    return model.is_file() and model.stat().st_size == MODEL_SIZE and Path(binary()).is_file()


@router.get("/status")
def status(user=Depends(current_user)):
    return {
        "ready": ready(),
        "engine": "whisper.cpp " + VERSION,
        "model": "small-q5_1",
        "download_bytes": MODEL_SIZE,
        "local": True,
    }


@router.post("/setup")
def setup(user=Depends(admin_user)):
    if not Path(binary()).is_file():
        raise HTTPException(503, "Die Spracherkennung fehlt im Server-Image. Bitte aktualisieren.")
    path = model_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connection() as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86249003) ok").fetchone()["ok"]:
            raise HTTPException(409, "Ein Sprachmodell wird bereits installiert.")
        for partial in path.parent.glob(".download-*"):
            partial.unlink(missing_ok=True)
        if ready() and hashlib.sha256(path.read_bytes()).hexdigest() == MODEL_HASH:
            return status(user)
        install_model(path, MODEL_URL, MODEL_SIZE, MODEL_HASH, lambda: admin_user_check(user))
    return status(user)


def install_model(path, url, expected_size, expected_hash, check):
    """Fixed caller-owned URL/digest only. Stream large assets within API memory limits."""
    fd, temporary = tempfile.mkstemp(prefix=".download-", dir=path.parent)
    try:
        digest = hashlib.sha256()
        size = 0
        started = time.monotonic()
        with os.fdopen(fd, "wb") as destination, urlopen(url, timeout=30) as source:
            while block := source.read(1024 * 1024):
                size += len(block)
                if size > expected_size or time.monotonic() - started > 600:
                    raise ValueError("Model download limit")
                digest.update(block)
                destination.write(block)
            destination.flush()
            os.fsync(destination.fileno())
        if size != expected_size or digest.hexdigest() != expected_hash:
            raise ValueError("Model checksum mismatch")
        check()
        os.replace(temporary, path)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            502, "Das Sprachmodell konnte nicht sicher installiert werden. Bitte erneut versuchen."
        ) from None
    finally:
        Path(temporary).unlink(missing_ok=True)


def admin_user_check(user):
    with connection() as db:
        if not db.execute("SELECT 1 FROM users WHERE id=%s AND active AND admin", (user["id"],)).fetchone():
            raise HTTPException(403, "Diese Administration ist nicht mehr freigegeben.")


def recording(identity, user, workspace):
    row = file_record(identity, user)
    if (
        row["workspace_id"] != workspace
        or row["mime"] not in ("audio/wav", "audio/x-wav", "audio/wave")
        or row["size"] > 32 * 1024**2
    ):
        raise HTTPException(400, "Bitte eine WAV-Aufnahme mit höchstens 32 MB aus diesem Arbeitsraum wählen.")
    return row


def transcribe(task, check, progress):
    user = {"id": task["actor_id"]}
    identity = task["media_file"]

    def authorized():
        check()
        recording(identity, user, task["workspace_id"])

    authorized()
    with recognition_slot():
        root = model_path().parent.parent / "speech-jobs"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=str(task["id"]) + "-", dir=root) as directory:
            directory = Path(directory)
            with open_content(identity) as source, (directory / "audio.wav").open("xb") as output:
                shutil.copyfileobj(source, output, 1024 * 1024)
            return (
                recognize(directory, task["speech_language"], authorized, progress)
                or "Keine Sprache erkannt."
            )


@contextmanager
def recognition_slot():
    with connection() as limit:
        # one CPU recognition per server; add dedicated workers when demand warrants it.
        if not limit.execute("SELECT pg_try_advisory_xact_lock(86249004) ok").fetchone()["ok"]:
            raise HTTPException(409, "Eine Spracherkennung läuft bereits. Bitte danach erneut starten.")
        yield


def recognize(directory, language, check, progress, *, timestamps=True, max_seconds=900, timeout=900):
    if not ready():
        raise RuntimeError("Die lokale Spracherkennung ist noch nicht eingerichtet.")
    model = model_path()
    if hashlib.sha256(model.read_bytes()).hexdigest() != MODEL_HASH:
        raise RuntimeError("Das Sprachmodell ist beschädigt. Bitte erneut einrichten.")
    audio = directory / "audio.wav"
    with wave.open(str(audio), "rb") as stream:
        if (
            stream.getcomptype() != "NONE"
            or stream.getnchannels() != 1
            or stream.getsampwidth() != 2
            or stream.getframerate() != 16000
            or not 0 < stream.getnframes() <= 16000 * max_seconds
        ):
            raise RuntimeError("Spracherkennung benötigt Mono-WAV, 16 kHz, 16 Bit und höchstens 15 Minuten.")
        frames = stream.getnframes()
        if len(stream.readframes(frames)) != frames * 2:
            raise RuntimeError("Die Audioaufnahme ist unvollständig.")
    check()
    progress("Sprache wird auf deinem Server erkannt …")
    environment = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(directory)}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "server.speech_exec",
            str(directory),
            binary(),
            str(model),
            language,
            str(os.getpid()),
        ],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    started = time.monotonic()
    try:
        while process.poll() is None:
            check()
            if time.monotonic() - started > timeout:
                raise RuntimeError("Die Spracherkennung hat das Zeitlimit erreicht.")
            time.sleep(0.5)
        if process.returncode:
            raise RuntimeError(
                "Die lokale Spracherkennung ist fehlgeschlagen. Prüfe Aufnahme und Serverspeicher."
            )
        output = directory / "transcript.json"
        if not output.is_file() or output.stat().st_size > 4 * 1024**2:
            raise RuntimeError("Kein gültiges Transkript erzeugt.")
        data = json.loads(output.read_text())
        segments = data.get("transcription", [])
        if not isinstance(segments, list) or len(segments) > 10000:
            raise ValueError("Invalid segments")
        lines = []
        previous = 0
        for segment in segments:
            start = segment["offsets"]["from"]
            end = segment["offsets"]["to"]
            text = segment["text"]
            if (
                type(start) is not int
                or type(end) is not int
                or not previous <= start <= end <= max_seconds * 1000
                or not isinstance(text, str)
            ):
                raise ValueError("Invalid transcript")
            lines.append(
                (f"[{start // 60000:02}:{start // 1000 % 60:02}] " if timestamps else "") + text.strip()
            )
            previous = end
        result = "\n\n".join(lines)
        if len(result) > 200000:
            raise RuntimeError("Das Transkript ist zu lang.")
        check()
        return result
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def cleanup(identity):
    root = model_path().parent.parent / "speech-jobs"
    for directory in root.glob(str(identity) + "-*"):
        if directory.is_dir() and not directory.is_symlink():
            try:
                shutil.rmtree(directory)
            except OSError:
                logging.getLogger("lumen.worker").warning("speech.cleanup_failed task=%s", identity)


@router.post("/dictate")
async def dictate(request: Request, workspace: UUID, user=Depends(current_user)):
    """Short-lived audio on the API tmpfs, never a workspace file or model prompt."""
    from .content import access
    from starlette.concurrency import run_in_threadpool

    def authorized():
        if cancelled.is_set():
            raise RuntimeError("Diktat abgebrochen.")
        current_user(request)  # Session expiry/logout and account revocation also stop inference.
        access(user, workspace, True)

    cancelled = threading.Event()
    authorized()
    if not ready():
        raise HTTPException(503, "Die lokale Spracherkennung ist noch nicht eingerichtet.")
    if request.headers.get("content-type", "").split(";")[0] != "audio/wav":
        raise HTTPException(415, "Bitte eine WAV-Aufnahme senden.")
    with recognition_slot(), tempfile.TemporaryDirectory(prefix="lumen-dictation-") as temporary:
        directory = Path(temporary)
        size = 0
        try:
            async with asyncio.timeout(30):
                with (directory / "audio.wav").open("xb") as target:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > 16000 * 2 * 90 + 4096:
                            raise HTTPException(413, "Ein Diktat darf höchstens 90 Sekunden dauern.")
                        target.write(chunk)
            running = asyncio.create_task(
                run_in_threadpool(
                    recognize,
                    directory,
                    "auto",
                    authorized,
                    lambda message: None,
                    timestamps=False,
                    max_seconds=90,
                    timeout=120,
                )
            )
            try:
                while not running.done():
                    if await request.is_disconnected():
                        cancelled.set()
                    await asyncio.sleep(0.2)
                result = await running
                authorized()
                return {"text": result}
            finally:
                cancelled.set()
                # Keep the private directory alive until the recognizer has terminated.
                if not running.done():
                    try:
                        await asyncio.shield(running)
                    except (Exception, asyncio.CancelledError):
                        pass
        except HTTPException:
            raise
        except TimeoutError:
            raise HTTPException(408, "Die Aufnahme wurde nicht rechtzeitig übertragen.") from None
        except Exception:
            raise HTTPException(
                422, "Das Diktat konnte nicht erkannt werden. Bitte erneut versuchen."
            ) from None
