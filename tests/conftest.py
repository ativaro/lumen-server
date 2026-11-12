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
    # drive-photos: the exact gateway method/path sets for native Drive, Files and Photos.
    gateway = (Path(__file__).parents[1] / "deploy/Caddyfile").read_text()
    drive_photos = {match[1].upper(): re.compile(match[2]) for match in re.finditer(
        r"@native_drive_photos_(\w+) \{\n  method \w+\n  path_regexp \S+ (\S+)", gateway)}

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
            or method.upper() in drive_photos and drive_photos[method.upper()].fullmatch(path)
            or method.upper() == "GET" and path == "/api/inbox/drive"  # drive-photos: native Inbox Drive browser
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
            # drive-photos: like the deployed pair, the native process follows later API configuration changes.
            own = ("LUMEN_DATABASE_URL", "LUMEN_RUST_LISTEN", "LUMEN_ORIGIN", "LUMEN_VAULT_CONNECTOR_URL")
            current = {key: value for key, value in os.environ.items() if key.startswith("LUMEN_") and key not in own}
            seen = getattr(native, "api_env", current)
            if current != seen:
                for key in seen.keys() - current.keys():
                    native.rust_env.pop(key, None)
                native.rust_env.update({key: value for key, value in current.items() if seen.get(key) != value})
                native.rust_restart()
            native.api_env = current
        headers = httpx.Headers(client.headers)
        if cookie := client.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + cookie
        headers.update(kwargs.get("headers") or {})
        return native.request(method, str(url), headers=headers, timeout=60, **{
            key: kwargs[key] for key in ("params", "content", "data", "files", "json")
            if kwargs.get(key) is not None
        })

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
