"""Disconnect preserves account data; only an owner may dispose of device backups."""

from typing import Literal
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from .db import connection


class BackupDisposition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["retain", "delete"]
    confirm_name: str = Field(default="", max_length=90)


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


def overview(identity, user_id):
    with connection() as db:
        row = owned(db, identity, user_id)
        kind = db.execute("SELECT kind FROM storage_targets WHERE id=%s", (row["backup_target"],)).fetchone()[
            "kind"
        ]
        prefix = f"backups/{user_id}/{identity}/%"
        stored = db.execute(
            "SELECT count(*) objects,coalesce(sum(size),0) bytes FROM storage_objects WHERE target_id=%s AND key LIKE %s",
            (row["backup_target"], prefix),
        ).fetchone()
        pending = db.execute(
            "SELECT count(*) n FROM storage_gc WHERE target_id=%s AND key LIKE %s",
            (row["backup_target"], prefix),
        ).fetchone()["n"]
        recoveries = db.execute(
            "SELECT count(*) n FROM backup_recovery WHERE source_device=%s AND NOT revoked AND expires>now()",
            (identity,),
        ).fetchone()["n"]
    state = row["backup_disposition"]
    if state == "delete":
        state = (
            "operator_required"
            if kind == "rest"
            else "deleting"
            if pending or stored["objects"]
            else "deleted"
        )
    return dict(
        id=row["id"],
        name=row["name"],
        revoked=row["revoked"],
        disconnected_at=row["disconnected_at"],
        capabilities=row["capabilities"],
        backup=dict(
            state=state,
            kind=kind,
            objects=None if kind == "rest" else stored["objects"],
            bytes=None if kind == "rest" else stored["bytes"],
            pending=pending,
            active_recoveries=recoveries,
        ),
    )


def disconnect(identity, user_id, remove=False):
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("backup:" + str(identity),))
        owned(db, identity, user_id, lock=True)
        db.execute(
            """UPDATE devices SET revoked=true,removed=removed OR %s,
            permissions_revision=permissions_revision+CASE WHEN NOT revoked OR (%s AND NOT removed) THEN 1 ELSE 0 END,
            disconnected_at=coalesce(disconnected_at,now()) WHERE id=%s""",
            (remove, remove, identity),
        )
        db.execute('DELETE FROM sessions WHERE device_id=%s', (identity,))
        db.execute('DELETE FROM mobile_push_tokens WHERE device_id=%s', (identity,))
    return {"ok": True, "device_id": str(identity)}


def decide(identity, user_id, body):
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("backup:" + str(identity),))
        row = owned(db, identity, user_id, lock=True)
        if not row["revoked"]:
            raise HTTPException(409, "Zuerst die Geräteverbindung trennen.")
        if row["backup_disposition"] == "delete":
            if body.decision != "delete":
                raise HTTPException(409, "Die angeforderte Löschung kann nicht zurückgenommen werden.")
            return {"ok": True}
        if body.decision == "delete":
            if body.confirm_name != row["name"]:
                raise HTTPException(422, "Zum Löschen den Gerätenamen exakt eingeben.")
            if db.execute(
                "SELECT 1 FROM backup_recovery WHERE source_device=%s AND NOT revoked AND expires>now()",
                (identity,),
            ).fetchone():
                raise HTTPException(409, "Zuerst aktive Wiederherstellungsfreigaben beenden.")
            kind = db.execute(
                "SELECT kind FROM storage_targets WHERE id=%s", (row["backup_target"],)
            ).fetchone()["kind"]
            if kind != "rest":
                if db.execute(
                    "SELECT 1 FROM storage_backup_objects b WHERE b.device_id=%s AND NOT EXISTS(SELECT 1 FROM storage_objects o WHERE o.target_id=%s AND o.key=%s||b.path)",
                    (identity, row["backup_target"], f"backups/{user_id}/{identity}/"),
                ).fetchone():
                    raise HTTPException(
                        409, "Sicherungsbestand unvollständig erfasst. Betreiberprüfung erforderlich."
                    )
                # The existing collector retries unavailable storage without claiming deletion succeeded.
                db.execute(
                    "INSERT INTO storage_gc(target_id,key) SELECT target_id,key FROM storage_objects WHERE target_id=%s AND key LIKE %s ON CONFLICT DO NOTHING",
                    (row["backup_target"], f"backups/{user_id}/{identity}/%"),
                )
                db.execute("DELETE FROM storage_backup_objects WHERE device_id=%s", (identity,))
        db.execute("UPDATE devices SET backup_disposition=%s WHERE id=%s", (body.decision, identity))
    return {"ok": True}
