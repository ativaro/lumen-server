"""API-only, bounded Streamable HTTP relay. Never serialize its credential dictionary.

The caller owns grant authority; ``check`` must finish each transaction before returning.
Session handles are process-local and scoped to both grant and task. An unsafe or
revoked event terminates an established SSE stream without forwarding that event.
"""

import asyncio
from contextvars import ContextVar
import json
import logging
import re
import secrets
import ssl
import threading
import time
from urllib.parse import urlsplit, unquote_plus

import anyio
import httpx
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from . import service_access as broker
from .vault_http import contains_secret

LIMIT = 1024 * 1024
LIFETIME = 120.0
POLL = 0.5
# Database-backed consent checks can take longer than one polling interval.
CHECK_TIMEOUT = 5.0
SESSION_TTL = 3600.0
SESSION_LIMIT = 512
SESSIONS_PER_GRANT = 16
CONCURRENT_PER_GRANT = 4
_sessions = {}
_active = {}
_forgotten = set()
_lock = threading.Lock()
_private_io = ContextVar("vault_mcp_private_io", default=False)


class _PrivateLogs(logging.Filter):
    def filter(self, record):
        return not _private_io.get()


# HTTPX logs full request paths at INFO; HTTPCore DEBUG includes response headers.
# Suppress only this relay's IO context, including child tasks, using public logging APIs.
for _logger in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
                "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_logger).addFilter(_PrivateLogs())


class _Reject(Exception):
    def __init__(self, status=502):
        self.status = status


async def _quiet(awaitable):
    token = _private_io.set(True)
    try:
        return await awaitable
    finally:
        _private_io.reset(token)


def _error(status):
    return JSONResponse({"detail": "Lumen MCP-Verbindung nicht verfügbar oder nicht mehr freigegeben."}, status_code=status)


def _prune():
    now = time.monotonic()
    for key in list(_sessions):
        if _sessions[key][1] <= now:
            del _sessions[key]


def forget(grant_id: str) -> None:
    """Discard only this grant's session/resume capabilities; leave IO accounting intact."""
    with _lock:
        for key in list(_sessions):
            if key[0] == grant_id:
                del _sessions[key]
        # An already-open response must not recreate a mapping after revocation.
        # This tombstone lives only until that grant's last active IO closes.
        if _active.get(grant_id):
            _forgotten.add(grant_id)


def task_keys(grant_id):
    with _lock:
        _prune()
        return {key[1] for key in _sessions if key[0] == grant_id}


def forget_tasks(grant_id, finished):
    # Delete only positively ended generations, never a new task absent from an old snapshot.
    with _lock:
        for key in list(_sessions):
            if key[0] == grant_id and key[1] in finished:
                del _sessions[key]


def _session(scope, handle, kind="session"):
    with _lock:
        _prune()
        key = (*scope, kind, handle)
        if key not in _sessions:
            raise _Reject(409)
        value = _sessions[key][0]
        _sessions[key] = (value, time.monotonic() + SESSION_TTL)
        return value


def _handle(scope, upstream, kind="session"):
    with _lock:
        _prune()
        if scope[0] in _forgotten:
            raise _Reject(409)
        for key, (value, _) in _sessions.items():
            if key[:3] == (*scope, kind) and value == upstream:
                _sessions[key] = (value, time.monotonic() + SESSION_TTL)
                return key[3]
        # Resume is optional: retain only bounded recent event handles. Session
        # handles are never evicted to make room for another task's events.
        if kind == "event":
            recent = [key for key in _sessions if key[0] == scope[0] and key[2] == "event"]
            if len(recent) >= 128:
                del _sessions[recent[0]]
        elif sum(key[0] == scope[0] and key[2] == "session" for key in _sessions) >= SESSIONS_PER_GRANT:
            raise _Reject(429)
        if len(_sessions) >= SESSION_LIMIT:
            oldest = next((key for key in _sessions if key[2] == "event"), None)
            if oldest is None:
                raise _Reject(429)
            del _sessions[oldest]
        value = secrets.token_urlsafe(32)
        _sessions[(*scope, kind, value)] = (upstream, time.monotonic() + SESSION_TTL)
        return value


def _text(value, maximum=4096):
    return isinstance(value, str) and 0 < len(value) <= maximum and all(32 <= ord(c) < 127 for c in value)


def _target(credential):
    """Authorize and resolve afresh; the returned request URL cannot resolve again."""
    value = credential["url"]
    if not _text(value) or "\\" in value or any(c.isspace() for c in value):
        raise _Reject(400)
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.fragment or "#" in value):
        raise _Reject(400)
    approved = broker.origin(parsed.scheme + "://" + parsed.netloc,
                             allow_http=credential["allow_plaintext"] is True)
    address = broker.resolve(approved)
    url = httpx.URL(value).copy_with(host=address)
    return url, parsed.netloc, parsed.hostname, parsed


def _headers(request, credential, scope):
    allowed = {"accept", "content-type", "mcp-protocol-version", "mcp-session-id", "last-event-id"}
    result = {}
    for raw_name, raw_value in request.scope["headers"]:
        name, value = raw_name.decode("latin1").lower(), raw_value.decode("latin1")
        if name not in allowed:
            continue
        if name in result or not _text(value):
            raise _Reject(400)
        result[name] = value
    if request.headers.get("content-encoding", "identity").lower() != "identity":
        raise _Reject(415)
    if request.method == "POST" and result.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise _Reject(415)
    if "mcp-session-id" in result:
        result["mcp-session-id"] = _session(scope, result["mcp-session-id"])
    if "last-event-id" in result:
        result["last-event-id"] = _session(scope, result["last-event-id"], "event")
    reserved = allowed | {"host", "connection", "content-length", "transfer-encoding", "upgrade", "te", "trailer",
                          "proxy-authorization", "proxy-authenticate", "keep-alive", "origin", "set-cookie",
                          "content-encoding", "accept-encoding", "expect"}
    names = set()
    if not isinstance(credential["headers"], dict) or len(credential["headers"]) > 16:
        raise _Reject(400)
    for name, value in credential["headers"].items():
        if (not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}", name)
                or name.lower() in reserved or name.lower() in names or not _text(value)):
            raise _Reject(400)
        names.add(name.lower())
        result[name.lower()] = value
    result.setdefault("accept", "application/json, text/event-stream")
    result["accept-encoding"] = "identity"
    return result


class _Watch:
    def __init__(self, request, check):
        self.request, self.check = request, check
        self.deadline = time.monotonic() + LIFETIME
        self.next_check = 0
        self.lock = asyncio.Lock()

    async def verify(self, *, disconnect=True):
        async with self.lock:
            now = time.monotonic()
            if now >= self.deadline:
                raise _Reject(504)
            if now >= self.next_check:
                try:
                    await asyncio.wait_for(self.check(), timeout=min(CHECK_TIMEOUT, self.deadline - now))
                except TimeoutError:
                    raise _Reject(504) from None
                except HTTPException as exc:
                    raise _Reject(exc.status_code if exc.status_code in (401, 403, 409, 410, 429) else 403) from None
                self.next_check = time.monotonic() + POLL
            if disconnect and await self.request.is_disconnected():
                raise _Reject(400)

    async def wait(self, awaitable, *, disconnect=True):
        pending = asyncio.ensure_future(_quiet(awaitable))
        try:
            while True:
                done, _ = await asyncio.wait({pending}, timeout=max(0, min(POLL, self.deadline - time.monotonic())))
                await self.verify(disconnect=disconnect)
                if done:
                    return pending.result()
        finally:
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


class _Resources:
    def __init__(self, grant):
        self.grant, self.client, self.response, self.closed = grant, None, None, False
        self.receipt = None

    async def close(self):
        if self.closed:
            return
        self.closed = True
        # Starlette's older ASGI disconnect path uses an AnyIO cancelled scope.
        # Shield bounded close operations so cancellation cannot skip socket close.
        with anyio.CancelScope(shield=True):
            try:
                for item in (self.response, self.client):
                    if item is not None:
                        try:
                            await asyncio.wait_for(_quiet(item.aclose()), timeout=2)
                        except Exception:
                            pass
            finally:
                try:
                    if self.receipt is not None:
                        await asyncio.to_thread(self.receipt.finish)
                finally:
                    with _lock:
                        _active[self.grant] -= 1
                        if not _active[self.grant]:
                            del _active[self.grant]
                            _forgotten.discard(self.grant)



class _StreamResponse(StreamingResponse):
    def __init__(self, content, resources, watch, **kwargs):
        self.resources, self.watch = resources, watch
        super().__init__(content, **kwargs)

    async def __call__(self, scope, receive, send):
        started = False
        async def guarded_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)
        try:
            # The outer guard also covers downstream backpressure while the
            # generator is suspended at yield, not just idle upstream reads.
            await self.watch.wait(super().__call__(scope, receive, guarded_send))
        except _Reject as exc:
            if not started:
                await _error(exc.status)(scope, receive, send)
        finally:
            await self.resources.close()


def _reflected(raw, known):
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else json.dumps(raw, ensure_ascii=False)
    # Percent hex is case-insensitive. JSON parsing below decodes arbitrary JSON
    # Unicode escapes before applying the same established reflection filter.
    return (contains_secret(text.encode(), known) or contains_secret(unquote_plus(text).encode(), known)
            or any(value and re.search(re.escape(value.encode().hex()), text, re.IGNORECASE) for value in known))


def _not_json(value):
    raise ValueError("Invalid JSON constant")


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON member")
        result[key] = value
    return result


def _inspect(raw, known):
    if _reflected(raw, known):
        raise _Reject()
    try:
        raw.decode("utf-8")
        value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_not_json)
    except (ValueError, UnicodeError, RecursionError):
        raise _Reject() from None
    if _reflected(value, known):
        raise _Reject()
    return value


def _event(lines, known, scope):
    raw = b"\n".join(lines) + b"\n\n"
    if _reflected(raw, known):
        raise _Reject()
    raw.decode("utf-8")
    data, output = [], []
    for index, line in enumerate(lines):
        # SSE permits one initial UTF-8 BOM; it must not hide legacy endpoint events.
        field, _, value = (line.removeprefix(b"\xef\xbb\xbf") if index == 0 else line).partition(b":")
        value = value.removeprefix(b" ")
        if field == b"event" and value == b"endpoint":
            raise _Reject()
        if field == b"data":
            data.append(value)
        if field == b"id" and value:
            upstream_id = value.decode("ascii")
            if not _text(upstream_id):
                raise _Reject()
            line = b"id: " + _handle(scope, upstream_id, "event").encode()
        output.append(line)
    value = _inspect(b"\n".join(data), known) if data else None
    return b"\n".join(output) + b"\n\n", value


async def _events(response, watch, known, resources, scope):
    buffer, lines, size = bytearray(), [], 0
    iterator = response.aiter_raw().__aiter__()
    try:
        while True:
            ended = False
            try:
                chunk = await watch.wait(anext(iterator))
                buffer.extend(chunk)
            except StopAsyncIteration:
                ended = True
            while True:
                end = re.search(rb"[\r\n]", buffer)
                if not end:
                    break
                index = end.start()
                if buffer[index] == 13 and index + 1 == len(buffer) and not ended:
                    break  # CRLF may be split between transport chunks.
                width = 2 if buffer[index:index + 2] == b"\r\n" else 1
                line = bytes(buffer[:index])
                del buffer[:index + width]
                size += index + width
                if size > LIMIT:
                    raise _Reject()
                if line:
                    lines.append(line)
                else:
                    event, value = _event(lines, known, scope)
                    await watch.verify()
                    if resources.receipt is not None:
                        await asyncio.to_thread(resources.receipt.accept, value)
                    yield event
                    lines, size = [], 0
            if size + len(buffer) > LIMIT:
                raise _Reject()
            if ended:
                if buffer or lines:
                    raise _Reject()  # Do not forward a truncated event at EOF.
                return
    except asyncio.CancelledError:
        raise
    except Exception:
        # An established SSE response can only end safely; never emit raw upstream errors.
        return
    finally:
        await resources.close()


async def relay(request: Request, credential: dict) -> Response:
    """Relay one request; complete frames only, at most 120s, no reconnect/retry."""
    resources = None
    streaming = False
    try:
        if request.method not in ("POST", "GET", "DELETE"):
            raise _Reject(405)
        scope = (credential["grant_id"], credential["task_key"])
        if any(not _text(value, 200) for value in scope):
            raise _Reject(400)
        with _lock:
            if _active.get(scope[0], 0) >= CONCURRENT_PER_GRANT:
                raise _Reject(429)
            _active[scope[0]] = _active.get(scope[0], 0) + 1
        resources = _Resources(scope[0])
        watch = _Watch(request, credential["check"])
        await watch.verify(disconnect=False)
        headers = _headers(request, credential, scope)
        body = bytearray()
        incoming = request.stream().__aiter__()
        while True:
            try:
                chunk = await watch.wait(anext(incoming), disconnect=False)
            except StopAsyncIteration:
                break
            if len(body) + len(chunk) > LIMIT:
                raise _Reject(413)
            body.extend(chunk)
        if request.method == "POST":
            try:
                body.decode("utf-8")
                payload = json.loads(body, object_pairs_hook=_unique, parse_constant=_not_json)
            except (ValueError, UnicodeError, RecursionError):
                raise _Reject(400) from None
        elif body:
            raise _Reject(400)
        url, host, hostname, parsed = await watch.wait(asyncio.to_thread(_target, credential))
        known = list(credential["secrets"]) + [credential["url"], *credential["headers"].values()]
        for value in credential["headers"].values():
            if isinstance(value, str) and (match := re.fullmatch(r"(?i)(?:Bearer|Basic)\s+(.+)", value)):
                known.append(match[1])
        if parsed.path and parsed.path != "/":
            known.append(parsed.path)
        if parsed.query:
            known.append(parsed.query)
        if len(known) > 128 or any(not isinstance(value, str) or len(value) > 16384 for value in known):
            raise _Reject(400)
        if request.method == "POST" and credential.get("receipt"):
            if not isinstance(payload, dict):
                raise _Reject(400)
            if payload.get("method") == "tools/call":
                name = payload.get("params", {}).get("name") if isinstance(payload.get("params"), dict) else None
                if not isinstance(name, str) or _reflected(name.encode(), known):
                    raise _Reject(400)
                resources.receipt = await asyncio.to_thread(credential["receipt"], payload)
        headers["host"] = host
        # Preserve the same system/private CA trust as service_access, without
        # enabling proxy or HTTPX credential/environment discovery.
        trust = ssl.create_default_context()
        resources.client = httpx.AsyncClient(trust_env=False, follow_redirects=False, verify=trust,
            transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False, verify=trust),
            timeout=httpx.Timeout(10, read=LIFETIME))
        outbound = resources.client.build_request(request.method, url, headers=headers, content=bytes(body),
                                                  extensions={"sni_hostname": hostname})
        resources.response = await watch.wait(resources.client.send(outbound, stream=True, follow_redirects=False))
        upstream = resources.response
        if 300 <= upstream.status_code < 400:
            raise _Reject()  # Never follow or disclose Location, even within the origin.
        if upstream.status_code >= 400:
            # The stock SDK treats 404 as a reason to initialize/replay. A grant
            # relay must never convert an upstream failure into that authority.
            status = {401: 403, 404: 409}.get(upstream.status_code, upstream.status_code)
            raise _Reject(status if status <= 599 else 502)
        if upstream.headers.get("content-encoding", "identity").lower() != "identity":
            raise _Reject()
        response_headers = {}
        for name in ("mcp-protocol-version", "mcp-session-id"):
            values = upstream.headers.get_list(name)
            if len(values) > 1 or (values and not _text(values[0])):
                raise _Reject()
            if values:
                if _reflected(values[0].encode(), known):
                    raise _Reject()
                if name == "mcp-session-id":
                    response_headers[name] = _handle(scope, values[0])
                    known.append(values[0])
                else:
                    response_headers[name] = values[0]
        if request.method == "DELETE" and upstream.is_success:
            with _lock:
                for key in list(_sessions):
                    if key[:2] == scope:
                        del _sessions[key]
            response_headers.pop("mcp-session-id", None)
        types = upstream.headers.get_list("content-type")
        media = types[0].split(";", 1)[0].strip().lower() if len(types) == 1 else ""
        if upstream.status_code in (202, 204) or (request.method == "DELETE" and not media):
            # Consume even empty-response bodies under the same bounds; do not forward them.
            empty = bytearray()
            iterator = upstream.aiter_raw().__aiter__()
            while True:
                try:
                    chunk = await watch.wait(anext(iterator))
                    if len(empty) + len(chunk) > LIMIT:
                        raise _Reject()
                    empty.extend(chunk)
                except StopAsyncIteration:
                    break
                if len(empty) > LIMIT:
                    raise _Reject()
            if empty:
                raise _Reject()
            return Response(status_code=upstream.status_code, headers=response_headers)
        if media == "text/event-stream":
            response = _StreamResponse(_events(upstream, watch, known, resources, scope), resources, watch,
                status_code=upstream.status_code, headers=response_headers, media_type="text/event-stream")
            streaming = True
            return response
        if media != "application/json":
            raise _Reject()
        result = bytearray()
        iterator = upstream.aiter_raw().__aiter__()
        while True:
            try:
                chunk = await watch.wait(anext(iterator))
                if len(result) + len(chunk) > LIMIT:
                    raise _Reject()
                result.extend(chunk)
            except StopAsyncIteration:
                break
            if len(result) > LIMIT:
                raise _Reject()
        value = _inspect(bytes(result), known)
        if resources.receipt is not None:
            await asyncio.to_thread(resources.receipt.accept, value)
        return Response(bytes(result), status_code=upstream.status_code, headers=response_headers, media_type="application/json")
    except _Reject as exc:
        return _error(exc.status)
    except HTTPException:
        return _error(403)
    except Exception:
        return _error(502)
    finally:
        if resources is not None and not streaming:
            await resources.close()
