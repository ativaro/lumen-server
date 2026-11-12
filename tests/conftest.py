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
NATIVE_SCENARIO_ENV = ("LUMEN_SERVICE_KEY_FILE", "LUMEN_TEST_OAUTH_PROVIDER", "LUMEN_INBOX_MICROSOFT_TENANT", *(
    "LUMEN_INBOX_%s_CLIENT_%s" % (name, part) for name in ("GOOGLE", "MICROSOFT") for part in ("ID", "SECRET")))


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
    from server import mail_transport
    def transport():
        return mail_transport.inbox, mail_transport.mail_client, mail_transport.stream_attachment

    faked = transport()
    python_mail = re.compile(r"/api/inbox/(accounts/[^/]+/(messages(/[^/]+(/attachments/[^/]+)?)?|search|folders)|messages/[^/]+/attachments/[^/]+/copy)")
    services = re.compile(r"^/api/services(/origins|/calls(/[a-fA-F0-9-]+/(approve|decline))?|/[a-fA-F0-9-]+(/unlock|/calls)?)?$")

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
            or projects.fullmatch(path) and method.upper() != "OPTIONS"
            or method.upper() in code and code[method.upper()].fullmatch(path)
            # inbox-calendar: retired Python Inbox/Calendar handlers.
            or path.startswith(("/api/inbox/", "/api/calendar/"))
            and method.upper() != "OPTIONS"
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
            # inbox-calendar: a scenario changed the service key, provider registration or fake provider after
            # the native owner started.
            changed = {name for name in NATIVE_SCENARIO_ENV if native.rust_env.get(name) != os.environ.get(name)}
            for name in changed:
                if name in os.environ:
                    native.rust_env[name] = os.environ[name]
                else:
                    native.rust_env.pop(name, None)
            if changed:
                native.rust_restart()
        headers = httpx.Headers(client.headers)
        if cookie := client.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + cookie
        headers.update(kwargs.get("headers") or {})
        return native.request(method, httpx.URL(str(url)).raw_path.decode(), headers=headers, **{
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
