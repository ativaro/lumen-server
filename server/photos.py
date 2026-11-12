"""An authorized photo view of existing immutable Drive originals."""

import os
from pathlib import Path
from fastapi import HTTPException
from .db import connection
from .files import _read_file
from .photo_formats import MIMES, SQL_MIMES

CATALOG = f"f.purpose='user' AND f.current AND f.mime IN ({SQL_MIMES}) AND lumen_photo_contains(f.data_owner,f.folder_id)"
ELIGIBLE = CATALOG + " AND NOT f.trashed"


def binary():
    return os.getenv("LUMEN_PHOTO_BIN", "/usr/local/bin/lumen-media")


def ready():
    return Path(binary()).is_file() and os.access(binary(), os.X_OK)


def original(identity, user, owner=None):
    with connection(user["id"]) as db:
        return _original(db, identity, user, owner)


def _original(db, identity, user, owner=None):
    row = _read_file(db, identity, user)[0]
    if (
        row["purpose"] != "user"
        or not row["current"]
        or row["trashed"]
        or row["mime"] not in MIMES
        or (owner is not None and row["data_owner"] != owner)
    ):
        raise HTTPException(404, "Dieses Foto ist nicht mehr in Lumen Drive verfügbar.")
    if not db.execute("SELECT lumen_photo_contains(%s,%s) AS allowed", (row["data_owner"], row["folder_id"])).fetchone()["allowed"]:
        raise HTTPException(404, "Dieses Bild liegt außerhalb der Fotobibliothek. Bitte in Lumen Reader öffnen.")
    return row


def get_album(db, identity, owner=None, write=False):
    row = db.execute("SELECT * FROM photo_albums WHERE id=%s", (identity,)).fetchone()
    if not row or (owner is not None and row["data_owner"] != owner):
        raise HTTPException(404, "Album nicht gefunden.")
    if write and db.execute("SELECT lumen_data_role(%s) AS role", (row["data_owner"],)).fetchone()["role"] not in ("manager", "editor"):
        raise HTTPException(403, "Dieser Bereich ist nicht freigegeben.")
    if write:
        row = db.execute("SELECT * FROM photo_albums WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Album nicht gefunden.")
    return row
