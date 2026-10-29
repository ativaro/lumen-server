"""Optional read-only Google contacts. Provider snapshots never replace personal contacts."""

import time
from uuid import UUID, uuid4, uuid5
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .inbox import owned, task_lock, email_address
from . import inbox_oauth as oauth

router = APIRouter(prefix="/api/inbox")


def connect(db, account, user, cfg):
    if not account or account["auth_provider"] != "google" or cfg.get("purpose") != "contacts":
        raise HTTPException(409, "Ungültige Kontaktfreigabe.")
    bound = {**cfg, "account_id": str(account["id"]), "user_id": str(user["id"])}
    db.execute(
        """INSERT INTO inbox_contact_sources(account_id,user_id,config_cipher) VALUES(%s,%s,%s)
      ON CONFLICT(account_id) DO UPDATE SET config_cipher=excluded.config_cipher,
      revision=inbox_contact_sources.revision+1,scan_id=NULL,page_token=NULL,pages=0,scanned=0""",
        (account["id"], user["id"], oauth.encrypt(bound)),
    )

    db.execute(
        "DELETE FROM inbox_provider_contacts WHERE account_id=%s AND scan_id IS DISTINCT FROM (SELECT complete_id FROM inbox_contact_sources WHERE account_id=%s)",
        (account["id"], account["id"]),
    )


def public(row):
    return dict(
        connected=bool(row),
        revision=row["revision"] if row else 0,
        pending=bool(row and row["page_token"]),
        scanned=row["scanned"] if row else 0,
        synced=row["synced"] if row else None,
    )


@router.get("/accounts/{identity}/contacts")
def status(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        owned(db, identity, user)
        return public(
            db.execute("SELECT * FROM inbox_contact_sources WHERE account_id=%s", (identity,)).fetchone()
        )


def token(db, source, account, user):
    cfg = oauth.decrypt(source["config_cipher"])
    if (cfg.get("account_id"), cfg.get("user_id"), cfg.get("purpose"), cfg.get("subject")) != (
        str(account["id"]),
        str(user["id"]),
        "contacts",
        account["oauth_subject"],
    ):
        raise HTTPException(409, "Ungültige Zuordnung des Kontaktzugangs.")
    if cfg["client_id"] != oauth.registration("google")[0]:
        raise HTTPException(409, "Anbieter-Registrierung geändert. Kontakte erneut verbinden.")
    if cfg["expires_at"] < time.time() + 90:
        value = oauth.token_request(
            "google",
            dict(grant_type="refresh_token", refresh_token=cfg["refresh_token"], scope=oauth.CONTACT_SCOPE),
            contacts=True,
        )
        cfg.update(oauth.token_values(value, cfg))
        db.execute(
            "UPDATE inbox_contact_sources SET config_cipher=%s WHERE account_id=%s",
            (oauth.encrypt(cfg), account["id"]),
        )
    return cfg["access_token"]


def page(access, cursor):
    params = dict(personFields="names,emailAddresses,phoneNumbers,organizations", pageSize="100")
    if cursor:
        params["pageToken"] = cursor
    # Fixed provider destination, no redirects, ambient proxy, URL tokens or provider error bodies.
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        with client.stream(
            "GET",
            "https://people.googleapis.com/v1/people/me/connections",
            params=params,
            headers={"Authorization": "Bearer " + access},
        ) as response:
            if response.status_code != 200:
                raise ValueError("Contacts provider rejected request")
            data = bytearray()
            for part in response.iter_bytes():
                data.extend(part)
                if len(data) > 2 * 1024**2:
                    raise ValueError("Contacts page exceeds budget")
    import json

    result = json.loads(data)
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("connections", []), list)
        or len(result.get("connections", [])) > 100
    ):
        raise ValueError("Invalid contacts response")
    cursor_next = result.get("nextPageToken")
    if cursor_next is not None and (
        not isinstance(cursor_next, str) or not 1 <= len(cursor_next) <= 4000 or cursor_next == cursor
    ):
        raise ValueError("Invalid contacts cursor")
    return result.get("connections", []), cursor_next


def people(account, values):
    import re

    result = {}
    for person in values:
        if not isinstance(person, dict) or not re.fullmatch(
            r"people/[A-Za-z0-9_-]{1,480}", str(person.get("resourceName", ""))
        ):
            continue

        def first(key, field):
            items = person.get(key, [])
            value = (
                items[0].get(field, "")
                if isinstance(items, list) and items and isinstance(items[0], dict)
                else ""
            )
            return (
                " ".join(value.split())
                if isinstance(value, str) and not any(ord(c) < 32 and not c.isspace() for c in value)
                else ""
            )

        emails = person.get("emailAddresses", [])
        if not isinstance(emails, list):
            continue
        for item in emails[:10]:
            address = item.get("value", "") if isinstance(item, dict) else ""
            try:
                email_address(address)
            except (ValueError, TypeError):
                continue
            identity = uuid5(account, person["resourceName"] + ":" + address.casefold())
            result[identity] = dict(
                name=(first("names", "displayName") or address)[:200],
                email=address,
                organization=first("organizations", "name")[:300],
                phone=first("phoneNumbers", "value")[:100],
                note="",
                favorite=False,
            )
    return result


class Scan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)


@router.post("/accounts/{identity}/contacts/sync")
def sync(identity: UUID, body: Scan, user=Depends(current_user)):
    try:
        with connection(user["id"]) as db:
            task_lock(db, user)
            account = owned(db, identity, user)
            source = db.execute(
                "SELECT * FROM inbox_contact_sources WHERE account_id=%s FOR UPDATE", (identity,)
            ).fetchone()
            if not source:
                raise HTTPException(409, "Google-Kontakte zuerst ausdrücklich verbinden.")
            if source["revision"] != body.revision:
                raise HTTPException(409, "Kontaktabgleich inzwischen geändert. Bitte neu laden.")
            access = token(db, source, account, user)
        values, next_page = page(access, source["page_token"])
        snapshot = source["scan_id"] if source["page_token"] else uuid4()
        pages = source["pages"] + 1 if source["page_token"] else 1
        scanned = (source["scanned"] if source["page_token"] else 0) + len(values)
        # shortcut: at most 10000 provider people per snapshot; raise only with a paged-directory use case.
        if next_page and (pages >= 100 or scanned >= 10000):
            raise HTTPException(
                413,
                "Kontaktabgleich auf 10000 Kontakte begrenzt; bisheriger vollständiger Stand bleibt erhalten.",
            )
        entries = people(identity, values)
        with connection(user["id"]) as db:
            task_lock(db, user)
            current = owned(db, identity, user)
            row = db.execute(
                "SELECT * FROM inbox_contact_sources WHERE account_id=%s FOR UPDATE", (identity,)
            ).fetchone()
            if not row or row["revision"] != source["revision"] or current["revision"] != account["revision"]:
                raise HTTPException(409, "Verbindung während des Kontaktabgleichs geändert. Erneut prüfen.")
            for entry, payload in entries.items():
                db.execute(
                    "INSERT INTO inbox_provider_contacts(id,account_id,user_id,scan_id,payload) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(id,scan_id) DO UPDATE SET payload=excluded.payload",
                    (entry, identity, user["id"], snapshot, Jsonb(payload)),
                )
            row = db.execute(
                """UPDATE inbox_contact_sources SET scan_id=%s,page_token=%s,pages=%s,scanned=%s,
               complete_id=CASE WHEN %s THEN complete_id ELSE %s END,synced=CASE WHEN %s THEN synced ELSE now() END,
               revision=revision+1 WHERE account_id=%s RETURNING *""",
                (snapshot, next_page, pages, scanned, bool(next_page), snapshot, bool(next_page), identity),
            ).fetchone()
            if not next_page:
                db.execute(
                    "DELETE FROM inbox_provider_contacts WHERE account_id=%s AND scan_id<>%s",
                    (identity, snapshot),
                )
            return public(row)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            502,
            "Google-Kontakte konnten nicht gelesen werden. Lesefreigabe und aktivierte People API prüfen; keine eigenen Kontakte wurden geändert.",
        ) from None


@router.delete("/accounts/{identity}/contacts")
def disconnect(identity: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        owned(db, identity, user)
        row = db.execute(
            "SELECT revision FROM inbox_contact_sources WHERE account_id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not row or row["revision"] != revision:
            raise HTTPException(409, "Kontaktverbindung inzwischen geändert. Bitte neu laden.")
        db.execute("DELETE FROM inbox_provider_contacts WHERE account_id=%s", (identity,))
        db.execute("DELETE FROM inbox_contact_sources WHERE account_id=%s", (identity,))
    return dict(ok=True)


@router.get("/contacts/discovered")
def discovered(query: str = Query(default="", max_length=200), user=Depends(current_user)):
    from email.utils import getaddresses

    needle = query.strip().casefold()
    pattern = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    with connection(user["id"]) as db:
        task_lock(db, user)
        own = {
            row["address"].casefold()
            for row in db.execute("SELECT address FROM mail_accounts WHERE NOT revoked").fetchall()
        }
        own.update(
            row["email"].casefold()
            for row in db.execute("SELECT payload->>'email' email FROM inbox_contacts").fetchall()
        )
        cached = db.execute(
            """SELECT c.id,c.payload,a.title FROM inbox_provider_contacts c
           JOIN inbox_contact_sources s ON s.account_id=c.account_id AND s.complete_id=c.scan_id
           JOIN mail_accounts a ON a.id=c.account_id AND NOT a.revoked
           WHERE concat_ws(' ',c.payload->>'name',c.payload->>'email',c.payload->>'organization') ILIKE %s
           ORDER BY c.payload->>'name',c.id LIMIT 201""",
            (pattern,),
        ).fetchall()
        recent = db.execute(
            """SELECT m.id,m.metadata->>'sender' sender FROM inbox_message_states m
           JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked
           WHERE m.metadata->>'sender' ILIKE %s ORDER BY m.updated DESC,m.id LIMIT 600""",
            (pattern,),
        ).fetchall()
    found = {}
    for row in cached:
        email = row["payload"]["email"]
        if email.casefold() not in own:
            found[email.casefold()] = dict(
                row["payload"], id=row["id"], source="google", source_title=row["title"]
            )
    for row in recent:
        for name, email in getaddresses([row["sender"] or ""]):
            try:
                email_address(email)
            except ValueError:
                continue
            if (
                email.casefold() in own
                or email.casefold() in found
                or needle not in (name + " " + email).casefold()
            ):
                continue
            found[email.casefold()] = dict(
                id=uuid5(user["id"], "correspondent:" + email.casefold()),
                name=" ".join(name.split())[:200] or email,
                email=email,
                source="mail",
                reference_id=row["id"],
            )
    return dict(
        items=list(found.values())[:200], limited=len(cached) > 200 or len(recent) == 600 or len(found) > 200
    )
