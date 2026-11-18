from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from fastapi.testclient import TestClient
from gateway_app import app
from database import migrate, connection
from test_auth import account


def test_only_one_first_admin_in_fresh_database(monkeypatch):
    original = os.environ["LUMEN_DATABASE_URL"]
    # The disposable-database name the native owner accepts (see tests/test_rust_access.py).
    database = "lumen_case_" + uuid4().hex
    with psycopg.connect(original, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    try:
        monkeypatch.setenv("LUMEN_DATABASE_URL", make_conninfo(original, dbname=database))
        migrate()

        def setup(_):
            client = TestClient(app, client=(uuid4().hex, 50000), headers={"Origin": "http://testserver"})
            return client.post(
                "/api/auth/setup",
                json=dict(
                    email=uuid4().hex + "@test.invalid",
                    name="First",
                    password="long synthetic passphrase",
                    token=os.environ["LUMEN_SETUP_TOKEN"],
                ),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(setup, range(2)))
        assert sorted(r.status_code for r in results) == [200, 409]
        with connection() as db:
            assert db.execute("SELECT count(*) AS n FROM users WHERE admin").fetchone()["n"] == 1
            assert db.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 1
    finally:
        monkeypatch.setenv("LUMEN_DATABASE_URL", original)
        with psycopg.connect(original, autocommit=True) as db:
            db.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))


def test_invitation_race_and_expiry():
    admin, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    token = admin.post("/api/people/invitations", json={}).json()["token"]

    def accept(_):
        client = TestClient(app, client=(uuid4().hex, 50000), headers={"Origin": "http://testserver"})
        return client.post(
            "/api/auth/accept",
            json=dict(
                email=uuid4().hex + "@test.invalid",
                name="Guest",
                password="long synthetic passphrase",
                token=token,
            ),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, range(2)))
    assert sorted(r.status_code for r in results) == [200, 400]
    from database import digest

    token = admin.post("/api/people/invitations", json={}).json()["token"]
    with connection() as db:
        db.execute(
            "UPDATE invitations SET expires=now()-interval '1 second' WHERE token_hash=%s", (digest(token),)
        )
    assert accept(0).status_code == 400


def test_two_admins_cannot_disable_each_other_concurrently():
    a, ua = account()
    b, ub = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=ANY(%s)", ([ua["id"], ub["id"]],))

    def disable(pair):
        client, target = pair
        return client.post("/api/people/" + str(target) + "/disable").status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(disable, [(a, ub["id"]), (b, ua["id"])]))
    assert codes.count(200) == 1 and any(c in (401, 403) for c in codes)
