"""Calendar consent reuses Inbox PKCE/identity/session checks, never its mail tokens."""

import time
from uuid import UUID, uuid4
from fastapi import HTTPException
from psycopg.errors import UniqueViolation

from .content import personal_owner
from .db import connection
from .inbox import task_lock
from .calendar import owned, public
from . import inbox_oauth as oauth


def connect(db, flow, user, body, cfg):
    identity = UUID(cfg["calendar_id"]) if cfg.get("calendar_id") else uuid4()
    if flow["state"] == "complete":
        return public(owned(db, identity, user))
    if flow["state"] != "ready":
        raise HTTPException(409, "Anmeldung zuerst abschließen.")
    if cfg["client_id"] != oauth.registration(flow["provider"])[0]:
        raise HTTPException(409, "Anbieterregistrierung geändert. Kalender erneut verbinden.")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("calendar:" + str(user["id"]),))
    db.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("calendar-account-edit:" + str(identity),)
    )
    old = owned(db, identity, user) if cfg.get("calendar_id") else None
    if old and (
        old["revision"] != cfg["calendar_revision"]
        or old["provider"] != flow["provider"]
        or old["oauth_subject"] != cfg["subject"]
        or old["address"].lower() != cfg["address"].lower()
    ):
        raise HTTPException(409, "Konto oder Anbieteridentität geändert. Erneut verbinden.")
    if (
        not old
        and db.execute("SELECT count(*) n FROM calendar_accounts WHERE NOT revoked").fetchone()["n"] >= 10
    ):
        raise HTTPException(409, "Maximal zehn Kalenderkonten.")
    duplicate = db.execute(
        "SELECT id FROM calendar_accounts WHERE provider=%s AND oauth_subject=%s AND NOT revoked AND id<>%s",
        (flow["provider"], cfg["subject"], identity),
    ).fetchone()
    if duplicate:
        raise HTTPException(409, "Dieses Kalenderkonto ist bereits verbunden. Dort Wiederverbinden wählen.")
    owner = personal_owner(user)
    config = dict(
        id=str(identity),
        user_id=str(user["id"]),
        data_owner=str(owner),
        target_id=None,
        path="",
        provider=flow["provider"],
        subject=cfg["subject"],
    )
    if old:
        row = db.execute(
            "UPDATE calendar_accounts SET title=%s,config_cipher=%s,revision=revision+1,checked_at=NULL,connection_error='' WHERE id=%s RETURNING *",
            (body.title.strip(), oauth.encrypt(config), identity),
        ).fetchone()
        db.execute(
            "UPDATE calendar_proposals SET state='declined',detail='Kalenderzugang erneuert. Termin erneut prüfen.' WHERE account_id=%s AND state='pending'",
            (identity,),
        )
    else:
        try:
            row = db.execute(
                "INSERT INTO calendar_accounts(id,user_id,data_owner,title,target_id,path,config_cipher,provider,oauth_subject,address) VALUES(%s,%s,%s,%s,NULL,%s,%s,%s,%s,%s) RETURNING *",
                (
                    identity,
                    user["id"],
                    owner,
                    body.title.strip(),
                    "",
                    oauth.encrypt(config),
                    flow["provider"],
                    cfg["subject"],
                    cfg["address"],
                ),
            ).fetchone()
        except UniqueViolation:
            raise HTTPException(409, "Kalenderkonto ist bereits verbunden.") from None
    tokens = {
        **cfg,
        "id": str(identity),
        "user_id": str(user["id"]),
        "provider": flow["provider"],
        "revision": row["revision"],
    }
    db.execute(
        "INSERT INTO calendar_oauth_tokens(account_id,user_id,config_cipher) VALUES(%s,%s,%s) ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher",
        (identity, user["id"], oauth.encrypt(tokens)),
    )
    db.execute(
        "UPDATE inbox_oauth_flows SET state='complete',config_cipher=%s WHERE id=%s",
        (oauth.encrypt(dict(purpose="calendar", calendar_id=str(identity))), flow["id"]),
    )
    return public(row)


def access_token(account, user):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = owned(db, account["id"], user)
        record = db.execute(
            "SELECT * FROM calendar_oauth_tokens WHERE account_id=%s FOR UPDATE", (row["id"],)
        ).fetchone()
        if not record or row["revision"] != account["revision"]:
            raise HTTPException(409, "Kalenderzugang geändert. Erneut laden.")
        cfg = oauth.decrypt(record["config_cipher"])
        if (
            any(
                str(cfg.get(key)) != str(value)
                for key, value in dict(
                    id=row["id"],
                    user_id=user["id"],
                    provider=row["provider"],
                    subject=row["oauth_subject"],
                    revision=row["revision"],
                ).items()
            )
            or cfg.get("purpose") != "calendar"
            or cfg.get("client_id") != oauth.registration(row["provider"])[0]
        ):
            raise HTTPException(409, "Kalenderzugang neu verbinden.")
        if cfg["expires_at"] <= time.time() + 60:
            try:
                value = oauth.token_request(
                    row["provider"],
                    dict(
                        grant_type="refresh_token",
                        refresh_token=cfg["refresh_token"],
                        scope=oauth.requested_scope(row["provider"], "calendar"),
                    ),
                    purpose="calendar",
                )
                cfg.update(oauth.token_values(value, cfg))
            except (ValueError, KeyError):
                raise HTTPException(409, "Kalenderzugang beim Anbieter erneuern.") from None
            db.execute(
                "UPDATE calendar_oauth_tokens SET config_cipher=%s WHERE account_id=%s",
                (oauth.encrypt(cfg), row["id"]),
            )
        return cfg["access_token"]
