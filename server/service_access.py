"""Shared encrypted configuration and bounded HTTPS for remaining SDK callers."""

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
from typing import Literal
from urllib.parse import quote, urlsplit, unquote
from fastapi import HTTPException
from pydantic import BaseModel, Field, model_validator
from .db import connection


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
        str(value[key]) != str(row[key]) for key in ("id", "user_id", "data_owner", "revision", "origin")
    ):
        raise HTTPException(409, "Die Zuordnung dieses Dienstzugangs ist ungültig.")
    return value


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
        ensure_audience(db, [row["data_owner"]], task["data_owner"])
        if (
            {"id": str(row["id"]), "revision": row["revision"]} not in task["service_refs"]
            or not config(row)["always_on"]
        ):
            raise HTTPException(403, "Dieser Dienst ist für den Auftrag nicht freigegeben.")
    if "device_id" in user:
        from .devices import require

        require(user, "services")
    return row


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
