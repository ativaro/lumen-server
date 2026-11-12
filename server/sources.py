"""Read-only server/NAS mounts, explicitly attached by an administrator to the administrator account."""

import json
import os
import stat
from fastapi import HTTPException
from .db import connection


def roots():
    # Admin deployment configuration, never a browser-supplied filesystem path.
    return json.loads(os.getenv("LUMEN_SOURCE_ROOTS") or "{}")


def open_source(identity, path, user, directory=False):
    with connection(user["id"]) as db:
        source = db.execute("SELECT * FROM sources WHERE id=%s", (identity,)).fetchone()
    if not source:
        raise HTTPException(404, "Quelle nicht gefunden.")
    raw = path.split("/") if path else []
    if any(part in ("", "..", ".") or "\x00" in part for part in raw) or path.startswith("/"):
        raise HTTPException(400, "Ungültiger relativer Pfad.")
    configured = roots().get(source["root_key"])
    if not configured:
        raise HTTPException(503, "Die Quelle ist momentan nicht verbunden.")
    fd = None
    try:
        fd = os.open(configured["path"], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for index, part in enumerate(raw):
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            if directory or index < len(raw) - 1:
                flags |= os.O_DIRECTORY
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
            raise OSError("Unsupported file")
        result = fd
        fd = None
        return result, source, info
    except OSError:
        raise HTTPException(
            503, "Die Quelle oder Datei ist nicht erreichbar. Symlinks werden nicht geöffnet."
        ) from None
    finally:
        if fd is not None:
            os.close(fd)
