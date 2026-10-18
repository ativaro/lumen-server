"""Published entry labels and one-use consent. No stored/decrypted Vault credentials."""

import base64
import http.client
import json
import re
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection
from . import service_access

router = APIRouter(prefix="/api/vault/assistant")


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Za-z0-9+/=_-]{16,64}$")
    title: str = Field(max_length=200)
    kind: Literal["login", "token", "note", "recovery", "other"]
    origin: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def service_origin(self):
        if self.origin:
            service_access.origin(self.origin, check=False)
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
        if current_version(db, body.scope) != body.version_id:
            raise HTTPException(409, "Tresor inzwischen geändert. Erst abgleichen.")
        db.execute(
            "INSERT INTO vault_catalogues(user_id,scope,version_id,entries) VALUES(%s,%s,%s,%s) "
            "ON CONFLICT(user_id,scope) DO UPDATE SET version_id=excluded.version_id,entries=excluded.entries,updated=now()",
            (user["id"], body.scope, body.version_id, Jsonb([e.model_dump() for e in body.entries])),
        )
    return {"ok": True}


@router.get("/catalogue")
def catalogues(
    user=Depends(current_user),
    scope: Annotated[str | None, Query(pattern=r"^(personal|shared/[0-9a-f-]{36})$")] = None,
):
    with connection(user["id"]) as db:
        query = "SELECT scope,version_id,entries,updated FROM vault_catalogues"
        if scope is not None:
            query += " WHERE scope=%s"
        rows = db.execute(query + " ORDER BY scope", (scope,) if scope is not None else ()).fetchall()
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
        db.execute("DELETE FROM vault_catalogues WHERE scope=%s", (scope,))
    return {"ok": True}


def entries(user, query="", offset=0):
    rows = [
        dict(e, scope=c["scope"], stale=c["stale"], updated=c["updated"])
        for c in catalogues(user)
        for e in c["entries"]
        if query.casefold() in (e["title"] + " " + e["origin"]).casefold()
    ]
    return dict(
        entries=rows[offset : offset + 20],
        next_offset=offset + 20 if len(rows) > offset + 20 else None,
        requires_confirmation=True,
        secrets_available=False,
    )


def task_context(db, identity, generation, user):
    if identity is None or generation is None:
        raise HTTPException(409, "Anfrage ohne gebundenen Auftrag. Bitte neu anfordern.")
    from .service_tasks import guard
    from .assistant_tools import principal, permitted, TOOLS
    from psycopg.errors import InsufficientPrivilege

    task = guard(db, identity, user, generation, ("running", "waiting_approval", "completed"))
    try:
        db.execute("SELECT lumen_lock_vault_actor(%s)", (task.get("tool_device_id"),))
    except InsufficientPrivilege:
        raise HTTPException(403, "Die Auftragsfreigabe wurde entzogen.") from None
    caller = principal(task)
    permitted(task, TOOLS["lumen_vault_request"], caller)
    return task


def propose(user, identity, scope, entry_id, action, reason, *, task):
    with connection(user["id"]) as db:
        bound = task_context(db, task["id"], task["generation"], user)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("vault-use:" + str(user["id"]),))
        old = db.execute("SELECT * FROM vault_use_requests WHERE id=%s", (identity,)).fetchone()
        if old:
            if (old["scope"], old["entry_id"], old["action"], old["reason"], old["task_id"], old["task_generation"]) != (
                scope,
                entry_id,
                action.model_dump(),
                reason,
                bound["id"],
                bound["generation"],
            ):
                raise HTTPException(409, "Anfragekennung bereits anders verwendet.")
            return status(identity, user)
        row = db.execute("SELECT * FROM vault_catalogues WHERE scope=%s", (scope,)).fetchone()
        if not row or current_version(db, scope) != row["version_id"]:
            raise HTTPException(
                409, "Eintragsverzeichnis fehlt oder ist veraltet. Tresor öffnen und abgleichen."
            )
        entry = next((e for e in row["entries"] if e["id"] == entry_id), None)
        if not entry or entry["kind"] != "token" or not entry["origin"]:
            raise HTTPException(400, "Dieser Eintrag hat keinen unterstützten HTTPS-API-Zugang.")
        service_access.origin(entry["origin"])
        if (
            db.execute(
                "SELECT count(*) n FROM vault_use_requests WHERE created>now()-interval '1 hour'"
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Zu viele Tresoranfragen. Bitte später erneut versuchen.")
        db.execute(
            "INSERT INTO vault_use_requests(id,user_id,scope,version_id,entry_id,title,origin,action,reason,task_id,task_generation) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                identity,
                user["id"],
                scope,
                row["version_id"],
                entry_id,
                entry["title"],
                entry["origin"],
                Jsonb(action.model_dump()),
                reason,
                bound["id"],
                bound["generation"],
            ),
        )
    return status(identity, user)


@router.get("/requests")
def requests(
    user=Depends(current_user),
    scope: Annotated[str | None, Query(pattern=r"^(personal|shared/[0-9a-f-]{36})$")] = None,
    summary: bool = False,
):
    visible = {(c["scope"], c["version_id"], e["id"]) for c in catalogues(user, scope) for e in c["entries"]}
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE vault_use_requests SET state='uncertain' WHERE state='executing' AND started<now()-interval '2 minutes'"
        )
        fields = (
            "id,user_id,scope,version_id,entry_id,title,origin,action,reason,state,created,expires,started,task_id,task_generation"
            if summary else "*"
        )
        query = "SELECT " + fields + ",expires<=now() AS expired FROM vault_use_requests"
        if scope is not None:
            query += " WHERE scope=%s"
        rows = db.execute(query + " ORDER BY created DESC LIMIT 50", (scope,) if scope is not None else ()).fetchall()
    return [r for r in rows if (r["scope"], r["version_id"], r["entry_id"]) in visible]


@router.get("/requests/{identity}")
def status(identity: UUID, user=Depends(current_user)):
    row = next((r for r in requests(user) if r["id"] == identity), None)
    if not row:
        raise HTTPException(404, "Tresoranfrage nicht gefunden.")
    return row


@router.post("/requests/{identity}/decline")
def decline(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE vault_use_requests SET state='declined' WHERE id=%s AND state='pending'", (identity,)
        )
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

    return await run_in_threadpool(execute, identity, value, user)


def scope_context(db, row):
    shared = row["scope"].startswith("shared/")
    if shared:
        from .vault_shared import access
        # Shared readers cannot take UPDATE-policy row locks; this canonical
        # advisory lock serializes all shared head/membership changes instead.
        access(db, UUID(row["scope"][7:]))
    catalogue = db.execute(
        "SELECT version_id,entries FROM vault_catalogues WHERE scope=%s FOR SHARE", (row["scope"],)
    ).fetchone()
    if (
        not catalogue
        or catalogue["version_id"] != row["version_id"]
        or not any(e["id"] == row["entry_id"] and e["origin"] == row["origin"] and e["kind"] == "token" for e in catalogue["entries"])
        or current_version(db, row["scope"], lock=not shared) != row["version_id"]
    ):
        raise HTTPException(409, "Freigabe inzwischen widerrufen.")


def execute(identity, value, user):
    from .mobile_devices import lock
    with connection(user["id"]) as db:
        row = db.execute(
            "SELECT *,expires>now() valid FROM vault_use_requests WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not row or row["state"] != "pending" or not row["valid"]:
            raise HTTPException(409, "Anfrage abgelaufen, abgelehnt oder bereits verwendet.")
        task_context(db, row["task_id"], row["task_generation"], user)
        lock(db, user, 'vault_sync')
        scope_context(db, row)
        try:
            cfg = credentials(value, row["origin"])
            service_access.origin(cfg["origin"])
        except (ValueError, ValidationError):
            raise HTTPException(422, "Ungültiger Dienstzugang.") from None
        db.execute("UPDATE vault_use_requests SET state='executing',started=now() WHERE id=%s", (identity,))
    # Consume before network I/O: retries and concurrent confirmations cannot resend.
    result = None
    state = "uncertain"
    try:
        with connection(user["id"]) as db:
            task_context(db, row["task_id"], row["task_generation"], user)
            lock(db, user, 'vault_sync')
            scope_context(db, row)
            result = send_once(cfg, row["action"])
        state = "completed" if 200 <= result["http_status"] < 300 else "failed"
    except (OSError, ValueError, RecursionError, http.client.HTTPException, HTTPException):
        state = "failed" if row["action"]["method"] == "GET" else "uncertain"
    finally:
        cfg.clear()
    with connection(user["id"]) as db:
        try:
            with db.transaction():
                task_context(db, row["task_id"], row["task_generation"], user)
                lock(db, user, 'vault_sync')
                scope_context(db, row)
        except HTTPException:
            # The action may have run, but revoked task/scope authority cannot receive its reply.
            state, result = "uncertain", None
        db.execute(
            "UPDATE vault_use_requests SET state=%s,result=%s WHERE id=%s", (state, Jsonb(result), identity)
        )
    return {"state": state, "result": result}
