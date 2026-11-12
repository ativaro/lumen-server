"""Bounded local Photos work for enabled libraries, independent of open clients."""
import os

from . import photos


def tick():
    if os.getenv("LUMEN_PHOTO_PREVIEWS", "true") != "true" or not photos.ready():
        return False
    import json
    from pathlib import Path
    import subprocess
    import tempfile
    from .desktop_app_session import origin
    from .photo_analysis import ready as analysis_ready

    binary = Path(os.environ.get("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not binary.is_absolute():
        raise RuntimeError("The native photo executable must be an absolute operator path")
    env = {key: os.environ[key] for key in ("LUMEN_DATABASE_URL", "LUMEN_PHOTO_BIN", "LUMEN_PHOTO_PREVIEWS") if key in os.environ}
    env["LUMEN_ORIGIN"] = origin()
    from .rust_tools import database_url
    env["LUMEN_DATABASE_URL"] = database_url(env["LUMEN_DATABASE_URL"])
    with tempfile.TemporaryFile() as output:
        subprocess.run([str(binary), "photo-produce"],
            input=json.dumps({"previews_ready": True, "analysis_ready": analysis_ready()}).encode(),
            stdout=output, stderr=subprocess.DEVNULL, env=env, check=True, timeout=20)
        output.seek(0)
        raw = output.read(257)
    if len(raw) > 256:
        raise RuntimeError("Native photo response exceeds its bound")
    reply = json.loads(raw)
    if set(reply) != {"created"} or not isinstance(reply["created"], bool):
        raise RuntimeError("Invalid native photo response")
    return reply["created"]
