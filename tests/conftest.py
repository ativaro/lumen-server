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


# The same method/path set the release gateway sends to the native Code library owner.
NATIVE_CODE_LIBRARY = {
    "GET": r"/api/code-library(/capabilities|/creation-plan/[^/]+|/block-proposal/[^/]+|/(?!event-catalog$|event-sources$)[^/]+(/template|/versions(/[^/]+)?|/tool-usages|/block-proposal/[^/]+|/block-runs|/block-trigger)?)?",
    "POST": r"/api/code-library/(clock-preview|creation-plan|block-proposal|service-inputs/[^/]+|service-events/[^/]+|[^/]+/(runs|tool-test|block-proposal|block-preview|block-runs(/[^/]+)?))",
    "PATCH": r"/api/code-library/[^/]+/block-trigger",
    "DELETE": r"/api/code-library/service-inputs/[^/]+/events",
}
# code-writes: create, import, save from task and edit.
NATIVE_CODE_WRITES = {"POST": r"/api/code-library(/import|/from-task/[^/]+)?", "PUT": r"/api/code-library/[^/]+"}


# code-runtime: project runtime operations owned by rust/src/code_runtime.rs.
NATIVE_CODE_RUNTIME = {
    "GET": r"/(api|bridge)/code-library/[^/]+/runtime/(info|execution|turns|parallel)",
    "POST": r"/(api|bridge)/code-library/[^/]+/runtime/(create|cancel-git|open|mode|git|execution|execution/check|apply|merge-fork|turns/stop|import)",
    # Streamed project functions and the paired preview, for every method.
    "*": r"/(api|bridge)/code-library/[^/]+/runtime/(tree|file|status|diff|patch|engine|jobs|ports|export|execution|evidence)(/.*)?"
         r"|/bridge/code-library/[^/]+/(runtime/)?preview(/.*)?",
}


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

# devices: the release gateway's native device registry and paired-device routes.
NATIVE_DEVICES = {
    "GET": r"/api/devices|/api/devices/[^/]+/(data-access|disconnection)|/api/device-groups|/bridge/(me|sync|connection|disconnect)",
    "PUT": r"/api/devices/[^/]+/(permissions|data-access)|/api/device-groups/[^/]+",
    "DELETE": r"/api/devices/[^/]+|/api/device-groups/[^/]+",
    # Desktop app sessions (/api/auth/desktop/exchange, /bridge/apps/session-*) belong to auth.
    "POST": r"/api/devices/[^/]+/backup-disposition|/bridge/(sync-complete|ack|backup-complete|inventory|system-access|disconnect)",
}
# code-content: the gateway's @native_code_content paths and the retired residuals the gateway already routes.
NATIVE_CODE_CONTENT = ("/api/code-library/content/catalog", "/api/code-library/content/preview")
NATIVE_CODE_CONTENT_PATHS = re.compile(
    r"/api/files/[^/]+/marks(/[^/]+)?|/api/notes/(trash|[^/]+/versions(/[^/]+)?|[^/]+/restore)"
    r"|/bridge/memory-learning(/[^/]+)?|/api/project-collections/[^/]+/source-preview"
    r"|/(api|bridge)/project-collections(/.*)?|/api/projects/.+|/bridge/projects(/.*)?|/api/sources(/.*)?|/api/source-options"
    r"|/api/documents(/.*)?|/api/note-(collections|templates|drafts/tags|drafts/template)|/api/notes/daily|/bridge/notes(/.*)?"
    r"|/bridge/note-collections|/api/drive/documents/(search|status|retry|settings|export|[^/]+/content)|/api/translate/pdf(/.*)?"
    r"|/api/memory/(preferences|review|learning-status|permissions|search|search-status|search-setup)|/bridge/memories(/.*)?"
    r"|/api/tasks/[^/]+/(sources|proposals)|/api/search|/api/events(/stream)?|/api/mobile/events/stream"
    r"|/api/knowledge-permissions|/bridge/knowledge-context(/validate)?|/api/proposals/[^/]+(/approve|/undo)?|/api/persona"
    r"|/api/context/(sources|folders/[^/]+/sources|capability|preview)|/bridge/models|/bridge/context-files/[^/]+"
    r"|/bridge/context/capability|/api/provider(/models|/setup)?|/(api|bridge)/sync-preferences|/api/engine/extensions"
)
# devices2: desktop requests, Wake-on-LAN, delegated management, schedules and /bridge/artifacts.
NATIVE_DEVICES2 = {
    "GET": r"/api/desktop-actions(/[^/]+)?|/bridge/actions(/[^/]+)?|/api/device-diagnostics/[^/]+|/api/devices/[^/]+/managers"
           r"|/api/managed-devices|/api/device-management/[^/]+|/bridge/management(/[^/]+(/wake)?)?|/api/device-schedules"
           r"|/bridge/artifacts/[^/]+",
    "POST": r"/api/desktop-actions/[^/]+/dismiss|/bridge/actions/[^/]+(/progress)?|/api/devices/[^/]+/(launch|wake)"
            r"|/api/device-diagnostics|/api/device-management|/bridge/management(/[^/]+/wake)?",
    "PUT": r"/api/devices/[^/]+/(wake|managers)|/api/device-schedules/[^/]+",
    "DELETE": r"/api/devices/[^/]+/(wake|managers/[^/]+)|/api/device-schedules/[^/]+",
}
# devices2: paired task, conversation, persona and handoff routes; the gateway already sends them to Rust.
NATIVE_TASKS = {
    "GET": r"/bridge/conversations|/bridge/tasks/[^/]+(/(history|handoff))?|/bridge/task-receipts/[^/]+|/bridge/persona"
           r"|/api/tasks/[^/]+/handoffs"
           # The account task and conversation routes: the gateway already sends them to the native owner.
           r"|/api/tasks|/api/tasks/[^/]+(/(history|events))?|/api/conversations(/[^/]+)?",
    "POST": r"/bridge/tasks(/[^/]+/(complete|cancel|claim|lease|paused))?|/api/tasks/[^/]+/(pause|handoff)"
            r"|/api/tasks|/api/tasks/[^/]+/(cancel|dismiss|rerun|disable-automation)",
}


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
    import re
    import httpx
    from fastapi.testclient import TestClient

    from server import rust_tools
    original_tool = rust_tools._run
    original = TestClient.request
    native = None
    lock = Lock()
    code = {method: re.compile(pattern) for method, pattern in NATIVE_CODE_LIBRARY.items()}
    runtime = {method: re.compile(pattern) for method, pattern in NATIVE_CODE_RUNTIME.items()}  # code-runtime
    writes = {method: re.compile(pattern) for method, pattern in NATIVE_CODE_WRITES.items()}  # code-writes
    devices = {method: re.compile(pattern) for method, pattern in NATIVE_DEVICES.items()}  # devices
    devices2 = {method: re.compile(pattern) for method, pattern in NATIVE_DEVICES2.items()}  # devices2
    tasks = {method: re.compile(pattern) for method, pattern in NATIVE_TASKS.items()}  # devices2
    inbox_rules = re.compile(r"/api/inbox/(rules(/[^/]+)?|rule-templates|task-templates|task-automations|tasks/[^/]+/automation)")
    projects = re.compile(r"/api/project-collections/[^/]+/tasks(/.*)?")
    from server import mail_transport
    def transport():
        return mail_transport.inbox, mail_transport.mail_client, mail_transport.stream_attachment

    faked = transport()
    python_mail = re.compile(r"/api/inbox/(accounts/[^/]+/(messages(/[^/]+(/attachments/[^/]+)?)?|search|folders)|messages/[^/]+/attachments/[^/]+/copy)")
    services = re.compile(r"^/api/services(/origins|/calls(/[a-fA-F0-9-]+/(approve|decline))?|/[a-fA-F0-9-]+(/unlock|/calls)?)?$")
    # vault: every Vault route except consent execution (POST .../approve) has the native owner.
    vault = re.compile(r"/(bridge/vault(/.*)?|api/vault/(personal/versions|shared|unlock-requests|storage)(/.*)?|api/vault/assistant/(catalogue|requests(/[^/]+(/decline)?)?))")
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
    # drive-photos: the exact gateway method/path sets for native Drive, Files and Photos.
    gateway = (Path(__file__).parents[1] / "deploy/Caddyfile").read_text()
    drive_photos = {match[1].upper(): re.compile(match[2]) for match in re.finditer(
        r"@native_drive_photos_(\w+) \{\n  method \w+\n  path_regexp \S+ (\S+)", gateway)}

    def route(client, method, url, **kwargs):
        nonlocal native
        path = httpx.URL(str(url)).path  # inbox-calendar: absolute launch URLs too
        native_path = (
            path in ("/api/routines", "/api/automation-budget", "/api/notifications", "/bridge/notifications", "/api/observations")
            or path.startswith(("/api/routines/", "/api/notifications/", "/bridge/notifications/", "/api/observations/"))
            or path.startswith("/api/projects/") and any(part in path for part in ("/watch", "/suggestions"))
            or services.fullmatch(path)
            or path.startswith("/bridge/tasks/") and "/approvals" in path
            or inbox_rules.fullmatch(path)
            or vault.fullmatch(path)
            or method.upper() == "POST" and re.fullmatch(r"/api/vault/assistant/requests/[^/]+/approve", path)  # vault2
            or storage_admin(path)  # vault2
            or projects.fullmatch(path) and method.upper() != "OPTIONS"
            or method.upper() in code and code[method.upper()].fullmatch(path)
            # browsers: R20e native browser sessions and paired-desktop browser hosts.
            or path.startswith(("/api/browsers/", "/bridge/browser/"))
            # backups-admin
            or path.startswith(("/api/backups/", "/bridge/backup-", "/backup/"))
            or path in ("/api/system", "/api/installation")
            or re.fullmatch(r"/api/skills/.*|/api/tasks/[^/]+/tools|/api/assistant/tools", path)  # assistant-tools
            # code-preview
            or method.upper() == "POST" and re.fullmatch(r"/api/code-library/[^/]+/runtime/preview", path)
            or re.fullmatch(r"/bridge/code-library/[^/]+/preview/.*", path)
            or method.upper() == "GET" and re.fullmatch(r"/(api|bridge)/code-library/[^/]+/runtime/targets", path)
            or method.upper() == "POST" and re.fullmatch(r"/api/code-library/[^/]+/runtime/(result|app-result)|/bridge/code-library/[^/]+/runtime/app-result", path)
            or any(runtime[key].fullmatch(path) for key in (method.upper(), "*") if key in runtime)  # code-runtime
            # code-targets: operator build targets.
            or path == "/api/code-build-targets" or path.startswith("/api/code-build-targets/")
            # code-targets: personal remote MCP connections and their context grants.
            or path == "/api/services/mcp" and method.upper() in ("GET", "POST")
            or re.fullmatch(r"/api/services/mcp/[^/]+/(projects|code|routines)", path) and method.upper() == "PUT"
            # code-events: event catalogue, source pickers and event test.
            or method.upper() == "GET" and path in ("/api/code-library/event-catalog", "/api/code-library/event-sources")
            or method.upper() == "POST" and re.fullmatch(r"/api/code-library/[^/]+/event-test", path)
            # mcp: household records
            or path == "/api/household" or path.startswith("/api/household/")
            # end mcp
            or auth.fullmatch(path)
            # audio: R21 native Audio routes.
            or method.upper() == "GET" and path in ("/api/speech/status", "/api/voice/status")
            or method.upper() == "POST" and path in ("/api/media/transcribe", "/api/media/script", "/api/media/speak")
            or method.upper() == "GET" and (path in ("/api/media/processing", "/api/media/library", "/api/media/tasks")
                                            or path.startswith(("/api/media/sources/", "/api/media/recordings/")))
            or method.upper() == "POST" and path == "/api/media/recordings"
            or path.startswith("/api/media/records")
            # audio: end.
            or method.upper() in writes and writes[method.upper()].fullmatch(path)  # code-writes
            or method.upper() in devices and devices[method.upper()].fullmatch(path)  # devices
            or path in NATIVE_CODE_CONTENT  # code-content
            or NATIVE_CODE_CONTENT_PATHS.fullmatch(path)  # code-content
            # inbox-calendar: retired Python Inbox/Calendar handlers.
            or path.startswith(("/api/inbox/", "/api/calendar/"))
            and method.upper() != "OPTIONS"
            or method.upper() in drive_photos and drive_photos[method.upper()].fullmatch(path)
            or method.upper() == "GET" and path == "/api/inbox/drive"  # drive-photos: native Inbox Drive browser
            or method.upper() in devices2 and devices2[method.upper()].fullmatch(path)  # devices2
            or method.upper() in tasks and tasks[method.upper()].fullmatch(path)  # devices2
        )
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
                # Native Code runs read sources through the same isolated reader as production.
                import sys
                monkeypatch.setenv("LUMEN_READER_PYTHON", os.getenv("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python")))
                monkeypatch.setenv("LUMEN_READER_WORKER", os.getenv("LUMEN_READER_WORKER", str(Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py")))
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
        if mode in ("service-jobs", "code-tool", "routine-jobs", "code-events", "browser-tool",  # browsers: model browser tools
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
