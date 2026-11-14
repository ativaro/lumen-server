"""Optional local speech model and bounded cancellable WAV transcription."""

import os
from pathlib import Path
from fastapi import HTTPException
from .files import file_record
from .speech_model import MODEL_SIZE, MODEL_FILENAME, VERSION


def model_path():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "speech-models" / MODEL_FILENAME


def binary():
    return os.getenv("LUMEN_WHISPER_BIN", "/usr/local/bin/whisper-cli")


def ready():
    model = model_path()
    return model.is_file() and model.stat().st_size == MODEL_SIZE and Path(binary()).is_file()


def status():
    """Setup reply; GET /api/speech/status is served natively (R21)."""
    return {
        "ready": ready(),
        "engine": "whisper.cpp " + VERSION,
        "model": "small-q5_1",
        "download_bytes": MODEL_SIZE,
        "local": True,
    }


def recording(identity, user, owner):
    row = file_record(identity, user)
    if (
        row["data_owner"] != owner
        or row["mime"] not in ("audio/wav", "audio/x-wav", "audio/wave")
        or row["size"] > 32 * 1024**2
    ):
        raise HTTPException(400, "Bitte eine WAV-Aufnahme mit höchstens 32 MB wählen.")
    return row


