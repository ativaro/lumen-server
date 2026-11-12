"""Private CalDAV accounts; immutable proposals require browser confirmation."""

import json
from datetime import date
from uuid import UUID
from cryptography.fernet import InvalidToken
from fastapi import Depends, HTTPException, Query
from .auth import current_user
from .db import connection
from .inbox import scoped, target
from .service_access import service_cipher
from . import calendar_dav as dav





def owned(db, identity, user):
    scoped(user, db)
    row = db.execute(
        "SELECT * FROM calendar_accounts WHERE id=%s AND user_id=%s AND NOT revoked FOR SHARE",
        (identity, user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Kalenderkonto nicht gefunden.")
    return row


def public(row):
    return {
        k: row[k] for k in ("id", "title", "target_id", "path", "revision", "checked_at", "connection_error")
    } | {'provider':row.get('provider',''),'address':row.get('address','')}


def credentials(row):
    try:
        cfg = json.loads(service_cipher().decrypt(row["config_cipher"].encode()))
    except InvalidToken:
        raise HTTPException(
            423, "Der Dienstschlüssel fehlt. Bitte die vollständige Serversicherung wiederherstellen."
        ) from None
    if any(str(cfg[k]) != str(row[k]) for k in ("id", "user_id", "data_owner", "target_id", "path")):
        raise HTTPException(409, "Die Zuordnung dieses Kalenderkontos ist ungültig.")
    if row.get('provider') and (cfg.get('provider')!=row['provider'] or cfg.get('subject')!=row['oauth_subject']):
        raise HTTPException(409,'Die Kalender-Anbieteridentität stimmt nicht überein.')
    return cfg








def read(identity, user, operation, *args):
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
        cfg = credentials(row)
    try:
        with connection() as limit:
            if not limit.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok",
                ("calendar-read:" + str(user["id"]),),
            ).fetchone()["ok"]:
                raise HTTPException(429, "Eine Kalenderanfrage läuft bereits.")
            if row.get('provider'):
                from . import calendar_provider_api as adapter
                destination=row
            else:
                adapter=dav
                destination=target(row['target_id'],'caldav')
            if operation not in ('collections','events','prepare'):
                raise ValueError('Unknown calendar operation')
            value=getattr(adapter,operation)(destination,cfg,*args)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            502, "Der Kalender konnte nicht gelesen werden. Prüfe Anmeldedaten, TLS und Erreichbarkeit."
        ) from None
    with connection(user["id"]) as db:
        current=owned(db,identity,user)
        if current['revision']!=row['revision']:
            raise HTTPException(409,'Kalenderkonto inzwischen geändert. Erneut laden.')
        if not row.get('provider'):
            target(row['target_id'],'caldav')
    return value


def calendars(identity: UUID, user=Depends(current_user)):
    return read(identity,user,"collections")


def events(
    identity: UUID, start: date, end: date, calendar: str = Query(max_length=2000), user=Depends(current_user)
):
    if not 0 < (end - start).days <= 90:
        raise HTTPException(400, "Bitte einen Zeitraum von höchstens 90 Tagen wählen.")
    return read(identity,user,"events",calendar,start,end)
