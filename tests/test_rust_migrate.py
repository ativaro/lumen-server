"""The native owner migrates a fresh installation to the same schema the Python runner produced."""
import hashlib
import hmac
import os
import socket
import subprocess
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from urllib.parse import quote

from native_worker import binary
from native_tool import database_url

BINARY = str(binary())

CATALOGUE = [
    """SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,pg_get_expr(d.adbin,d.adrelid)
       FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
       LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
       WHERE n.nspname='public' AND a.attnum>0 AND NOT a.attisdropped AND c.relkind IN ('r','v','S')
       AND c.relname NOT LIKE 'procrastinate%' ORDER BY 1,2""",
    """SELECT conrelid::regclass::text,conname,pg_get_constraintdef(oid) FROM pg_constraint
       WHERE connamespace='public'::regnamespace AND conrelid::regclass::text NOT LIKE 'procrastinate%' ORDER BY 1,2""",
    "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname='public' AND tablename NOT LIKE 'procrastinate%' ORDER BY 1",
    """SELECT p.proname,pg_get_function_identity_arguments(p.oid),md5(pg_get_functiondef(p.oid)) FROM pg_proc p
       WHERE p.pronamespace='public'::regnamespace AND p.prokind='f' AND p.proname NOT LIKE 'procrastinate%' ORDER BY 1,2""",
    "SELECT tablename,policyname,cmd,roles::text,qual,with_check FROM pg_policies WHERE schemaname='public' ORDER BY 1,2",
    """SELECT tgrelid::regclass::text,tgname,pg_get_triggerdef(oid) FROM pg_trigger
       WHERE NOT tgisinternal AND tgrelid::regclass::text NOT LIKE 'procrastinate%' ORDER BY 1,2""",
    """SELECT table_name,grantee,privilege_type FROM information_schema.role_table_grants
       WHERE table_schema='public' AND table_name NOT LIKE 'procrastinate%' ORDER BY 1,2,3""",
    "SELECT version FROM schema_migrations ORDER BY 1",
]


@pytest.fixture
def databases():
    original = os.environ["LUMEN_DATABASE_URL"]
    names = ["lumen_case_" + uuid4().hex for _ in range(3)]
    with psycopg.connect(original, autocommit=True) as db:
        for name in names:
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        # The harness may hand over a keyword conninfo; the native owner takes a URL.
        config = conninfo_to_dict(original)
        yield ["postgresql://{}:{}@{}:{}/{}".format(quote(config["user"], safe=""), quote(config["password"], safe=""),
                                                   config["host"], config["port"], name) for name in names]
    finally:
        with psycopg.connect(original, autocommit=True) as db:
            for name in names:
                db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def native(url, **extra):
    return subprocess.run([BINARY, "migrate"], env={**os.environ, "LUMEN_DATABASE_URL": url, **extra},
                          capture_output=True, text=True, timeout=300)


def catalogue(url):
    with psycopg.connect(url) as db:
        return [db.execute(query).fetchall() for query in CATALOGUE]


def test_native_migration_matches_the_python_schema_and_refuses_older_installations(databases, monkeypatch):
    fresh, reference, old = databases
    first = native(fresh)
    assert first.returncode == 0, first.stderr
    count = int(first.stdout)
    assert count > 180
    assert native(fresh).stdout.strip() == "0"  # A second start applies nothing.

    from database import migrate
    monkeypatch.setenv("LUMEN_DATABASE_URL", reference)
    migrate()
    monkeypatch.undo()
    mine, theirs = catalogue(fresh), catalogue(reference)
    for index, (left, right) in enumerate(zip(mine, theirs, strict=True)):
        assert left == right, index
    assert len(mine[-1]) == count

    # An installation from before the ownership cut-over is never converted here.
    with psycopg.connect(old, autocommit=True) as db:
        db.execute("CREATE TABLE schema_migrations (version text PRIMARY KEY)")
        db.execute("INSERT INTO schema_migrations VALUES ('001_initial.sql')")
    refused = native(old)
    assert refused.returncode != 0 and "ownership cut-over" in refused.stderr
    with psycopg.connect(old) as db:
        assert db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == 1


def test_native_start_writes_the_python_runtime_capability(tmp_path, monkeypatch):
    import code_runtime_auth
    monkeypatch.delenv("LUMEN_CODE_RUNTIME_TOKEN", raising=False)
    monkeypatch.delenv("LUMEN_CODE_RUNTIME_TOKEN_FILE", raising=False)
    monkeypatch.setenv("LUMEN_SECRET_KEY", "synthetic-migrate-secret")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "python"))
    code_runtime_auth.prepare()
    expected = (tmp_path / "python/code-runtime/token").read_text()
    assert expected == hmac.new(b"synthetic-migrate-secret", b"lumen-code-runtime/v1", hashlib.sha256).hexdigest()
    # The API writes the same file before it serves.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    environment = {**os.environ, "LUMEN_DATA": str(tmp_path / "native"), "LUMEN_RUST_LISTEN": f"127.0.0.1:{port}",
                   "LUMEN_DATABASE_URL": database_url(os.environ["LUMEN_DATABASE_URL"]), "LUMEN_ORIGIN": "http://testserver"}
    process = subprocess.Popen([BINARY, "api"], env=environment, stderr=subprocess.PIPE, text=True)
    try:
        assert any("lumen-backend ready" in line for line in (process.stderr.readline(), process.stderr.readline()))
    finally:
        process.terminate()
        process.wait(30)
    token = tmp_path / "native/code-runtime/token"
    assert token.read_text() == expected and token.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "native/code-projects").stat().st_mode & 0o777 == 0o700


def test_native_start_creates_the_service_key_only_for_a_new_installation(databases, tmp_path):
    from cryptography.fernet import Fernet
    fresh, saved, _ = databases
    key = tmp_path / "keys/key"
    assert native(fresh, LUMEN_SERVICE_KEY_FILE=str(key), LUMEN_DATA=str(tmp_path / "data"), LUMEN_SECRET_KEY="synthetic").returncode == 0
    assert key.stat().st_mode & 0o777 == 0o600
    first = key.read_bytes()
    Fernet(first)
    # A later start keeps the key.
    assert native(fresh, LUMEN_SERVICE_KEY_FILE=str(key), LUMEN_DATA=str(tmp_path / "data"), LUMEN_SECRET_KEY="synthetic").returncode == 0
    assert key.read_bytes() == first
    # A missing key next to saved service data is a recovery: nothing new is created.
    assert native(saved, LUMEN_SERVICE_KEY_FILE=str(key), LUMEN_DATA=str(tmp_path / "data"), LUMEN_SECRET_KEY="synthetic").returncode == 0
    with psycopg.connect(saved, autocommit=True) as db:
        user = uuid4()
        db.execute("INSERT INTO users(id,email,name,password_hash) VALUES (%s,'key@example.invalid','Key','x')", (user,))
        db.execute("""INSERT INTO service_access(id,user_id,title,origin,config_cipher,data_owner)
                      VALUES (%s,%s,'Saved','https://service.example.invalid','ciphertext',ROW(%s,NULL)::lumen_data_owner)""", (uuid4(), user, user))
    lost = tmp_path / "lost/key"
    result = native(saved, LUMEN_SERVICE_KEY_FILE=str(lost), LUMEN_DATA=str(tmp_path / "data"), LUMEN_SECRET_KEY="synthetic")
    assert result.returncode == 0 and "service key is missing" in result.stderr
    assert not lost.exists()


def test_people_history_starts_empty_on_fresh_and_existing_accounts(databases):
    from pathlib import Path

    fresh, existing, _ = databases
    assert native(fresh).returncode == 0
    with psycopg.connect(existing) as db:
        db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
        for path in sorted((Path(__file__).parents[1] / "server/migrations").glob("*.sql")):
            if path.name >= "324":
                break
            db.execute(path.read_text())
            db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))
        db.execute("INSERT INTO users(id,name,email,password_hash,admin,active) "
                   "SELECT gen_random_uuid(),'Alex',n||'@example.invalid','-',n<3,n<>2 FROM generate_series(1,3) n")
        snapshot = "SELECT xmin::text, * FROM users ORDER BY id"
        accounts = db.execute(snapshot).fetchall()
    assert native(existing).returncode == 0
    for url in [fresh, existing]:
        assert native(url).stdout.strip() == "0"
        with psycopg.connect(url) as db:
            assert db.execute("SELECT left(version,3) FROM schema_migrations WHERE left(version,3) BETWEEN '323' AND '325' ORDER BY version").fetchall() == [('323',), ('324',), ('325',)]
            assert db.execute(snapshot).fetchall() == (accounts if url == existing else [])
            assert db.execute("SELECT * FROM people_history").fetchall() == []
            assert not db.execute("SELECT has_table_privilege('lumen_app','people_history','SELECT,INSERT,UPDATE,DELETE')").fetchone()[0]


def test_meetings_set_for_a_time_past_count_as_begun(databases):
    """Migration 487: after the update nobody is called to what was set for a time that has passed."""
    from pathlib import Path

    existing = databases[0]
    with psycopg.connect(existing) as db:
        db.execute("CREATE TABLE schema_migrations(version text PRIMARY KEY)")
        for path in sorted((Path(__file__).parents[1] / "server/migrations").glob("*.sql")):
            if path.name >= "487":
                break
            db.execute(path.read_text())
            db.execute("INSERT INTO schema_migrations VALUES(%s)", (path.name,))
        user = db.execute("INSERT INTO users(id,name,email,password_hash,admin,active) "
                          "VALUES(gen_random_uuid(),'Alex','a@example.invalid','-',false,true) RETURNING id").fetchone()[0]
        chat = db.execute("INSERT INTO chats(id,kind,name,icon,created_by) VALUES(gen_random_uuid(),'group','Garten','house',%s) "
                          "RETURNING id", (user,)).fetchone()[0]
        for title, starts in (("past", "-1 hour"), ("ahead", "1 hour"), ("at once", None)):
            db.execute("INSERT INTO chat_meetings(id,chat_id,created_by,title,starts) "
                       "VALUES(gen_random_uuid(),%s,%s,%s,now()+%s::interval)", (chat, user, title, starts))
    assert native(existing).returncode == 0
    with psycopg.connect(existing) as db:
        assert db.execute("SELECT title,begun=starts FROM chat_meetings ORDER BY title").fetchall() == [
            ("ahead", None), ("at once", None), ("past", True)]


def test_source_selection_is_nullable_and_accepts_only_arrays(databases):
    url = databases[0]
    assert native(url).returncode == 0
    with psycopg.connect(url) as db:
        assert db.execute("SELECT data_type,is_nullable,column_default FROM information_schema.columns WHERE table_name='tasks' AND column_name='quellen'").fetchone() == ("jsonb", "YES", None)
        assert db.execute("SELECT 1 FROM pg_constraint WHERE conrelid='tasks'::regclass AND pg_get_constraintdef(oid) LIKE '%jsonb_typeof(quellen)%array%'").fetchone()
