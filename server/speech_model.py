"""Same pinned CPU recognition engine/model as Lumen Desktop; no user configuration."""

import json
from pathlib import Path

_MODEL = json.loads(Path(__file__).with_name("media_models.json").read_text())["speech"]

VERSION = _MODEL["version"]
SOURCE_URL = _MODEL["source_url"]
SOURCE_HASH = _MODEL["source_hash"]
MODEL_URL = _MODEL["model_url"]
MODEL_HASH = _MODEL["model_hash"]
MODEL_SIZE = _MODEL["model_size"]
MODEL_FILENAME = _MODEL["filename"]
