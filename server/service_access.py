"""Owner-bound delegated credentials and fixed HTTPS operations. Never a general HTTP proxy."""

import base64
import fcntl
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
from typing import Literal
from urllib.parse import quote, urlsplit, unquote
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user, admin_user
from .content import access, personal_storage
from .db import connection
from .identity import verify

router = APIRouter(prefix="/api/services")
_unlocked = {}
_unlock_lock = threading.Lock()


class Operation(BaseModel):
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    title: str = Field(min_length=1, max_length=100)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def fixed_path(self):
        value = unquote(self.path)
        if (
            not self.path.startswith("/")
            or self.path.startswith("//")
            or any(c.isspace() or ord(c) < 32 for c in value)
            or "\\" in value
            or "#" in value
            or any(part in (".", "..") for part in value.split("/"))
        ):
            raise ValueError("Use a fixed absolute API path without traversal or fragments")
        return self


class Service(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(default=0, ge=0)
    title: str = Field(min_length=1, max_length=100)
    origin: str = Field(max_length=300)
    auth: Literal["bearer", "api_key", "token_pair"] = "bearer"
    header: str = Field(default="Authorization", pattern=r"^(Authorization|X-[A-Za-z0-9-]{1,60})$")
    prefix: str = Field(default="Token", pattern=r"^[A-Za-z0-9_-]{1,30}$")
    token_id: SecretStr = Field(default=SecretStr(""), max_length=4000)
    token_secret: SecretStr = Field(default=SecretStr(""), max_length=4000)
    always_on: bool = False
    operations: list[Operation] = Field(min_length=1, max_length=20)


def origin(value, check=True, *, allow_http=False):
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise HTTPException(400, "Bitte einen gültigen HTTPS-Ursprung angeben.")
    if (
        parsed.scheme not in (("https", "http") if allow_http else ("https",))
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
        or any(c.isspace() for c in value)
    ):
        raise HTTPException(400, "Bitte einen reinen HTTPS-Ursprung angeben.")
    if check and value not in allowed_origins():
        raise HTTPException(400, "Dieses Dienstziel ist noch nicht von der Serververwaltung freigegeben.")
    try:
        if parsed.port == 0:
            raise ValueError("Invalid port")
        value.encode("ascii")
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Bitte einen gültigen HTTPS-Ursprung angeben.")
    return parsed


def origin_defaults(purpose="service"):
    return (
        os.getenv("LUMEN_PROVIDER_ORIGINS", "https://ollama.com").split(",")
        if purpose == "provider"
        else os.getenv("LUMEN_SERVICE_ORIGINS", "").split(",")
    )


def allowed_origins(purpose="service"):
    with connection() as db:
        saved = [
            r["origin"]
            for r in db.execute("SELECT origin FROM service_origins WHERE purpose=%s", (purpose,)).fetchall()
        ]
    return sorted(set(saved + [v for v in origin_defaults(purpose) if v]))


class Origin(BaseModel):
    purpose: Literal["service", "provider"] = "service"
    origin: str = Field(max_length=300)
    allow_plaintext: bool = False


@router.get("/origins")
def origins(purpose: Literal["service", "provider"] = "service", user=Depends(current_user)):
    managed = origin_defaults(purpose)
    return [{"origin": v, "host_managed": v in managed} for v in allowed_origins(purpose)]


@router.post("/origins")
def allow_origin(body: Origin, user=Depends(admin_user)):
    parsed = origin(body.origin, check=False, allow_http=body.purpose == "service" and body.allow_plaintext)
    try:
        resolve(parsed)
    except (OSError, ValueError):
        raise HTTPException(400, "Dieses Ziel ist nicht erreichbar oder nicht erlaubt.")
    with connection() as db:
        db.execute(
            "INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
            (body.origin, user["id"], body.purpose),
        )
    return {"ok": True}


@router.delete("/origins")
def disallow_origin(body: Origin, user=Depends(admin_user)):
    if body.origin in origin_defaults(body.purpose):
        raise HTTPException(409, "Dieses Ziel wird von der Host-Konfiguration verwaltet.")
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE origin=%s AND purpose=%s", (body.origin, body.purpose))
    return {"ok": True}


def resolve(parsed):
    addresses = socket.getaddrinfo(parsed.hostname, parsed.port or (80 if parsed.scheme == "http" else 443), type=socket.SOCK_STREAM)
    if not addresses or len(addresses) > 32:
        raise ValueError("No bounded service address")
    ips = []
    for item in addresses:
        ip = ipaddress.ip_address(item[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise ValueError("Forbidden service address")
        ips.append(str(ip))
    return ips[0]


def service_cipher():
    # Separate key volume: neither engine profiles nor desktop backup uploads can reach it.
    path = Path(os.getenv("LUMEN_SERVICE_KEY_FILE", ".runtime/service-keys/key"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(Fernet.generate_key())
                output.flush()
                os.fsync(output.fileno())
        if path.stat().st_mode & 0o077:
            raise RuntimeError("Service key file requires private permissions")
        return Fernet(path.read_bytes())


def config(row):
    try:
        value = json.loads(service_cipher().decrypt(row["config_cipher"].encode()))
    except InvalidToken:
        raise HTTPException(
            423,
            "Dienstschlüssel fehlt oder wurde ersetzt. Bitte die vollständige Serversicherung wiederherstellen.",
        )
    if any(
        str(value[key]) != str(row[key]) for key in ("id", "user_id", "workspace_id", "revision", "origin")
    ):
        raise HTTPException(409, "Die Zuordnung dieses Dienstzugangs ist ungültig.")
    return value


def unlocked(row, cfg):
    with _unlock_lock:
        return cfg["always_on"] or _unlocked.get((str(row["id"]), row["revision"]), 0) > time.monotonic()


def metadata(row):
    cfg = config(row)
    return {
        **{key: row[key] for key in ("id", "title", "origin", "revision", "revoked")},
        "always_on": cfg["always_on"],
        "unlocked": unlocked(row, cfg) and not row["revoked"],
        "operations": cfg["operations"],
    }


def owned(db, identity, user):
    row = db.execute(
        "SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked FOR SHARE",
        (identity, user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Dienstzugang nicht gefunden.")
    if config(row).get("kind") == "remote_mcp":
        raise HTTPException(409, "Diese Verbindung verwendet Remote-MCP-Werkzeuge.")
    if user.get("task_id"):
        from .service_tasks import guard

        task = guard(db, user["task_id"], user, user["generation"], ("running", "waiting_approval"))
        from .context import ensure_audience
        ensure_audience(db, [row["workspace_id"]], task["workspace_id"])
        if (
            {"id": str(row["id"]), "revision": row["revision"]} not in task["service_refs"]
            or not config(row)["always_on"]
        ):
            raise HTTPException(403, "Dieser Dienst ist für den Auftrag nicht freigegeben.")
    if "device_id" in user:
        from .devices import require

        require(user, "services")
    return row


@router.get("")
def services(user=Depends(current_user)):
    with connection(user["id"]) as db:
        return [
            metadata(row)
            for row in db.execute(
                "SELECT * FROM service_access WHERE user_id=%s AND NOT revoked ORDER BY created",
                (user["id"],),
            ).fetchall()
            if config(row).get("kind") != "remote_mcp"
        ]


@router.post("")
def save(body: Service, user=Depends(current_user)):
    origin(body.origin)
    if len({op.id for op in body.operations}) != len(body.operations):
        raise HTTPException(400, "Operationsnamen müssen eindeutig sein.")
    with connection(user["id"]) as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (str(user["id"]),))
        old = db.execute("SELECT * FROM service_access WHERE id=%s FOR UPDATE", (body.id,)).fetchone()
        if old and config(old).get("kind") == "remote_mcp":
            raise HTTPException(409, "Dieser Dienstzugang hat einen anderen Verbindungstyp.")
        storage = old["workspace_id"] if old else personal_storage(user)
        access(user, storage, True)
        if (old and old["revision"] != body.revision) or (not old and body.revision):
            raise HTTPException(409, "Dienstzugang inzwischen geändert.")
        value = body.model_dump(mode="json", exclude={"token_id", "token_secret"})
        value.update(
            user_id=str(user["id"]),
            workspace_id=str(storage),
            revision=body.revision + 1,
            token_id=body.token_id.get_secret_value(),
            token_secret=body.token_secret.get_secret_value(),
        )
        if not value["token_secret"] and old:
            previous = config(old)
            if any(previous[key] != value[key] for key in ("origin", "auth", "header", "prefix")):
                raise HTTPException(
                    400, "Bei geändertem Authentifizierungsziel bitte einen neuen Token eingeben."
                )
            value["token_secret"] = previous["token_secret"]
            value["token_id"] = value["token_id"] or previous["token_id"]
        if (
            len(value["token_secret"]) < 8
            or (body.auth == "token_pair" and not value["token_id"])
            or any(ord(c) < 32 or ord(c) > 126 for c in value["token_id"] + value["token_secret"])
        ):
            raise HTTPException(400, "Bitte gültige Zugangswerte eingeben; sie werden nicht zurückgegeben.")
        if (
            not old
            and db.execute(
                "SELECT count(*) AS n FROM service_access WHERE user_id=%s AND NOT revoked", (user["id"],)
            ).fetchone()["n"]
            >= 50
        ):
            raise HTTPException(429, "Maximal 50 aktive Dienstzugänge.")
        encrypted = service_cipher().encrypt(json.dumps(value).encode()).decode()
        row = db.execute(
            "INSERT INTO service_access(id,user_id,workspace_id,title,origin,config_cipher,revision) VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(id) DO UPDATE SET title=excluded.title,origin=excluded.origin,config_cipher=excluded.config_cipher,revision=excluded.revision,revoked=false RETURNING *",
            (body.id, user["id"], storage, body.title, body.origin, encrypted, value["revision"]),
        ).fetchone()
    with _unlock_lock:
        for key in list(_unlocked):
            if key[0] == str(body.id) or _unlocked[key] <= time.monotonic():
                del _unlocked[key]
        _unlocked[(str(body.id), value["revision"])] = time.monotonic() + 900
    return metadata(row)


class Unlock(BaseModel):
    password: SecretStr = Field(max_length=512)


@router.post("/{identity}/unlock")
def unlock(identity: UUID, body: Unlock, request: Request, user=Depends(current_user)):
    # Reuse the existing login throttle as well as the account passphrase hash.
    from .auth import limit

    limit(request, "service-unlock:" + str(user["id"]))
    with connection() as db:
        account = db.execute(
            "SELECT password_hash FROM users WHERE id=%s AND active", (user["id"],)
        ).fetchone()
    if not account or not verify(account["password_hash"], body.password.get_secret_value()):
        raise HTTPException(403, "Passphrase nicht bestätigt.")
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
    with _unlock_lock:
        _unlocked[(str(identity), row["revision"])] = time.monotonic() + 900
    return {"ok": True}


@router.delete("/{identity}")
def revoke(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE service_access SET revoked=true WHERE id=%s AND user_id=%s", (identity, user["id"])
        )
    from .vault_mcp import discard
    discard(identity)
    with _unlock_lock:
        for key in list(_unlocked):
            if key[0] == str(identity):
                del _unlocked[key]
    return {"ok": True}


def redact(value, cfg):
    forms = []
    combined = cfg["token_id"] + ":" + cfg["token_secret"]
    for secret in (
        cfg["token_secret"],
        cfg["token_id"],
        combined,
        "Bearer " + cfg["token_secret"],
        cfg.get("prefix", "Token") + " " + combined,
    ):
        if secret:
            forms.extend((secret, base64.b64encode(secret.encode()).decode(), quote(secret, safe="")))

    pattern = (
        re.compile("|".join(re.escape(s) for s in sorted(set(forms), key=len, reverse=True)))
        if forms
        else None
    )

    def clean(item):
        if isinstance(item, str):
            return pattern.sub("[redacted]", item) if pattern else item
        if isinstance(item, list):
            return [clean(x) for x in item]
        if isinstance(item, dict):
            return {clean(k): clean(v) for k, v in item.items()}
        return item

    return clean(value)


def send(cfg, op, body):
    parsed = origin(cfg["origin"])
    auth = cfg["token_secret"]
    if cfg["auth"] == "bearer":
        auth = "Bearer " + auth
    elif cfg["auth"] == "token_pair":
        auth = cfg["prefix"] + " " + cfg["token_id"] + ":" + auth
    status, headers, payload = https_request(
        parsed,
        op["method"],
        op["path"],
        None if op["method"] == "GET" else json.dumps(body),
        {cfg["header"]: auth, "Accept": "application/json", "Content-Type": "application/json"},
    )
    if payload and "json" not in headers.get("content-type", "").lower():
        raise ValueError("Expected JSON")
    result = json.loads(payload) if payload else {}
    return status, redact(result, cfg)


def https_request(
    parsed, method, path, body, headers, limit=1024 * 1024, *, resolve_address=None, allow_redirects=False,
    allow_http=False, cookie_jar=None
):
    """Bounded verified transport; caller must authorize the origin before calling."""
    if parsed.scheme != "https" and not (allow_http and parsed.scheme == "http"):
        raise ValueError("HTTPS required")
    address = (resolve_address or resolve)(parsed)
    port = parsed.port or (80 if parsed.scheme == "http" else 443)
    channel = (http.client.HTTPConnection if parsed.scheme == "http" else http.client.HTTPSConnection)(parsed.hostname, port, timeout=10)
    cookie_request = None
    if cookie_jar is not None:
        from urllib.request import Request
        cookie_request = Request(parsed.geturl() + path, headers=headers, method=method)
        cookie_jar.add_cookie_header(cookie_request)
        headers = dict(cookie_request.header_items())
    deadline = None
    expired = threading.Event()
    try:
        # DNS is resolved once. TLS still verifies the approved hostname (no proxy/redirect path).
        raw = socket.create_connection((address, port), timeout=10)
        try:
            channel.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parsed.hostname) if parsed.scheme == "https" else raw
        except BaseException:
            raw.close()
            raise
        secure_socket = channel.sock

        def expire():
            expired.set()
            try:
                secure_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        # A socket timeout alone lets a continuously trickling response run forever.
        deadline = threading.Timer(15, expire)
        deadline.daemon = True
        deadline.start()
        channel.request(method, path, body=body, headers=headers)
        response = channel.getresponse()
        if cookie_jar is not None:
            cookie_jar.extract_cookies(response, cookie_request)
        if 300 <= response.status < 400:
            if allow_redirects:
                return response.status, {key.lower(): value for key, value in response.getheaders()}, b""
            raise ValueError("Redirect refused")
        payload = response.read(limit + 1)
        if expired.is_set():
            raise TimeoutError("Service response deadline exceeded")
        if len(payload) > limit:
            raise ValueError("Service response too large")
        return response.status, {key.lower(): value for key, value in response.getheaders()}, payload
    except OSError:
        if expired.is_set():
            raise TimeoutError("Service response deadline exceeded") from None
        raise
    finally:
        if deadline is not None:
            deadline.cancel()
        channel.close()


class Call(BaseModel):
    id: UUID
    operation: str = Field(max_length=60)
    body: dict = Field(default_factory=dict)


@router.get("/calls")
def calls(user=Depends(current_user)):
    with connection(user["id"]) as db:
        expired = db.execute(
            "UPDATE service_calls SET state='uncertain' WHERE user_id=%s AND state='executing' AND started<now()-interval '2 minutes' RETURNING *",
            (user["id"],),
        ).fetchall()
        from .service_tasks import resume

        for call in expired:
            resume(db, call)
        return db.execute(
            "SELECT c.*,s.title,s.origin FROM service_calls c JOIN service_access s ON s.id=c.service_id WHERE c.user_id=%s ORDER BY c.created DESC LIMIT 50",
            (user["id"],),
        ).fetchall()


@router.post("/{identity}/calls")
def propose(identity: UUID, body: Call, user=Depends(current_user)):
    if len(json.dumps(body.body)) > 32000:
        raise HTTPException(413, "Maximal 32 KB pro Dienstanfrage.")
    with connection(user["id"]) as db:
        row = owned(db, identity, user)
        cfg = config(row)
        op = next((op for op in cfg["operations"] if op["id"] == body.operation), None)
        if not op:
            raise HTTPException(400, "Operation nicht freigegeben.")
        if op["method"] == "GET" and body.body:
            raise HTTPException(400, "Lesende Anfragen verwenden den festgelegten Pfad.")
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("service-call:" + str(user["id"]),)
        )
        old = db.execute("SELECT * FROM service_calls WHERE id=%s", (body.id,)).fetchone()
        if old:
            if (
                old["service_id"] != identity
                or old["operation"] != body.operation
                or old["body"] != body.body
            ):
                raise HTTPException(409, "Diese Anfragekennung gehört zu einem anderen Inhalt.")
            return old
        if (
            db.execute(
                "SELECT count(*) AS n FROM service_calls WHERE user_id=%s AND created>now()-interval '1 hour'",
                (user["id"],),
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Maximal 100 Dienstanfragen pro Stunde.")
        proposal = db.execute(
            "INSERT INTO service_calls(id,service_id,user_id,workspace_id,service_revision,operation,body,task_id,task_generation) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
            (
                body.id,
                identity,
                user["id"],
                row["workspace_id"],
                row["revision"],
                body.operation,
                Jsonb(body.body),
                user.get("task_id"),
                user.get("generation"),
            ),
        ).fetchone()
    return execute(body.id, user, read_only=True) if op["method"] == "GET" else proposal


def execute(identity, user, read_only=False):
    with connection(user["id"]) as db:
        call = db.execute(
            "SELECT *,expires>now() AS valid FROM service_calls WHERE id=%s FOR UPDATE", (identity,)
        ).fetchone()
        if not call:
            raise HTTPException(404, "Dienstanfrage nicht gefunden.")
        if call.get("task_id"):
            from .service_tasks import guard

            guard(
                db,
                call["task_id"],
                user,
                call["task_generation"],
                ("running",) if read_only else ("waiting_approval",),
            )
            user = {**user, "task_id": call["task_id"], "generation": call["task_generation"]}
        row = owned(db, call["service_id"], user)
        cfg = config(row)
        if call["state"] != "pending" or not call["valid"] or row["revision"] != call["service_revision"]:
            raise HTTPException(409, "Die Anfrage ist abgelaufen, geändert oder bereits übernommen.")
        op = next(op for op in cfg["operations"] if op["id"] == call["operation"])
        if read_only and op["method"] != "GET":
            raise HTTPException(403, "Schreibaktion benötigt deine Browserbestätigung.")
        if not unlocked(row, cfg):
            raise HTTPException(423, "Dienstzugang gesperrt. Bitte in Einstellungen entsperren.")
        db.execute("UPDATE service_calls SET state='executing',started=now() WHERE id=%s", (identity,))
    state = "uncertain"
    status = None
    result = None
    try:
        with connection(user["id"]) as db:
            fresh = owned(db, call["service_id"], user)
            if fresh["revision"] != call["service_revision"] or not unlocked(fresh, config(fresh)):
                raise HTTPException(409, "Dienstzugang geändert.")
            status, result = send(cfg, op, call["body"])
            state = (
                "completed" if 200 <= status < 300 else ("failed" if op["method"] == "GET" else "uncertain")
            )
    except (OSError, ValueError, RecursionError, http.client.HTTPException, HTTPException):
        state = "failed" if op["method"] == "GET" else "uncertain"
    with connection(user["id"]) as db:
        result = db.execute(
            "UPDATE service_calls SET state=%s,status_code=%s,result=%s WHERE id=%s RETURNING *",
            (state, status, Jsonb(result), identity),
        ).fetchone()
        from .service_tasks import resume

        resume(db, result)
        return result


@router.post("/calls/{identity}/approve")
def approve(identity: UUID, user=Depends(current_user)):
    return execute(identity, user)


@router.post("/calls/{identity}/decline")
def decline(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        call = db.execute(
            "UPDATE service_calls SET state='declined' WHERE id=%s AND state='pending' RETURNING *",
            (identity,),
        ).fetchone()
        if call:
            from .service_tasks import resume

            resume(db, call)
    return {"ok": True}
