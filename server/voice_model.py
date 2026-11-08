"""Pinned native CPU synthesis; public Apache-2.0 Qwen weights, no voice cloning."""

import json
from pathlib import Path

_MODEL = json.loads(Path(__file__).with_name("media_models.json").read_text())["voice"]

VERSION = _MODEL["version"]
SOURCE_URL = _MODEL["source_url"]
SOURCE_HASH = _MODEL["source_hash"]
REVISION = _MODEL["revision"]
BASE_URL = _MODEL["base_url"]
MODELS = tuple(tuple(model) for model in _MODEL["models"])
LANGUAGES = tuple(_MODEL["languages"])
