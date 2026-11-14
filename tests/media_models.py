"""Pinned speech and voice models as the backend reads them from server/media_models.json."""
import json
import os
from pathlib import Path

_MODELS = json.loads((Path(__file__).resolve().parents[1] / "server/media_models.json").read_text())
SPEECH, VOICE = _MODELS["speech"], _MODELS["voice"]
MODEL_SIZE, MODEL_FILENAME = SPEECH["model_size"], SPEECH["filename"]
MODELS = tuple(tuple(model) for model in VOICE["models"])
LANGUAGES = tuple(VOICE["languages"])


def model_path():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "speech-models" / MODEL_FILENAME


def root():
    return Path(os.getenv("LUMEN_DATA", ".runtime/data")).resolve() / "voice-models"

# The shared skills the native engine host publishes (server/native_skills.json "normal").
NATIVE_SKILLS = tuple(json.loads((Path(__file__).resolve().parents[1] / "server/native_skills.json").read_text())["normal"])
