"""Reconnect checks for pairing; disconnect and backup disposition are native (devices stream)."""

from fastapi import HTTPException


def owned(db, identity, user_id, *, lock=False):
    row = db.execute(
        "SELECT * FROM devices WHERE id=%s AND user_id=%s" + (" FOR UPDATE" if lock else ""),
        (identity, user_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Gerät nicht gefunden.")
    return row


def reconnect_target(db, identity, user_id, kind, revision=None):
    db.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (user_id,))
    row = owned(db, identity, user_id, lock=True)
    if row['removed']:
        raise HTTPException(404, 'Gerät nicht gefunden.')
    if row['kind'] != kind:
        raise HTTPException(409, 'Bitte die passende Geräteart zum Wiederverbinden wählen.')
    if revision is not None and row['permissions_revision'] != revision:
        raise HTTPException(409, 'Die Verbindung wurde inzwischen geändert. Bitte erneut starten.')
    if kind == 'desktop' and row['backup_disposition'] == 'delete':
        raise HTTPException(409, 'Für diese Gerätekennung ist eine Sicherungslöschung beauftragt. Bitte als neues Gerät verbinden.')
    return row
