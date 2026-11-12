import pytest
import os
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
    "GET": r"/api/code-library(/capabilities|/creation-plan/[^/]+|/block-proposal/[^/]+|/(?!event-catalog$|event-sources$)[^/]+(/template|/versions(/[^/]+)?|/tool-usages|/block-proposal/[^/]+|/block-runs)?)?",
    "POST": r"/api/code-library/(clock-preview|creation-plan|block-proposal|service-inputs/[^/]+|service-events/[^/]+|[^/]+/(runs|tool-test|block-proposal|block-preview|block-runs(/[^/]+)?))",
    "DELETE": r"/api/code-library/service-inputs/[^/]+/events",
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
    inbox_rules = re.compile(r"/api/inbox/(rules(/[^/]+)?|rule-templates|task-templates|task-automations|tasks/[^/]+/automation)")
    projects = re.compile(r"/api/project-collections/[^/]+/tasks(/.*)?")
    services = re.compile(r"^/api/services(/origins|/calls(/[a-fA-F0-9-]+/(approve|decline))?|/[a-fA-F0-9-]+(/unlock|/calls)?)?$")
    # auth: the release gateway sends session lifecycle, pairing, app sessions and second factor natively.
    auth = re.compile(r"/api/(status|health|me|people(/invitations|/[^/]+/disable)?|mobile/catalog|security(/totp/(start|activate))?|auth/(setup|login|accept|logout|recover|desktop/exchange|mobile(/.*)?)|device-pairings(/[^/]+)?)|/bridge/(pairings/(preview|approve|decline)|apps/session-(ticket|renew))")
    import weakref
    peers, transports = weakref.WeakKeyDictionary(), {}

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
        path = str(url).partition("?")[0]
        native_path = (
            path in ("/api/routines", "/api/automation-budget", "/api/notifications", "/bridge/notifications", "/api/observations")
            or path.startswith(("/api/routines/", "/api/notifications/", "/bridge/notifications/", "/api/observations/"))
            or path.startswith("/api/projects/") and any(part in path for part in ("/watch", "/suggestions"))
            or services.fullmatch(path)
            or path.startswith("/bridge/tasks/") and "/approvals" in path
            or inbox_rules.fullmatch(path)
            or projects.fullmatch(path) and method.upper() != "OPTIONS"
            or method.upper() in code and code[method.upper()].fullmatch(path)
            or auth.fullmatch(path)
        )
        if not native_path:
            return original(client, method, url, **kwargs)
        with lock:
            if native is None:
                # Native Code runs read sources through the same isolated reader as production.
                import sys
                monkeypatch.setenv("LUMEN_READER_PYTHON", os.getenv("LUMEN_READER_PYTHON", str(Path(sys.prefix) / "bin/python")))
                monkeypatch.setenv("LUMEN_READER_WORKER", os.getenv("LUMEN_READER_WORKER", str(Path(__file__).resolve().parents[1] / "server/resource_portion_worker.py")))
                native = request.getfixturevalue("rust_server")
        headers = httpx.Headers(client.headers)
        if cookie := client.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + cookie
        headers.update(kwargs.get("headers") or {})
        target = peer(client) if auth.fullmatch(path) else native
        response = target.request(method, str(url), headers=headers, **{
            key: kwargs[key] for key in ("params", "content", "data", "files", "json")
            if kwargs.get(key) is not None
        })
        session_cookie(client, response)
        return response

    def run(name, invocation, *, mode="tool"):
        nonlocal native
        if mode in ("service-jobs", "code-tool"):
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
    monkeypatch.setattr("server.vault_storage.dedicated", lambda row: row)
    yield identity
    with connection() as db:
        if old:
            db.execute("UPDATE storage_classes SET target_id=%s WHERE name='vault'", (old["target_id"],))
        else:
            db.execute("DELETE FROM storage_classes WHERE name='vault'")
