"""Stored calendar provider tokens for the Python calendar reader; never the Inbox mail tokens."""

import time
from fastapi import HTTPException

from .db import connection
from .inbox import task_lock
from .calendar import owned
from . import inbox_oauth as oauth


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
