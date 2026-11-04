"""Synthetic transport boundaries; no DB, personal endpoint, or socket requests."""
import asyncio
import base64
import json
import logging
import ssl
from urllib.parse import quote, urlsplit

import httpx
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from server import vault_mcp_transport as transport


class Feed(httpx.AsyncByteStream):
    def __init__(self, chunks, idle=None):
        self.chunks, self.idle, self.closed = chunks, idle, False

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.idle is not None:
            await self.idle.wait()

    async def aclose(self):
        self.closed = True


def test_pinned_target_retains_tls_identity_and_drops_client_credentials(monkeypatch):
    calls = []
    monkeypatch.setattr(transport.broker, "origin", lambda value, **kw: __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(value))
    monkeypatch.setattr(transport.broker, "resolve", lambda parsed: "192.168.42.7")
    real_client = httpx.AsyncClient
    def client(**kwargs):
        assert kwargs["trust_env"] is False
        assert kwargs["follow_redirects"] is False
        async def upstream(request):
            calls.append(request)
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=Feed([b'{"jsonrpc":"2.0","result":{"tools":[]},"id":1}']))
        kwargs["transport"] = httpx.MockTransport(upstream)
        return real_client(**kwargs)
    monkeypatch.setattr(transport.httpx, "AsyncClient", client)
    async def run():
        done = False
        async def receive():
            nonlocal done
            if not done:
                done = True
                return {"type": "http.request", "body": b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', "more_body": False}
            await asyncio.Event().wait()
        request = Request({"type": "http", "method": "POST", "path": "/relay", "headers": [
            (b"content-type", b"application/json"), (b"authorization", b"Bearer client-only"),
            (b"cookie", b"personal=yes"), (b"x-forwarded-host", b"evil.invalid")], "query_string": b""}, receive)
        async def check():
            pass
        response = await transport.relay(request, dict(url="https://synthetic.invalid:8443/private-cap", headers={"Authorization": "Bearer server-only"},
            secrets=["server-only"], grant_id="grant-a", task_key="task-a", allow_plaintext=False, check=check))
        assert response.status_code == 200
        assert json.loads(response.body)["result"] == {"tools": []}
    asyncio.run(run())
    assert len(calls) == 1
    assert calls[0].url.host == "192.168.42.7"
    assert calls[0].headers["host"] == "synthetic.invalid:8443"
    assert calls[0].extensions["sni_hostname"] == "synthetic.invalid"
    assert calls[0].headers["authorization"] == "Bearer server-only"
    assert "cookie" not in calls[0].headers and "x-forwarded-host" not in calls[0].headers



class Harness:
    def __init__(self, monkeypatch):
        self.calls, self.options, self.dns, self.feeds = [], [], [], []
        self.handler = lambda _: self.response({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
        monkeypatch.setattr(transport.broker, "origin", self.origin)
        monkeypatch.setattr(transport.broker, "resolve", self.resolve)
        self.real_client = httpx.AsyncClient
        monkeypatch.setattr(transport.httpx, "AsyncClient", self.client)
        monkeypatch.setattr(transport.httpx, "AsyncHTTPTransport", self.network_transport)
        transport._sessions.clear()
        transport._active.clear()
        transport._forgotten.clear()

    def origin(self, value, **kwargs):
        self.origin_call = (value, kwargs)
        return urlsplit(value)

    def resolve(self, parsed):
        self.dns.append(parsed)
        return "192.168.42." + str(len(self.dns))

    def network_transport(self, **kwargs):
        self.options.append(kwargs)
        # No socket transport is constructed in these tests.
        return httpx.MockTransport(self.upstream)

    def client(self, **kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return self.real_client(**kwargs)

    async def upstream(self, request):
        self.calls.append(request)
        value = self.handler(request)
        return await value if hasattr(value, "__await__") else value

    def response(self, value=None, *, chunks=None, media="application/json", status=200, headers=None, idle=None):
        if chunks is None:
            chunks = [json.dumps(value).encode()]
        feed = Feed(chunks, idle)
        self.feeds.append(feed)
        return httpx.Response(status, headers={"content-type": media, **(headers or {})}, stream=feed)

    def credential(self, **changes):
        async def check():
            pass
        return dict(url="https://synthetic.invalid:8443/private-cap", headers={"Authorization": "Bearer server-only"},
            secrets=["server-only"], grant_id="grant-a", task_key="task-a", allow_plaintext=False, check=check) | changes

    def request(self, method="POST", body=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', headers=(), disconnected=None):
        received = False
        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": body if method == "POST" else b"", "more_body": False}
            if disconnected is not None and disconnected.is_set():
                return {"type": "http.disconnect"}
            await asyncio.Event().wait()
        return Request({"type": "http", "method": method, "path": "/relay", "headers": [
            (b"content-type", b"application/json"), *headers], "query_string": b"", "asgi": {"spec_version": "2.4"}}, receive)

    async def relay(self, **changes):
        request = changes.pop("request", None) or self.request()
        return await transport.relay(request, self.credential(**changes))


@pytest.fixture
def h(monkeypatch):
    harness = Harness(monkeypatch)
    yield harness
    assert transport._active == {}


async def content(response):
    if hasattr(response, "body_iterator"):
        return b"".join([chunk async for chunk in response.body_iterator])
    return response.body


def test_every_request_rechecks_origin_and_dns_without_retry(h):
    async def run():
        for _ in range(2):
            assert (await h.relay()).status_code == 200
    asyncio.run(run())
    assert [r.url.host for r in h.calls] == ["192.168.42.1", "192.168.42.2"]
    assert h.origin_call == ("https://synthetic.invalid:8443", {"allow_http": False})
    assert len(h.options) == 2
    assert all(option["retries"] == 0 and option["trust_env"] is False
               and isinstance(option["verify"], ssl.SSLContext) and option["verify"].check_hostname for option in h.options)
    assert all(feed.closed for feed in h.feeds)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_is_rejected_without_followup_or_private_headers(h, status):
    h.handler = lambda _: h.response(chunks=[], status=status, headers={"Location": "https://foreign.invalid/secret-path", "set-cookie": "secret", "www-authenticate": "private-cap"})
    response = asyncio.run(h.relay())
    assert response.status_code == 502 and len(h.calls) == 1
    assert not any(key in response.headers for key in ("location", "set-cookie", "www-authenticate"))
    assert b"secret-path" not in response.body


@pytest.mark.parametrize("headers", [
    {"Host": "elsewhere.invalid"}, {"Authorization": "Bearer x\r\nHost: evil.invalid"},
    {"X-Token": "x", "x-token": "y"}, {"Transfer-Encoding": "chunked"},
])
def test_credential_header_injection_fails_before_outbound(h, headers):
    response = asyncio.run(h.relay(headers=headers))
    assert response.status_code == 400 and not h.calls


def test_duplicate_or_injected_client_protocol_headers_are_rejected(h):
    async def run():
        for headers in ([(b"mcp-protocol-version", b"2025-03-26"), (b"mcp-protocol-version", b"2025-11-25")],
                        [(b"last-event-id", b"x\r\nAuthorization: stolen")]):
            response = await h.relay(request=h.request(headers=headers))
            assert response.status_code == 400
    asyncio.run(run())
    assert not h.calls


@pytest.mark.parametrize("encoding", ["literal", "base64", "base64url", "hex", "upperhex", "url", "lowerurl", "escaped"])
def test_json_reflection_forms_never_leave_api(h, encoding):
    secret = "S3cret/?+>"
    value = {"literal": secret, "base64": base64.b64encode(secret.encode()).decode().rstrip("="),
             "base64url": base64.urlsafe_b64encode(secret.encode()).decode().rstrip("="),
             "hex": secret.encode().hex(), "upperhex": secret.encode().hex().upper(),
             "url": quote(secret, safe=""), "lowerurl": quote(secret, safe="").replace("%2F", "%2f").replace("%3E", "%3e")}
    if encoding == "escaped":
        raw = b'{"result":"' + "".join("\\u%04x" % ord(c) for c in secret).encode() + b'"}'
    else:
        raw = json.dumps({"result": value[encoding]}).encode()
    h.handler = lambda _: h.response(chunks=[raw[:7], raw[7:]])
    response = asyncio.run(h.relay(secrets=[secret]))
    assert response.status_code == 502
    assert secret.encode() not in response.body and raw != response.body


def test_sse_buffers_split_secret_event_and_rejects_it_before_any_yield(h):
    h.handler = lambda _: h.response(media="text/event-stream", chunks=[
        b'data: {"result":"safe"}\r\n\r\n', b'data: {"result":"server-', b'only"}\n\n'])
    async def run():
        response = await h.relay()
        assert await content(response) == b'data: {"result":"safe"}\n\n'
    asyncio.run(run())
    assert h.feeds[0].closed


@pytest.mark.parametrize("scheme", ["Bearer", "Basic"])
def test_stored_authorization_token_is_private_without_explicit_secret_list(h, scheme):
    h.handler = lambda _: h.response({"result": "server-only"})
    response = asyncio.run(h.relay(secrets=[], headers={"Authorization": scheme + " server-only"}))
    assert response.status_code == 502 and b"server-only" not in response.body


@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_legacy_endpoint_event_is_rejected_explicitly(h, prefix):
    h.handler = lambda _: h.response(media="text/event-stream", chunks=[prefix + b"event: endpoint\ndata: \"/private-service/session\"\n\n"])
    async def run():
        assert await content(await h.relay(request=h.request(method="GET"))) == b""
    asyncio.run(run())


@pytest.mark.parametrize("separator", [b"\n", b"\r\n", b"\r"])
def test_valid_sse_survives_split_line_endings(h, separator):
    raw = separator.join([b"event: message", b'data: {"result":{"tools":[]}}', b"", b""])
    h.handler = lambda _: h.response(media="text/event-stream", chunks=[raw[i:i+1] for i in range(len(raw))])
    async def run():
        response = await h.relay()
        assert await content(response) == b'event: message\ndata: {"result":{"tools":[]}}\n\n'
    asyncio.run(run())


@pytest.mark.parametrize("which", ["request", "json", "sse"])
def test_payload_limit_is_enforced(h, which, monkeypatch):
    monkeypatch.setattr(transport, "LIMIT", 64)
    if which == "request":
        response = asyncio.run(h.relay(request=h.request(body=b'"' + b"a" * 65 + b'"')))
        assert response.status_code == 413 and not h.calls
    elif which == "json":
        h.handler = lambda _: h.response(chunks=[b'{"result":"' + b"a" * 65 + b'"}'])
        assert asyncio.run(h.relay()).status_code == 502
    else:
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[b"data: " + b"a" * 65])
        async def run():
            assert await content(await h.relay()) == b""
        asyncio.run(run())


@pytest.mark.parametrize("stop", ["revoke", "disconnect", "lifetime", "cancel"])
def test_idle_stream_stops_and_closes_upstream_within_guard_interval(h, monkeypatch, stop):
    monkeypatch.setattr(transport, "POLL", .01)
    if stop == "lifetime":
        monkeypatch.setattr(transport, "LIFETIME", .04)
    async def run():
        idle, revoked, disconnected = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def check():
            if revoked.is_set():
                raise HTTPException(409, "private secret exception")
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[], idle=idle)
        response = await h.relay(check=check, request=h.request(disconnected=disconnected))
        pending = asyncio.create_task(content(response))
        await asyncio.sleep(.02)
        if stop == "revoke":
            revoked.set()
        elif stop == "disconnect":
            disconnected.set()
        elif stop == "cancel":
            pending.cancel()
        if stop == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(pending, .2)
        else:
            assert await asyncio.wait_for(pending, .2) == b""
        assert h.feeds[0].closed
    asyncio.run(run())


def test_session_ids_are_opaque_and_cannot_cross_task_or_grant(h):
    h.handler = lambda _: h.response({"result": {}}, headers={"mcp-session-id": "upstream-only-cap", "set-cookie": "private", "x-secret": "hidden"})
    async def run():
        first = await h.relay()
        handle = first.headers["mcp-session-id"]
        assert handle != "upstream-only-cap" and "set-cookie" not in first.headers and "x-secret" not in first.headers
        for changed in ({"task_key": "task-b"}, {"grant_id": "grant-b"}):
            response = await h.relay(request=h.request(headers=[(b"mcp-session-id", handle.encode())]), **changed)
            assert response.status_code == 409
        assert len(h.calls) == 1
        allowed = await h.relay(request=h.request(headers=[(b"mcp-session-id", handle.encode())]))
        assert allowed.headers["mcp-session-id"] == handle
        assert h.calls[-1].headers["mcp-session-id"] == "upstream-only-cap"
        await h.relay(request=h.request(method="DELETE", headers=[(b"mcp-session-id", handle.encode())]))
        denied = await h.relay(request=h.request(headers=[(b"mcp-session-id", handle.encode())]))
        assert denied.status_code == 409
    asyncio.run(run())


def test_resume_ids_are_opaque_and_scoped_separately_from_sessions(h):
    h.handler = lambda _: h.response(media="text/event-stream", chunks=[b'id: private-resume\ndata: {"result":1}\n\n'])
    async def run():
        first = await h.relay()
        frame = await content(first)
        handle = frame.split(b"\n", 1)[0].split(b": ", 1)[1]
        assert b"private-resume" not in frame
        for header, changed in ((b"last-event-id", {"task_key": "task-b"}), (b"mcp-session-id", {})):
            denied = await h.relay(request=h.request(method="GET", headers=[(header, handle)]), **changed)
            assert denied.status_code == 409
        accepted = await h.relay(request=h.request(method="GET", headers=[(b"last-event-id", handle)]))
        await content(accepted)
        assert h.calls[-1].headers["last-event-id"] == "private-resume"
    asyncio.run(run())


def test_revoke_or_dns_failure_before_connect_has_no_outbound_or_private_error(h):
    async def run():
        async def denied():
            raise HTTPException(409, "https://private.invalid/private-cap")
        response = await h.relay(check=denied)
        assert response.status_code == 409 and b"private-cap" not in response.body
    asyncio.run(run())
    h.resolve = lambda _: (_ for _ in ()).throw(ValueError("private DNS exception"))
    # The resolver is a bound mock patched at fixture creation.
    transport.broker.resolve = h.resolve
    response = asyncio.run(h.relay())
    assert response.status_code == 502 and not h.calls
    assert b"DNS" not in response.body


def test_private_io_logs_are_suppressed_without_muting_unrelated_httpx(h, caplog):
    caplog.set_level(logging.DEBUG)
    def handler(_):
        logging.getLogger("httpcore.http11").debug("private upstream headers server-only")
        return h.response({"result": "ok"})
    h.handler = handler
    asyncio.run(h.relay())
    logging.getLogger("httpx").info("unrelated visible")
    assert "server-only" not in caplog.text and "private-cap" not in caplog.text
    assert "unrelated visible" in caplog.text


def test_four_active_requests_per_grant_and_session_memory_bounds(h, monkeypatch):
    monkeypatch.setattr(transport, "SESSION_LIMIT", 2)
    h.handler = lambda _: h.response({"result": "ok"}, headers={"mcp-session-id": str(len(h.calls))})
    async def run():
        assert (await h.relay()).status_code == 200
        assert (await h.relay()).status_code == 200
        assert (await h.relay()).status_code == 429
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[], idle=asyncio.Event())
        open_streams = [await h.relay() for _ in range(4)]
        assert (await h.relay()).status_code == 429
        for response in open_streams:
            await response.resources.close()
    asyncio.run(run())
    assert len(transport._sessions) == 2


def test_upstream_404_cannot_trigger_sdk_session_reinitialize_replay(h):
    h.handler = lambda _: h.response({"private": "error"}, status=404)
    response = asyncio.run(h.relay())
    assert response.status_code == 409 and len(h.calls) == 1


@pytest.mark.parametrize("secret", ['quote"slash\\token', "unicode-🔑-token"])
def test_json_escaped_credentials_are_blocked_without_overescaping_the_scan(h, secret):
    h.handler = lambda _: h.response({"result": secret})
    assert asyncio.run(h.relay(secrets=[secret])).status_code == 502


def test_real_httpx_tls_uses_pinned_ip_original_host_sni_and_private_ca(monkeypatch, tmp_path):
    """Only an ephemeral test-owned loopback TLS server; .invalid never resolves."""
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic.invalid")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("synthetic.invalid")]), critical=False)
        .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "own-test-ca.pem", tmp_path / "own-test-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key_path.chmod(0o600)
    server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_tls.load_cert_chain(cert_path, key_path)
    names, requests = [], []
    server_tls.set_servername_callback(lambda sock, name, context: names.append(name))
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setattr(transport.broker, "origin", lambda value, **kw: urlsplit(value))
    monkeypatch.setattr(transport.broker, "resolve", lambda parsed: "127.0.0.1")
    async def run():
        async def handler(reader, writer):
            try:
                requests.append(await reader.readuntil(b"\r\n\r\n"))
                body = b'{"jsonrpc":"2.0","id":1,"result":{"tools":[]}}'
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                             + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
        server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=server_tls)
        port = server.sockets[0].getsockname()[1]
        try:
            async def check():
                pass
            body_sent = False
            async def receive():
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}', "more_body": False}
                await asyncio.Event().wait()
            request = Request({"type": "http", "method": "POST", "path": "/relay", "headers": [(b"content-type", b"application/json")]}, receive)
            response = await transport.relay(request, dict(url=f"https://synthetic.invalid:{port}/private-cap", headers={},
                secrets=[], grant_id="tls-test", task_key="tls-task", allow_plaintext=False, check=check))
            assert response.status_code == 200
            assert json.loads(response.body)["result"] == {"tools": []}
            assert names == ["synthetic.invalid"]
            assert f"host: synthetic.invalid:{port}\r\n".encode() in requests[0].lower()
        finally:
            server.close()
            await server.wait_closed()
    asyncio.run(run())
    assert transport._active == {}


def test_downstream_send_failure_before_iteration_closes_upstream(h):
    from starlette.requests import ClientDisconnect
    async def run():
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[], idle=asyncio.Event())
        request = h.request()
        response = await h.relay(request=request)
        async def send(message):
            raise OSError("synthetic disconnected socket")
        with pytest.raises(ClientDisconnect):
            await response(request.scope, request.receive, send)
        assert h.feeds[0].closed
    asyncio.run(run())


def test_cancel_during_upstream_headers_cancels_io_and_releases_slot(h):
    async def run():
        entered, exited = asyncio.Event(), asyncio.Event()
        async def handler(_):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                exited.set()
        h.handler = handler
        pending = asyncio.create_task(h.relay())
        await asyncio.wait_for(entered.wait(), .2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert exited.is_set()
    asyncio.run(run())


def test_event_cache_is_bounded_and_old_resume_handles_fail_closed(h):
    h.handler = lambda _: h.response(media="text/event-stream", chunks=[
        f'id: upstream-{i}\ndata: {{"result":{i}}}\n\n'.encode() for i in range(140)])
    async def run():
        frames = await content(await h.relay())
        identifiers = [line[4:] for line in frames.split(b"\n") if line.startswith(b"id: ")]
        assert len(identifiers) == 140 and len(transport._sessions) == 128
        denied = await h.relay(request=h.request(method="GET", headers=[(b"last-event-id", identifiers[0])]))
        assert denied.status_code == 409 and len(h.calls) == 1
    asyncio.run(run())


def test_duplicate_json_keys_cannot_hide_escaped_credential_reflection(h):
    encoded = b"".join(("\\u%04x" % ord(c)).encode() for c in "server-only")
    h.handler = lambda _: h.response(chunks=[b'{"result":"' + encoded + b'","result":"safe"}'])
    assert asyncio.run(h.relay()).status_code == 502


@pytest.mark.parametrize("stop", ["lifetime", "revoke"])
def test_backpressured_downstream_still_has_deadline_and_revoke_checks(h, monkeypatch, stop):
    monkeypatch.setattr(transport, "POLL", .01)
    monkeypatch.setattr(transport, "LIFETIME", .06)
    async def run():
        revoked, blocked = asyncio.Event(), asyncio.Event()
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[b'data: {"result":"safe"}\n\n'], idle=asyncio.Event())
        async def check():
            if revoked.is_set():
                raise HTTPException(409, "safe test revoke")
        request = h.request()
        response = await h.relay(check=check, request=request)
        async def send(message):
            if message["type"] == "http.response.body":
                blocked.set()
                await asyncio.Event().wait()
        pending = asyncio.create_task(response(request.scope, request.receive, send))
        await blocked.wait()
        if stop == "revoke":
            revoked.set()
        # Waiting here must finish due to the transport guard, not test cancellation.
        done, _ = await asyncio.wait({pending}, timeout=.2)
        if pending not in done:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        assert pending in done
        await pending
        assert h.feeds[0].closed
    asyncio.run(run())


def test_mixed_case_hex_reflection_is_also_rejected(h):
    encoded = "".join(c.upper() if i % 3 == 0 else c for i, c in enumerate("server-only".encode().hex()))
    h.handler = lambda _: h.response({"result": encoded})
    assert asyncio.run(h.relay()).status_code == 502


@pytest.mark.parametrize("raw", [b'{"result":NaN}', b'{"result":Infinity}', '{"result":"ok"}'.encode("utf-16")])
def test_non_utf8_or_non_json_numbers_are_rejected(h, raw):
    h.handler = lambda _: h.response(chunks=[raw])
    assert asyncio.run(h.relay()).status_code == 502


def test_upstream_session_capability_is_not_exposed_in_json_body(h):
    h.handler = lambda _: h.response({"result": "private-upstream-session"}, headers={"mcp-session-id": "private-upstream-session"})
    assert asyncio.run(h.relay()).status_code == 502


def test_forget_erases_only_its_grant_and_cannot_be_resurrected_by_open_stream(h):
    h.handler = lambda _: h.response({"result": {}}, headers={"mcp-session-id": "safe-session-capability"})
    async def run():
        first = await h.relay()
        second = await h.relay(grant_id="grant-b")
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[b'id: resume-after-revoke\ndata: {"result":1}\n\n'])
        opened = await h.relay()
        count = dict(transport._active)
        transport.forget("grant-a")
        assert transport._active == count
        assert await content(opened) == b""
        assert not any(key[0] == "grant-a" for key in transport._sessions)
        denied = await h.relay(request=h.request(headers=[(b"mcp-session-id", first.headers["mcp-session-id"].encode())]))
        assert denied.status_code == 409
        h.handler = lambda _: h.response({"result": {}})
        allowed = await h.relay(grant_id="grant-b", request=h.request(headers=[(b"mcp-session-id", second.headers["mcp-session-id"].encode())]))
        assert allowed.status_code == 200 and h.calls[-1].headers["mcp-session-id"] == "safe-session-capability"
    asyncio.run(run())


@pytest.mark.parametrize("value", ["server-only", base64.b64encode(b"server-only").decode(), "server-only".encode().hex()])
def test_reflected_credential_in_session_header_is_rejected_before_storage(h, value):
    h.handler = lambda _: h.response({"result": {}}, headers={"mcp-session-id": value})
    assert asyncio.run(h.relay()).status_code == 502
    assert transport._sessions == {}


def test_resource_cleanup_survives_asgi_cancellation_scope(h, monkeypatch):
    import anyio
    async def run():
        h.handler = lambda _: h.response(media="text/event-stream", chunks=[], idle=asyncio.Event())
        response = await h.relay()
        original_close = h.feeds[0].aclose
        async def yielding_close():
            await asyncio.sleep(0)
            await original_close()
        monkeypatch.setattr(h.feeds[0], "aclose", yielding_close)
        with anyio.CancelScope() as scope:
            scope.cancel()
            await response.resources.close()
        assert h.feeds[0].closed
    asyncio.run(run())


def test_finished_snapshot_does_not_evict_concurrently_created_live_task():
    grant='synthetic-retirement-race'
    old=transport._handle((grant,'old-task'),'old-upstream')
    candidates=transport.task_keys(grant)
    new=transport._handle((grant,'new-task'),'new-upstream')
    transport.forget_tasks(grant,candidates)
    with pytest.raises(transport._Reject):transport._session((grant,'old-task'),old)
    assert transport._session((grant,'new-task'),new)=='new-upstream'
    transport.forget(grant)


@pytest.mark.parametrize('allowed', [True, False])
def test_slow_authority_check_finishes_before_any_request_is_forwarded(h, monkeypatch, allowed):
    monkeypatch.setattr(transport, 'POLL', .01)
    async def run():
        confirmed = False
        async def check():
            nonlocal confirmed
            if not confirmed:
                assert not h.calls
                await asyncio.sleep(.03)
                if not allowed:raise HTTPException(409, 'revoked')
                confirmed = True
        response = await h.relay(check=check)
        assert response.status_code == (200 if allowed else 409)
        assert len(h.calls) == (1 if allowed else 0)
    asyncio.run(run())


def test_stalled_authority_check_times_out_without_outbound_request(h, monkeypatch):
    monkeypatch.setattr(transport, 'CHECK_TIMEOUT', .03, raising=False)
    async def run():
        async def check():await asyncio.Event().wait()
        response = await h.relay(check=check)
        assert response.status_code == 504 and not h.calls
    asyncio.run(run())
