import pytest
import os
import re  # code-content
from pathlib import Path
from dotenv import dotenv_values

settings = dotenv_values(Path(__file__).parents[1] / ".runtime/dev.env")
os.environ.setdefault(
    "LUMEN_DATABASE_URL", f"postgresql://lumen:{settings['LUMEN_DB_PASSWORD']}@127.0.0.1:18672/lumen_test"
)
os.environ.setdefault("LUMEN_SETUP_TOKEN", settings["LUMEN_SETUP_TOKEN"])
os.environ.setdefault("LUMEN_SECRET_KEY", settings["LUMEN_SECRET_KEY"])
os.environ["LUMEN_ORIGIN"] = "http://testserver"
os.environ["LUMEN_COOKIE_SECURE"] = "false"

# The server fixtures must import after the isolated test environment is selected.
from test_rust_api import rust_server as rust_server  # noqa: E402


@pytest.fixture
def code_runtime(monkeypatch):
    """A synthetic project runtime for native and Python callers; set `reply(method, path, body)`."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    runtime = SimpleNamespace(calls=[], reply=lambda method, path, body: (200, {"head": "a" * 40}))

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            size = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(size) if size else b""
            while self.headers.get("transfer-encoding") == "chunked":
                size = int(self.rfile.readline().split(b";")[0], 16)
                raw += self.rfile.read(size)
                self.rfile.readline()
                if not size:
                    break
            _, _, owner, entry, path = self.path.split("?")[0].split("/", 4)
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = raw
            runtime.calls.append(dict(owner=owner, entry=entry, method=self.command, path=path, body=body,
                                      head=self.headers.get("x-lumen-code-head"), authorization=self.headers.get("authorization"),
                headers=self.headers, query=self.path.partition("?")[2]))
            status, value = runtime.reply(self.command, path, body)
            if callable(value):
                # A streamed reply writes its own chunks, e.g. conversation events.
                self.send_response(status)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                return value(self.wfile)
            data = b"" if value is None else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LUMEN_CODE_RUNTIME_TOKEN", "synthetic-runtime-token-" * 2)
    try:
        yield runtime
    finally:
        server.shutdown()
        server.server_close()
# code-runtime end

# vault2: environment the native storage administration and setup assistant read.
STORAGE_ENV = ("LUMEN_STORAGE_ROOTS", "LUMEN_STORAGE_S3_ORIGINS", "LUMEN_EXTERNAL_CONTENT_ONLY", "LUMEN_REST_URL")


# inbox-calendar: the Python mail reader stays live for MCP, agent tools and the Inbox chat. Scenarios that
# fake the provider at that Python transport read (and copy attachments, as Code mail does) through it with
# its own session checks; all other Inbox calls use the native owner like the release gateway.
def _python_mail_reader():
    from typing import Annotated
    from uuid import UUID
    from fastapi import APIRouter, Depends, FastAPI, Query
    from server import inbox, inbox_incoming
    from server.auth import current_user
    from server.mail_search import MailSearch

    reader = APIRouter(prefix="/api/inbox/accounts/{identity}")

    @reader.get("/messages")
    def messages(identity: UUID, before: int | None = Query(None, ge=2, le=4294967295), user=Depends(current_user),
                 folder: str = Query("INBOX", max_length=1400), search: str = Query("", max_length=300),
                 include_folders: bool = False):
        return inbox.read_mail(identity, user, before=before, folder=folder, search=search, include_folders=include_folders)

    @reader.get("/search")
    def search(identity: UUID, options: Annotated[MailSearch, Query()], user=Depends(current_user)):
        return inbox.read_mail(identity, user, scan=options)

    @reader.get("/folders")
    def folders(identity: UUID, user=Depends(current_user)):
        return inbox.folders(identity, user)

    @reader.get("/messages/{uid}")
    def message(identity: UUID, uid: int, validity: int = Query(ge=1, le=4294967295), user=Depends(current_user),
                folder: str = Query("INBOX", max_length=1400)):
        return inbox.message(identity, uid, validity, user, folder)

    @reader.get("/messages/{uid}/attachments/{part}")
    def attachment(identity: UUID, uid: int, part: int, validity: int = Query(ge=1, le=4294967295),
                   user=Depends(current_user), folder: str = Query("INBOX", max_length=1400)):
        return inbox.attachment(identity, uid, part, validity, user, folder)

    standalone = FastAPI()  # Not the production app: the backend inventory stays unchanged.

    @standalone.post("/api/inbox/messages/{identity}/attachments/{part}/copy")
    def copy(identity: UUID, part: int, body: inbox_incoming.Copy, user=Depends(current_user)):
        return inbox_incoming.copy(identity, part, body, user)

    standalone.include_router(reader)
    return standalone


PYTHON_MAIL = _python_mail_reader()
# The native owner admits these reader paths for the Inbox app; the test-only Python reader mirrors that.
PYTHON_MAIL_APP_ROUTES = {
    "GET": {"/api/inbox/accounts/{identity}/" + path for path in (
        "messages", "search", "folders", "messages/{uid}", "messages/{uid}/attachments/{part}")},
    "POST": {"/api/inbox/messages/{identity}/attachments/{part}/copy"},
}

@pytest.fixture(autouse=True)
def native_presence_routes(monkeypatch, request):
    """Existing consumer scenarios use the same native owner as the release proxy."""
    from threading import Lock
    import httpx
    from fastapi.testclient import TestClient

    from server import rust_tools
    # Native runs read sources through the same isolated reader as production. Set before any native
    # owner starts, so a server a test started itself is not restarted by its first routed request.
    import sys
    monkeypatch.setenv("LUMEN_READER_PYTHON", os.getenv("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python")))
    monkeypatch.setenv("LUMEN_READER_WORKER", os.getenv("LUMEN_READER_WORKER", str(Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py")))
    original_tool = rust_tools._run
    original = TestClient.request
    native = None
    lock = Lock()
    from server import mail_transport
    def transport():
        return mail_transport.inbox, mail_transport.mail_client, mail_transport.stream_attachment

    faked = transport()
    python_mail = re.compile(r"/api/inbox/(accounts/[^/]+/(messages(/[^/]+(/attachments/[^/]+)?)?|search|folders)|messages/[^/]+/attachments/[^/]+/copy)")
    # auth: the release gateway sends session lifecycle, pairing, app sessions and second factor natively.
    auth = re.compile(r"/api/(status|health|me|people(/invitations|/[^/]+/disable)?|mobile/catalog|security(/totp/(start|activate))?|auth/(setup|login|accept|logout|recover|desktop/exchange|mobile(/.*)?)|device-pairings(/[^/]+)?)|/bridge/(pairings/(preview|approve|decline)|apps/session-(ticket|renew))")
    import weakref
    peers, transports = weakref.WeakKeyDictionary(), {}

    def storage_admin(path):  # vault2: native storage administration
        if not (path == "/api/storage" or path.startswith("/api/storage/")):
            return False
        # The native owner reads its storage policy at start: follow the scenario's current values.
        # LUMEN_DATA stays as the server started, so a scenario sets it only after the server runs.
        if native is not None and any(native.rust_env.get(name) != os.environ.get(name) for name in STORAGE_ENV):
            for name in STORAGE_ENV:
                if name in os.environ:
                    native.rust_env[name] = os.environ[name]
                else:
                    native.rust_env.pop(name, None)
            native.rust_restart()
        return True

    def peer(client):
        """Each TestClient keeps its own loopback source, like its former per-client login budget."""
        import secrets
        address = peers.setdefault(client, "127.%d.%d.%d" % (secrets.randbelow(250) + 1, secrets.randbelow(256), secrets.randbelow(250) + 2))
        if address not in transports:
            transports[address] = httpx.Client(base_url=native.base_url, timeout=native.timeout,
                                               transport=httpx.HTTPTransport(local_address=address))
            request.addfinalizer(transports[address].close)
        return transports[address]

    def session_cookie(client, response):
        for value in response.headers.get_list("set-cookie"):
            name, _, rest = value.partition("=")
            if name != "lumen_session":
                continue
            client.cookies.delete("lumen_session")
            token = rest.split(";", 1)[0]
            if "max-age=0" not in value.lower():
                client.cookies.set("lumen_session", token)

    def route(client, method, url, **kwargs):
        nonlocal native
        path = httpx.URL(str(url)).path  # inbox-calendar: absolute launch URLs too
        # R24: like the release gateway, one native owner serves the API, the bridge, MCP and backups.
        native_path = path.startswith(("/api/", "/bridge/", "/mcp", "/backup/"))
        if native_path:
            storage_admin(path)  # vault2: storage scenarios restart the owner with their policy
        if native_path and python_mail.fullmatch(path) and transport() != faked:
            from server import inbox_routes
            monkeypatch.setattr(inbox_routes, "ROUTES", {method: inbox_routes.ROUTES.get(method, set()) | paths
                                                         for method, paths in PYTHON_MAIL_APP_ROUTES.items()})
            reader = TestClient(PYTHON_MAIL, base_url=str(client.base_url))
            reader.cookies = client.cookies
            reader.headers.update(client.headers)
            return original(reader, method, url, **kwargs)
        if not native_path:
            return original(client, method, url, **kwargs)
        key = os.getenv("LUMEN_SERVICE_KEY_FILE")
        if key:
            # inbox-calendar: Python created the service key on first use; the native owner only reads it.
            from server.service_access import service_cipher
            service_cipher()
        with lock:
            if native is None:
                if not key:
                    # inbox-calendar: keep the key Python already used in this scenario (its default path).
                    key = str(Path(".runtime/service-keys/key").resolve())
                    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", key)
                native = request.getfixturevalue("rust_server")
            # drive-photos: like the deployed pair, the native process follows later API configuration changes.
            own = ("LUMEN_DATABASE_URL", "LUMEN_RUST_LISTEN", "LUMEN_ORIGIN", "LUMEN_VAULT_CONNECTOR_URL", "LUMEN_TEST_PIN_NATIVE_DATA")
            if os.environ.get("LUMEN_TEST_PIN_NATIVE_DATA"):
                # integ: storage administration scenarios keep the native data folder on its start volume (vault2).
                own += ("LUMEN_DATA",)
            current = {key: value for key, value in os.environ.items() if key.startswith("LUMEN_") and key not in own}
            # integ: compare with what the native process really runs with, so a scenario that changed its
            # service key or provider after a directly requested rust_server is followed too (inbox-calendar).
            seen = {key: value for key, value in native.rust_env.items() if key.startswith("LUMEN_") and key not in own}
            if current != seen:
                for key in seen.keys() - current.keys():
                    native.rust_env.pop(key, None)
                native.rust_env.update({key: value for key, value in current.items() if seen.get(key) != value})
                native.rust_restart()
        headers = httpx.Headers(client.headers)
        if cookie := client.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + cookie
        headers.update(kwargs.get("headers") or {})
        target = peer(client) if auth.fullmatch(path) else native
        response = target.request(method, httpx.URL(str(url)).raw_path.decode(), headers=headers, timeout=60, **{
            key: kwargs[key] for key in ("params", "content", "data", "files", "json")
            if kwargs.get(key) is not None
        })
        session_cookie(client, response)
        return response

    def run(name, invocation, *, mode="tool"):
        nonlocal native
        if mode in ("service-jobs", "code-tool", "routine-jobs", "code-events",
                    "device-tool"):  # devices2: agent/MCP/schedule device callers
            with lock:
                if native is None:
                    native = request.getfixturevalue("rust_server")
        return original_tool(name, invocation, mode=mode)

    monkeypatch.setattr(rust_tools, "_run", run)
    monkeypatch.setattr(TestClient, "request", route)


@pytest.fixture
def engine_sdk(monkeypatch, tmp_path):
    import json
    import shutil

    sdk = tmp_path / 'engine-sdk'
    plugin = sdk / 'node_modules/@opencode-ai/plugin'
    (plugin / 'dist').mkdir(parents=True)
    (plugin / 'package.json').write_text(json.dumps({'version': '1.18.34'}))
    (plugin / 'dist/index.js').write_text('export {};\n')
    packaged = Path('/usr/local/lib/lumen-engine-sdk') if os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') == '1' else Path(__file__).parents[1] / 'deploy/engine-sdk'
    for name in ('package.json', 'package-lock.json'):
        shutil.copyfile(packaged / name, sdk / name)
    monkeypatch.setenv('LUMEN_ENGINE_SDK', str(sdk))
    return sdk


@pytest.fixture
def isolated_database(monkeypatch):
    """Disposable database for clock/global scheduler tests; no existing test state touched."""
    from uuid import uuid4
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from server.db import migrate

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_case_" + uuid4().hex
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=name))
    try:
        migrate()
        yield
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def vault_storage(monkeypatch, tmp_path):
    """Explicit disposable destination for legacy transport contracts; policy tested separately."""
    import json
    from uuid import uuid4
    from server.db import migrate, connection
    from server.engine import cipher
    from server import storage

    migrate()
    root = tmp_path / "vault-storage"
    root.mkdir()
    (root / ".lumen-storage").write_text("fixture")
    monkeypatch.setenv(
        "LUMEN_STORAGE_ROOTS", json.dumps({"vault-fixture": {"path": str(root), "marker": "fixture"}})
    )
    identity = str(uuid4())
    with connection() as db:
        db.execute(
            "INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'Fixture','filesystem',%s,now(),0,0)",
            (identity, cipher().encrypt(json.dumps({"root": "vault-fixture"}).encode()).decode()),
        )
        old = db.execute("SELECT target_id FROM storage_classes WHERE name='vault'").fetchone()
        db.execute(
            "INSERT INTO storage_classes VALUES('vault',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
            (identity,),
        )
    # Contract tests use a tiny temporary folder, not a physical extra disk.
    monkeypatch.setattr(storage, "dedicated", lambda row: row)
    yield identity
    with connection() as db:
        if old:
            db.execute("UPDATE storage_classes SET target_id=%s WHERE name='vault'", (old["target_id"],))
        else:
            db.execute("DELETE FROM storage_classes WHERE name='vault'")
