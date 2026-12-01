import atexit
import pytest
import os
import pwd
import re  # code-content
import shutil
import tempfile
from pathlib import Path
from dotenv import dotenv_values

# Seal: no test run reaches the Lumen installed on this machine.
# scripts/test-server.sh seals the whole gate and sets SEAL_MARKER; a bare pytest run is
# sealed here, before anything below imports. Either way pytest_sessionstart refuses to run while something
# still points at the installation. UNIX sockets bind below these folders, so the root stays short.
try:
    REAL_HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
except KeyError:  # the in-image run starts as 1000:1000, a user the image has no passwd entry for
    REAL_HOME = Path(os.environ.get("HOME") or "/")
SEAL_MARKER = "LUMEN_TEST_SEALED"
SEALED_FOLDERS = ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
                  "XDG_RUNTIME_DIR")
# What belongs to the installed Lumen: its program and data folder, the server connection, the shared files
# and everything below /run/user (service socket).
INSTALLED = (REAL_HOME / ".local/share/lumen", REAL_HOME / ".config/lumen-server", Path("/usr/share/lumen"),
             Path("/run/user"))
# Desktop source trees the adapter tests load; a source tree is fine, the installed programs are not.
DESKTOP_SOURCES = ("LUMEN_TEST_DESKTOP_FILES", "LUMEN_DESKTOP_SOURCE", "LUMEN_DESKTOP_FILES")


def seal_environment():
    if os.environ.get(SEAL_MARKER):
        return
    # The Rust toolchain and Docker keep their real folders (defaults come from HOME, as in test-server.sh).
    for name, folder in (("CARGO_HOME", ".cargo"), ("RUSTUP_HOME", ".rustup"), ("DOCKER_CONFIG", ".docker")):
        if not os.environ.get(name) and (REAL_HOME / folder).exists():
            os.environ[name] = str(REAL_HOME / folder)
    root = Path(tempfile.mkdtemp(prefix="lumen-seal-"))
    atexit.register(shutil.rmtree, root, True)
    home = root / "home"
    folders = dict(HOME=home, XDG_CONFIG_HOME=home / ".config", XDG_DATA_HOME=home / ".local/share",
                   XDG_CACHE_HOME=home / ".cache", XDG_STATE_HOME=home / ".local/state",
                   XDG_RUNTIME_DIR=root / "run")
    for name, folder in folders.items():
        folder.mkdir(parents=True, mode=0o700)
        os.environ[name] = str(folder)
    for name in ("LUMEN_BIN_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        os.environ.pop(name, None)
    os.environ[SEAL_MARKER] = str(root)


def installation_reach(env, installed=INSTALLED):
    """What in `env` still points at the installed Lumen (a message each); nothing when the run is sealed."""
    def reaches(value):
        path = Path(os.path.realpath(value))
        return any(path == root or root in path.parents or path in root.parents
                   for root in map(Path, map(os.path.realpath, installed)))

    found = []
    for name in SEALED_FOLDERS:
        value = env.get(name)
        if not value or not os.path.isabs(value):
            found.append(f"{name} ist nicht auf einen eigenen Ordner gesetzt ({value or 'leer'})")
        elif reaches(value):
            found.append(f"{name} zeigt auf die Installation: {value}")
    if "LUMEN_BIN_DIR" in env:
        found.append("LUMEN_BIN_DIR ist gesetzt (installierte Programme)")
    for name in DESKTOP_SOURCES:
        if env.get(name) and reaches(env[name]):
            found.append(f"{name} zeigt auf die Installation: {env[name]}")
    return found


seal_environment()


def pytest_sessionstart(session):
    found = installation_reach(os.environ)
    if found:
        pytest.exit("Abbruch: Dieser Testlauf ist nicht von der installierten Lumen-Version abgeschottet "
                    "(Tests nie gegen die laufende Installation):\n  " + "\n  ".join(found)
                    + "\nTests über scripts/test-server.sh starten oder HOME und XDG_* auf frische Ordner "
                    "setzen.", returncode=2)


# scripts/test-server.sh sets all three; a bare pytest run reads them from the development checkout.
if not all(os.environ.get(name) for name in ("LUMEN_DATABASE_URL", "LUMEN_SETUP_TOKEN", "LUMEN_SECRET_KEY")):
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





@pytest.fixture(autouse=True)
def native_presence_routes(monkeypatch, request):
    """Existing consumer scenarios use the same native owner as the release proxy."""
    from threading import Lock
    import httpx
    from fastapi.testclient import TestClient

    import native_tool as rust_tools
    original_tool = rust_tools._run
    original = TestClient.request
    native = None
    lock = Lock()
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
        if not native_path:
            return original(client, method, url, **kwargs)
        key = os.getenv("LUMEN_SERVICE_KEY_FILE")
        if key:
            # inbox-calendar: Python created the service key on first use; the native owner only reads it.
            from service_keys import service_cipher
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


from database import migrate as NATIVE_MIGRATE  # noqa: E402  (isolated_database)


@pytest.fixture
def isolated_database(monkeypatch):
    """Disposable database for clock/global scheduler tests; no existing test state touched."""
    from uuid import uuid4
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from database import migrate

    original = os.environ["LUMEN_DATABASE_URL"]
    name = "lumen_case_" + uuid4().hex
    # The gate's migrated template: a copy instead of a migration run per test. Hundreds of
    # concurrent migrations flood PostgreSQL's shared invalidation queue and force catalog cache
    # resets in every other database, which PostgreSQL 18.3 does not always survive (see
    # test_runtime_data_owner_contract).
    # A scenario that replaces database.migrate (an older schema) still starts from an empty database.
    template = os.environ.get("LUMEN_TEST_TEMPLATE") if migrate is NATIVE_MIGRATE else None
    with psycopg.connect(original, autocommit=True) as db:
        if template:
            db.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(sql.Identifier(name), sql.Identifier(template)))
        else:
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=name))
    try:
        if not template:
            migrate()
        yield
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture
def vault_storage(monkeypatch, tmp_path):
    """A disposable destination on the runner's separate source-object filesystem."""
    import json
    import tempfile
    import shutil
    from uuid import uuid4
    from database import migrate, connection
    from service_keys import cipher
    migrate()
    root = Path(tempfile.mkdtemp(prefix="vault-fixture-", dir=os.environ.get("LUMEN_TEST_SOURCE_OBJECTS")))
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
    try:
        yield identity
    finally:
        with connection() as db:
            if old:
                db.execute("UPDATE storage_classes SET target_id=%s WHERE name='vault'", (old["target_id"],))
            else:
                db.execute("DELETE FROM storage_classes WHERE name='vault'")
        shutil.rmtree(root)
