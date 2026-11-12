"""Explicit Photos library rooted in an existing Drive folder."""
from fastapi import HTTPException


def lock(db, owner):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(owner),))


def destination(db, owner, folder=None):
    lock(db, owner)
    row = db.execute("SELECT * FROM photo_libraries WHERE data_owner=%s AND enabled", (owner,)).fetchone()
    if not row:
        raise HTTPException(409, "Photos zuerst in den Einstellungen aktivieren und ein Verzeichnis auswählen.")
    folder = folder or row["folder_id"]
    if not db.execute("SELECT lumen_photo_contains(%s,%s) AS allowed", (owner, folder)).fetchone()["allowed"]:
        raise HTTPException(409, "Dieser Ordner gehört nicht mehr zur Fotobibliothek. Bitte Ziel neu auswählen.")
    return folder
