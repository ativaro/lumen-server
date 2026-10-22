"""Published entry labels and one-use consent. No stored/decrypted Vault credentials."""

import base64
import http.client
import json
import re
from typing import Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from .mobile_devices import lock
from . import service_access, vault_http

router = APIRouter(prefix="/api/vault/assistant")
USE_CHANNEL = 'lumen_vault_use'


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9+/=_-]{16,64}$")
    title: str = Field(max_length=200)
    kind: Literal["login", "token", "note", "recovery", "other"]
    origin: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def service_origin(self):
        if self.origin:
            service_access.origin(self.origin, check=False, allow_http=True)
        return self


class Catalogue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str = Field(pattern=r"^(personal|shared/[0-9a-f-]{36})$")
    version_id: UUID
    entries: list[Entry] = Field(max_length=10000)


class Action(service_access.Operation):
    model_config = ConfigDict(extra="forbid")
    id: str = "vault"
    title: str = "Vault"
    body: dict | list | None = None

    @model_validator(mode="after")
    def bounded(self):
        if self.method in ("GET", "DELETE") and self.body is not None:
            raise ValueError("This method has no request body")
        if len(json.dumps(self.body, ensure_ascii=False).encode()) > 32768:
            raise ValueError("Request body too large")
        return self


def current_version(db, scope, lock=False):
    suffix = " FOR SHARE" if lock else ""
    if scope == "personal":
        row = db.execute("SELECT id FROM vault_versions WHERE current" + suffix).fetchone()
    elif re.fullmatch(r"shared/[0-9a-f-]{36}", scope):
        try:
            identity = UUID(scope[7:])
        except ValueError:
            raise HTTPException(404, "Tresor nicht gefunden.") from None
        row = db.execute(
            "SELECT id FROM shared_vault_versions WHERE vault_id=%s AND current" + suffix, (identity,)
        ).fetchone()
    else:
        row = None
    if not row:
        raise HTTPException(404, "Tresor nicht gefunden.")
    return row["id"]


@router.put("/catalogue")
def publish(body: Catalogue, user=Depends(current_user)):
    if len({e.id for e in body.entries}) != len(body.entries):
        raise HTTPException(422, "Doppelte Eintragsreferenz.")
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        if current_version(db, body.scope) != body.version_id:
            raise HTTPException(409, "Tresor inzwischen geändert. Erst abgleichen.")
        db.execute(
            "INSERT INTO vault_catalogues(user_id,scope,version_id,entries) VALUES(%s,%s,%s,%s) "
            "ON CONFLICT(user_id,scope) DO UPDATE SET version_id=excluded.version_id,entries=excluded.entries,updated=now()",
            (user["id"], body.scope, body.version_id, Jsonb([e.model_dump() for e in body.entries])),
        )
        lock(db, user, 'vault_sync')
    return {"ok": True}


@router.get("/catalogue")
def catalogues(user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        rows = db.execute(
            "SELECT scope,version_id,entries,updated FROM vault_catalogues ORDER BY scope"
        ).fetchall()
        result = []
        for row in rows:
            try:
                row["stale"] = current_version(db, row["scope"]) != row["version_id"]
                if row["stale"]:
                    row["entries"] = []  # An encrypted update may have hidden any of these entries.
            except HTTPException:
                continue  # Membership revoked: no labels or old results are exposed.
            result.append(row)
        return result


@router.delete("/catalogue")
def remove(scope: str, user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        db.execute("DELETE FROM vault_catalogues WHERE scope=%s", (scope,))
        lock(db, user, 'vault_sync')
    return {"ok": True}


def entries(user, query="", offset=0):
    published = catalogues(user)
    rows = [
        dict(e, scope=c["scope"], stale=c["stale"], updated=c["updated"],
             api_request_supported=e["kind"] == "token" and e["origin"].startswith("https://"),
             http_request_supported=e["kind"] in ("login", "token") and bool(e["origin"]))
        for c in published
        for e in c["entries"]
        if query.casefold() in (e["title"] + " " + e["origin"]).casefold()
    ]
    return dict(
        entries=rows[offset : offset + 20],
        next_offset=offset + 20 if len(rows) > offset + 20 else None,
        catalogue_state="needs_refresh" if any(c["stale"] for c in published) else "current" if published else "not_published",
        catalogue_scope="published_entries",
        requires_confirmation=True,
        secrets_available=False,
    )


def propose(user, identity, scope, entry_id, action, reason):
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("vault-use:" + str(user["id"]),))
        old = db.execute("SELECT * FROM vault_use_requests WHERE id=%s", (identity,)).fetchone()
        if old:
            if (old["scope"], old["entry_id"], old["action"], old["reason"]) != (
                scope,
                entry_id,
                action.model_dump(mode="json"),
                reason,
            ):
                raise HTTPException(409, "Anfragekennung bereits anders verwendet.")
            return status(identity, user)
        row = db.execute("SELECT * FROM vault_catalogues WHERE scope=%s", (scope,)).fetchone()
        if not row or current_version(db, scope) != row["version_id"]:
            raise HTTPException(
                409, "Eintragsverzeichnis fehlt oder ist veraltet. Tresor öffnen und abgleichen."
            )
        entry = next((e for e in row["entries"] if e["id"] == entry_id), None)
        http_plan = isinstance(action, vault_http.Plan)
        mcp = getattr(action, "kind", None) == "mcp"
        if mcp and scope != "personal":
            raise HTTPException(400, "MCP-Sitzungen benötigen einen persönlichen Tresoreintrag.")
        if not entry or entry["kind"] not in (("login", "token") if http_plan else ("token",)) or not entry["origin"]:
            raise HTTPException(400, "Dieser Eintrag hat keinen unterstützten HTTPS-API-Zugang.")
        # An intent is reviewable even when its destination still needs administrator approval.
        # Execution retains the live target-policy check before any network activity.
        service_access.origin(entry["origin"], check=False, allow_http=http_plan)
        if (
            db.execute(
                "SELECT count(*) n FROM vault_use_requests WHERE created>now()-interval '1 hour'"
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Zu viele Tresoranfragen. Bitte später erneut versuchen.")
        db.execute(
            "INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                identity,
                user["id"],
                scope,
                row["version_id"],
                entry_id,
                entry["title"],
                entry["origin"],
                Jsonb(action.model_dump(mode="json")),
                reason,
            ),
        )
        # PostgreSQL delivers this only on commit. Idempotent retries above emit no hint.
        db.execute('SELECT pg_notify(%s,%s)', (USE_CHANNEL, str(identity)))
    return status(identity, user)


@router.get("/requests")
def requests(user=Depends(current_user)):
    visible = {(c["scope"], c["version_id"], e["id"]) for c in catalogues(user) for e in c["entries"]}
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        db.execute(
            "UPDATE vault_use_requests SET state='uncertain' WHERE state='executing' AND started<now()-interval '2 minutes'"
        )
        rows = db.execute(
            "SELECT *,expires<=now() AS expired FROM vault_use_requests ORDER BY created DESC LIMIT 50"
        ).fetchall()
    allowed = set(service_access.allowed_origins())
    can_approve = bool(user.get('admin')) and not user.get('device_id') and not user.get('device_kind')
    result = [dict(r, target_approval_required=r['origin'] not in allowed, can_approve_target=can_approve)
              for r in rows if (r["scope"], r["version_id"], r["entry_id"]) in visible]
    from .vault_mcp import request_expiry
    for row in result:
        if row['action'].get('kind') == 'mcp':
            row['grant_expires'] = request_expiry(row, user)
    return result



@router.get("/requests/{identity}")
def status(identity: UUID, user=Depends(current_user)):
    row = next((r for r in requests(user) if r["id"] == identity), None)
    if not row:
        raise HTTPException(404, "Tresoranfrage nicht gefunden.")
    return row


@router.post("/requests/{identity}/decline")
def decline(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        db.execute(
            "UPDATE vault_use_requests SET state='declined' WHERE id=%s AND state='pending'", (identity,)
        )
        lock(db, user, 'vault_sync')
    return {"ok": True}


def credentials(value, expected_origin):
    # A browser sends these only after the exact action is confirmed. Never persist this dict.
    if not isinstance(value, dict) or set(value) != {
        "origin",
        "auth",
        "header",
        "id_header",
        "token_id",
        "token_secret",
    }:
        raise ValueError("Invalid credential envelope")
    if any(
        not isinstance(v, str) or len(v) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in v)
        for v in value.values()
    ):
        raise ValueError("Invalid credential field")
    if value["origin"] != expected_origin or not value["token_secret"]:
        raise ValueError("Wrong credential origin")
    auth = value["auth"]
    if auth not in ("bearer", "token_pair", "api_key", "headers"):
        raise ValueError("Unsupported authentication")
    if auth in ("token_pair", "headers") and not value["token_id"]:
        raise ValueError("Missing token ID")
    denied = {
        "host",
        "authorization",
        "cookie",
        "connection",
        "content-length",
        "content-type",
        "transfer-encoding",
        "accept",
        "accept-encoding",
        "origin",
        "referer",
        "upgrade",
        "te",
        "trailer",
    }
    for key in ["header", "id_header"] if auth == "headers" else ["header"] if auth == "api_key" else []:
        h = value[key]
        if (
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,63}", h)
            or h.lower() in denied
            or h.lower().startswith(("sec-", "proxy-"))
        ):
            raise ValueError("Invalid authentication header")
    if auth == "headers" and value["header"].lower() == value["id_header"].lower():
        raise ValueError("Duplicate headers")
    if auth == "token_pair" and ":" in value["token_id"] + value["token_secret"]:
        raise ValueError("Invalid token pair")
    return value


def send_once(cfg, action):
    parsed = service_access.origin(cfg["origin"])
    secret = cfg["token_secret"]
    if cfg["auth"] == "bearer":
        headers = {"Authorization": "Bearer " + secret}
    elif cfg["auth"] == "token_pair":
        headers = {"Authorization": "Token " + cfg["token_id"] + ":" + secret}
    else:
        headers = {cfg["header"]: secret}
        if cfg["auth"] == "headers":
            headers[cfg["id_header"]] = cfg["token_id"]
    headers.update(
        {"Accept": "application/json", "Accept-Encoding": "identity", "Content-Type": "application/json"}
    )
    status_code, reply_headers, payload = service_access.https_request(
        parsed,
        action["method"],
        action["path"],
        None if action["body"] is None else json.dumps(action["body"]),
        headers,
    )
    if reply_headers.get("content-encoding", "identity").lower() != "identity" or (
        payload and "json" not in reply_headers.get("content-type", "")
    ):
        raise ValueError("Unsupported response")
    # Reject reflection before any output is persisted or exposed to the model.
    for text in (secret, cfg["token_id"], cfg["token_id"] + ":" + secret):
        if not text:
            continue
        raw = text.encode()
        if any(
            v in payload
            for v in (raw, base64.b64encode(raw), raw.hex().encode(), quote(text, safe="").encode())
        ):
            raise ValueError("Credential reflection")
    result = json.loads(payload) if payload else None
    if service_access.redact(result, cfg) != result:
        raise ValueError("Encoded credential reflection")
    return {"http_status": status_code, "data": result, "untrusted_content": True}


@router.post("/requests/{identity}/approve")
async def approve(identity: UUID, request: Request, user=Depends(current_user)):
    # Manual parsing keeps secret values out of FastAPI validation-error details.
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 20000:
            raise HTTPException(413, "Freigabe zu groß.")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise HTTPException(422, "Ungültige Freigabe.") from None
    finally:
        raw[:] = b"\0" * len(raw)
    from starlette.concurrency import run_in_threadpool

    with connection(user["id"]) as db:
        row = db.execute("SELECT action FROM vault_use_requests WHERE id=%s", (identity,)).fetchone()
    handler = execute
    if row and row["action"].get("kind") == "mcp":
        from .vault_mcp import approve as handler
    return await run_in_threadpool(handler, identity, value, user)


def execute(identity, value, user):
    with connection(user["id"]) as db:
        lock(db, user, 'vault_sync')
        row = db.execute(
            "SELECT *,expires>now() valid FROM vault_use_requests WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not row or row["state"] != "pending" or not row["valid"]:
            raise HTTPException(409, "Anfrage abgelaufen, abgelehnt oder bereits verwendet.")
        if current_version(db, row["scope"]) != row["version_id"]:
            raise HTTPException(409, "Tresor inzwischen geändert. Neue Anfrage erforderlich.")
        catalogue = db.execute(
            "SELECT * FROM vault_catalogues WHERE scope=%s FOR SHARE", (row["scope"],)
        ).fetchone()
        entry = (
            next((e for e in catalogue["entries"] if e["id"] == row["entry_id"]), None) if catalogue else None
        )
        http_plan = row["action"].get("kind") == "http"
        kinds = ("login", "token") if http_plan else ("token",)
        if not entry or entry["origin"] != row["origin"] or entry["kind"] not in kinds:
            raise HTTPException(409, "Eintrag nicht mehr verfügbar.")
        try:
            cfg = vault_http.credentials(value, row["origin"]) if http_plan else credentials(value, row["origin"])
            service_access.origin(cfg["origin"], allow_http=http_plan)
        except (ValueError, ValidationError):
            raise HTTPException(422, "Ungültiger Dienstzugang.") from None
        db.execute("UPDATE vault_use_requests SET state='executing',started=now() WHERE id=%s", (identity,))
        lock(db, user, 'vault_sync')
    # Consume before network I/O: retries and concurrent confirmations cannot resend.
    result = None
    state = "uncertain"
    try:
        with connection(user["id"]) as db:
            lock(db, user, 'vault_sync')
            fresh = db.execute(
                "SELECT version_id,entries FROM vault_catalogues WHERE scope=%s FOR SHARE", (row["scope"],)
            ).fetchone()
            if (
                not fresh
                or fresh["version_id"] != row["version_id"]
                or not any(e["id"] == row["entry_id"] and e["origin"] == row["origin"] and e["kind"] in kinds for e in fresh["entries"])
                or current_version(db, row["scope"], lock=True) != row["version_id"]
            ):
                raise HTTPException(409, "Freigabe inzwischen widerrufen.")
            if not http_plan:
                result = send_once(cfg, row["action"])
        if http_plan:
            def check():
                with connection() as auth:
                    active = auth.execute("SELECT 1 FROM users WHERE id=%s AND active", (user["id"],)).fetchone()
                    session = auth.execute("SELECT 1 FROM sessions WHERE user_id=%s AND csrf=%s AND expires>clock_timestamp()",
                                           (user["id"], user.get("csrf", ""))).fetchone()
                    if not active or not session:
                        raise HTTPException(401, "Die freigebende Sitzung ist beendet.")
                with connection(user["id"]) as db:
                    lock(db, user, 'vault_sync')
                    current = db.execute("SELECT * FROM vault_catalogues WHERE scope=%s", (row["scope"],)).fetchone()
                    live = db.execute("SELECT 1 FROM vault_use_requests WHERE id=%s AND state='executing' AND expires>now()", (identity,)).fetchone()
                    if (not live or not current or current["version_id"] != row["version_id"]
                        or current_version(db, row["scope"]) != row["version_id"]
                        or not any(e["id"] == row["entry_id"] and e["origin"] == row["origin"] and e["kind"] in kinds for e in current["entries"])):
                        raise HTTPException(409, "Freigabe inzwischen widerrufen.")
            result = vault_http.send_plan(cfg, row["action"], check)
        state = "uncertain" if result.get("uncertain") else "failed" if result.get("error") else "completed" if 200 <= result["http_status"] < 300 else "failed"
    except (OSError, ValueError, RecursionError, http.client.HTTPException, HTTPException):
        state = "uncertain" if http_plan or row["action"]["method"] != "GET" else "failed"
    finally:
        cfg.clear()
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE vault_use_requests SET state=%s,result=%s WHERE id=%s", (state, Jsonb(result), identity)
        )
    return {"state": state, "result": result}
