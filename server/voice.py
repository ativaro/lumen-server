"""Explicit CPU TTS: pinned model, private chunks, cancellable durable audio artifact."""

import hashlib
import os
from pathlib import Path
from .voice_model import MODELS, LANGUAGES, VERSION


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


