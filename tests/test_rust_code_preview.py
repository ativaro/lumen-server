"""Native restricted previews: one-time tickets, private window origins, CSP and live revocation."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
from urllib.parse import urlsplit

import httpx
import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect
from websockets.sync.server import serve

from database import connection
from test_auth import account
from test_rust_api import auth

pytestmark = pytest.mark.usefixtures("isolated_database")
HEAD = "a" * 40
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self' wss://{}; object-src 'none'; frame-src 'none'; frame-ancestors 'none'; "
       "base-uri 'self'; form-action 'self'")


@contextmanager
def echo_server():
    seen = []

    def echo(connection):
        seen.append(connection.request)
        connection.send("server-ready")
        for message in connection:
            connection.send(message)
    with serve(echo, "127.0.0.1", 0, subprotocols=["lumen-preview"], max_size=None) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.socket.getsockname()[1], seen
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture
def runner(monkeypatch):
    """A synthetic private runtime: records what Lumen forwards and serves fixed preview content."""
    calls = []
    with echo_server() as (echo_port, seen):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_one(self):
                size = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(size) if size else b""
                if self.headers.get("transfer-encoding") == "chunked":
                    while (length := int(self.rfile.readline().strip() or b"0", 16)):
                        body += self.rfile.read(length)
                        self.rfile.readline()
                    self.rfile.readline()
                calls.append(dict(method=self.command, path=self.path, headers={k.lower(): v for k, v in self.headers.items()}, body=body))
                if self.path.endswith("/preview-socket"):
                    payload = json.dumps({"port": echo_port}).encode()
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                else:
                    payload = b"<h1>Private preview</h1>" + body
                    self.send_response(200)
                    self.send_header("content-type", "text/html")
                    self.send_header("set-cookie", "app=yes; Domain=testserver; Path=/")
                    self.send_header("set-cookie", "lumen_session=never")
                    self.send_header("x-frame-options", "SAMEORIGIN")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_HEAD = do_PUT = handle_one

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setenv("LUMEN_CODE_RUNTIME_URL", f"http://127.0.0.1:{server.server_port}")
        monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", "t" * 40)
        monkeypatch.setenv("LUMEN_CODE_PREVIEW_ORIGIN", "https://preview.testserver")
        try:
            yield calls, seen
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def prepare(rust_server, server=False):
    client, user = account()
    entry = client.post("/api/code-library", json=dict(kind="code", title="Synthetic preview")).json()
    with connection() as db:
        db.execute("INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)", (entry["id"], user["id"], HEAD))
    response = rust_server.post("/api/code-library/" + entry["id"] + "/runtime/preview", headers=auth(client), json={"server": server})
    assert response.status_code == 200, response.text
    url = response.json()["url"]
    host = urlsplit(url).netloc
    browser = httpx.Client(base_url=str(rust_server.base_url), headers={"Host": host}, timeout=5)
    launched = browser.get(urlsplit(url).path, follow_redirects=False)
    assert launched.status_code == 303, launched.text
    cookie = launched.headers["set-cookie"]
    assert cookie.startswith("__Host-lumen_preview=") and "HttpOnly" in cookie and "Secure" in cookie
    assert "SameSite=strict" in cookie and "Path=/" in cookie and "Domain" not in cookie
    assert launched.headers["location"] == "/" and launched.headers["referrer-policy"] == "no-referrer"
    assert browser.get(urlsplit(url).path, follow_redirects=False).status_code == 410
    return client, user, entry, host, browser, cookie.split(";")[0].split("=", 1)[1]


def test_preview_window_ticket_csp_cookies_and_revocation(runner, rust_server):
    calls, _ = runner
    client, user, entry, host, browser, cookie = prepare(rust_server)
    assert browser.get("/").status_code == 403
    preview = {"Cookie": "__Host-lumen_preview=" + cookie + "; lumen_session=never-forward-this; app=kept"}
    result = browser.get("/", headers=preview)
    assert result.status_code == 200 and "Private preview" in result.text
    forwarded = calls[-1]
    assert forwarded["path"] == "/projects/" + str(user["id"]) + "/" + entry["id"] + "/preview/"
    assert forwarded["headers"]["authorization"] == "Bearer " + "t" * 40
    assert forwarded["headers"]["x-lumen-preview-host"] == host
    assert forwarded["headers"]["cookie"] == "app=kept"
    assert result.headers["content-security-policy"] == CSP.format(host)
    assert result.headers["cache-control"] == "no-store" and result.headers["x-content-type-options"] == "nosniff"
    assert "x-frame-options" not in result.headers
    assert result.headers.get_list("set-cookie") == ["app=yes; Path=/; SameSite=Strict; Secure"]
    assert browser.get("/@vite/client?x=1", headers=preview).status_code == 200
    assert calls[-1]["path"].endswith("/preview/@vite/client?x=1")
    assert browser.post("/api/action", headers={**preview, "Origin": "https://testserver"}).status_code == 403
    posted = browser.post("/api/action", headers={**preview, "Origin": "https://" + host}, content=b"payload")
    assert posted.status_code == 200 and posted.content.endswith(b"payload")
    other = rust_server.post("/api/code-library/" + entry["id"] + "/runtime/preview", headers=auth(client), json={}).json()["url"]
    window = httpx.Client(base_url=str(rust_server.base_url), headers={"Host": urlsplit(other).netloc})
    assert window.get("/", headers=preview).status_code == 403
    assert rust_server.post("/api/code-library/" + entry["id"] + "/runtime/preview", headers=auth(client), json={"extra": 1}).status_code == 422
    stranger, _ = account()
    assert rust_server.post("/api/code-library/" + entry["id"] + "/runtime/preview", headers=auth(stranger), json={}).status_code == 404
    client.post("/api/auth/logout").raise_for_status()
    denied = browser.get("/", headers=preview)
    assert denied.status_code == 403 and denied.json()["detail"].startswith("Diese Vorschau ist abgelaufen")


@pytest.fixture
def account_host_preview(monkeypatch):
    monkeypatch.setenv("LUMEN_CODE_PREVIEW_ORIGIN", "https://testserver:19443")


def test_preview_origin_must_be_separate(runner, account_host_preview, rust_server):
    client, _ = account()
    entry = client.post("/api/code-library", json=dict(kind="code", title="Same host")).json()
    response = rust_server.post("/api/code-library/" + entry["id"] + "/runtime/preview", headers=auth(client), json={})
    assert response.status_code == 409 and "eigene HTTPS-Adresse" in response.json()["detail"]


def socket_to(rust_server, host, path, headers, **kwargs):
    raw = socket.create_connection((rust_server.base_url.host, rust_server.base_url.port))
    return connect("ws://" + host + path, sock=raw, open_timeout=5, additional_headers=headers, **kwargs)


def test_preview_socket_echo_and_session_revocation(runner, rust_server):
    calls, seen = runner
    client, user, entry, host, browser, cookie = prepare(rust_server, server=True)
    headers = {"Cookie": "__Host-lumen_preview=" + cookie + "; lumen_session=private; application=kept", "Authorization": "Bearer private"}
    with socket_to(rust_server, host, "/hmr?revision=2", headers, origin="https://" + host, subprotocols=["lumen-preview"]) as ws:
        assert ws.subprotocol == "lumen-preview"
        assert ws.recv(timeout=5) == "server-ready"
        ws.send("changed")
        assert ws.recv(timeout=5) == "changed"
        ws.send(b"\0binary")
        assert ws.recv(timeout=5) == b"\0binary"
        assert seen[0].path == "/hmr?revision=2"
        assert seen[0].headers["Host"] == host and seen[0].headers["Origin"] == "https://" + host
        assert seen[0].headers["Cookie"] == "application=kept" and "Authorization" not in seen[0].headers
        target = [c for c in calls if c["path"].endswith("/preview-socket")]
        assert [c["path"] for c in target] == ["/projects/" + str(user["id"]) + "/" + entry["id"] + "/preview-socket"]
        assert target[0]["headers"]["x-lumen-code-head"] == HEAD
        client.post("/api/auth/logout").raise_for_status()
        with pytest.raises(ConnectionClosed) as closed:
            ws.recv(timeout=5)
        assert closed.value.rcvd.code == 1008


@pytest.mark.parametrize("case", ["missing-cookie", "wrong-origin", "missing-origin", "account-host", "static"])
def test_preview_socket_rejects_before_connecting(runner, rust_server, case):
    calls, _ = runner
    client, user, entry, host, browser, cookie = prepare(rust_server, server=case != "static")
    headers = {"Cookie": "__Host-lumen_preview=" + cookie}
    origin = "https://" + host
    if case == "missing-cookie":
        headers = {}
    if case == "wrong-origin":
        origin = "https://foreign.test"
    if case == "missing-origin":
        origin = None
    if case == "account-host":
        host = "testserver"
    with pytest.raises(InvalidStatus):
        with socket_to(rust_server, host, "/hmr", headers, origin=origin):
            pytest.fail("Unapproved WebSocket was accepted")
    assert not [c for c in calls if c["path"].endswith("/preview-socket")]


def test_preview_socket_rejects_oversize(runner, rust_server):
    client, user, entry, host, browser, cookie = prepare(rust_server, server=True)
    headers = {"Cookie": "__Host-lumen_preview=" + cookie}
    with socket_to(rust_server, host, "/", headers, origin="https://" + host, compression=None, subprotocols=["lumen-preview"]) as ws:
        assert ws.recv(timeout=5) == "server-ready"
        with pytest.raises(ConnectionClosed) as closed:
            ws.send("x" * (1024 * 1024 + 1))
            ws.recv(timeout=5)
        assert closed.value.rcvd.code == 1009


def test_bridge_preview_for_paired_code_devices(runner, rust_server):
    calls, _ = runner
    client, user = account()
    paired = client.post("/api/devices", json={"name": "Synthetic native Code", "capabilities": ["tasks", "artifacts"]}).json()
    grant = "/api/devices/" + paired["id"] + "/data-access"
    assert client.put(grant, json={"areas": ["code", "tasks", "artifacts"], "revision": client.get(grant).json()["revision"]}).status_code == 200
    entry = client.post("/api/code-library", json=dict(kind="code", title="Bridge preview")).json()
    base = "/bridge/code-library/" + entry["id"] + "/preview/"
    native = {"Authorization": "Bearer " + paired["token"]}
    missing = rust_server.get(base, headers=native)
    assert missing.status_code == 409 and missing.json()["detail"] == "Bitte zuerst einen Projektordner anlegen oder importieren."
    with connection() as db:
        db.execute("INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES(%s,%s,%s)", (entry["id"], user["id"], HEAD))
    response = rust_server.get(base + "src/main.js?v=1", headers={**native, "X-Lumen-App-Cookie": "app=1"})
    assert response.status_code == 200 and response.text == "<h1>Private preview</h1>"
    assert "x-frame-options" not in response.headers and response.headers["cache-control"] == "no-store"
    assert response.headers.get_list("set-cookie") == ["app=yes; Domain=testserver; Path=/", "lumen_session=never"]
    assert calls[-1]["path"] == "/projects/" + str(user["id"]) + "/" + entry["id"] + "/preview/src/main.js?v=1"
    assert calls[-1]["headers"]["x-lumen-code-head"] == HEAD and calls[-1]["headers"]["cookie"] == "app=1"
    posted = rust_server.put(base + "data", headers=native, content=b"saved")
    rust_server.cookies.clear()  # the shared test client must not keep the app's cookies
    assert posted.status_code == 200 and calls[-1]["body"] == b"saved"
    assert rust_server.get(base, headers=auth(client)).status_code == 401
    session = rust_server.get(base, headers={**native, "Cookie": "lumen_session=x"})
    assert session.status_code == 403 and session.json()["detail"] == "Die Vorschau benötigt einen eigenen Browserbereich."
    assert rust_server.get("/bridge/code-library/not-a-uuid/preview/", headers=native).status_code == 422
    assert client.put(grant, json={"areas": ["code", "tasks"], "revision": client.get(grant).json()["revision"]}).status_code == 200
    denied = rust_server.get(base, headers=native)
    assert denied.status_code == 403 and denied.json()["detail"] == "Die Coding-Lesefreigabe oder Sitzung ist nicht mehr gültig."


def test_a_path_cannot_leave_its_project(runner, rust_server):
    """The address parser folds `..` away, so a decoded path never reaches the runner with one."""
    calls, _ = runner
    client, user, entry, host, browser, cookie = prepare(rust_server)
    preview = {"Cookie": "__Host-lumen_preview=" + cookie}
    root = "/projects/" + str(user["id"]) + "/" + entry["id"] + "/"
    for path in ["/..%2ffile?path=secret", "/%2e%2e%2ffile", "/a%2f..%2f..%2f..%2f..%2fssh-targets"]:
        browser.get(path, headers=preview)
    rust_server.get("/api/code-library/" + entry["id"] + "/runtime/tree%2F..%2F..%2F..%2Fother", headers=auth(client))
    left = [c["path"] for c in calls if c["path"] != "/refused" and not c["path"].startswith((root + "preview/", root + "tree/"))]
    assert not left, left
