"""Ways that use something up, or make something that only their answer carries, go with their caller: a page that is gone before the
transaction is committed leaves the old state (`telemetry::with_the_page`), as before the writes of a page ran to their end
(`telemetry::owned_writes`). The database takes its time over the new row, so the page can leave while the transaction is open."""
import json
import socket
import time
from urllib.parse import urlsplit

import pyotp
import pytest

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server  # noqa: F401
from test_woken_after_allowed import slow_inserts, until

pytestmark = pytest.mark.usefixtures("isolated_database")
PHRASE = "a sufficiently long test phrase"
ORIGIN = {"Origin": "http://testserver"}
SLOW = 3


def sleeping():
    """Some statement waits in the slow trigger: the request of the page has reached the database."""
    with connection() as db:
        return db.execute("SELECT 1 FROM pg_stat_activity "
                          "WHERE datname=current_database() AND wait_event='PgSleep'").fetchone() is not None


def leaves(server, path, body, headers):
    """The page sends a POST and goes away (the connection closes) as soon as the transaction waits in the database."""
    address = urlsplit(str(server.base_url))
    lines = {"Host": address.netloc, "Content-Type": "application/json", "Content-Length": str(len(body)), **headers}
    wire = f"POST {path} HTTP/1.1\r\n" + "".join(f"{key}: {value}\r\n" for key, value in lines.items()) + "\r\n"
    with socket.create_connection((address.hostname, address.port), timeout=5) as page:
        page.sendall(wire.encode() + body)
        assert until(sleeping), "the request never reached the database"
    time.sleep(SLOW + 1)


def codes_left(user):
    with connection() as db:
        return db.execute("SELECT count(*) AS n FROM recovery_codes WHERE user_id=%s", (user["id"],)).fetchone()["n"]


@pytest.mark.parametrize("path", ["/api/auth/login", "/api/auth/mobile/password"])
def test_a_recovery_code_is_not_used_up_by_a_sign_in_whose_page_has_gone(path, rust_server):
    client, user = account()
    headers = auth(client)
    secret = rust_server.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).json()["secret"]
    activated = rust_server.post("/api/security/totp/activate", json={"password": PHRASE, "code": pyotp.TOTP(secret).now()}, headers=headers)
    assert activated.status_code == 200
    codes = activated.json()["recovery_codes"]
    slow_inserts("sessions", SLOW)
    credentials = {"email": user["email"], "password": PHRASE}
    leaves(rust_server, path, json.dumps({**credentials, "code": codes[0]}).encode(), ORIGIN)
    assert codes_left(user) == len(codes), "a code was used up for a page that never got its session"
    # The same sign-in with the page staying uses its code up and gives the session: the code of the page that left still works.
    assert rust_server.post(path, json={**credentials, "code": codes[1]}, headers=ORIGIN).status_code == 200
    assert codes_left(user) == len(codes) - 1
    assert rust_server.post(path, json={**credentials, "code": codes[0]}, headers=ORIGIN).status_code == 200
    assert codes_left(user) == len(codes) - 2


def test_an_outpost_whose_page_has_gone_before_it_got_its_token_is_not_made(rust_server):
    client, user = account()
    slow_inserts("infrastructure_outposts", SLOW)

    def made():
        with connection() as db:
            return db.execute("SELECT name FROM infrastructure_outposts WHERE user_id=%s", (user["id"],)).fetchall()

    leaves(rust_server, "/api/infrastructure/outposts", json.dumps({"name": "Werk Nord"}).encode(), auth(client))
    assert made() == [], "an outpost was made whose token nobody received"
    # The name is free again, and the same request with the page staying makes it and shows the token once.
    kept = rust_server.post("/api/infrastructure/outposts", json={"name": "Werk Nord"}, headers=auth(client))
    assert kept.status_code == 200 and kept.json()["token"]
    assert [row["name"] for row in made()] == ["Werk Nord"]


def test_a_mobile_sign_in_whose_page_has_gone_while_its_device_is_bound_leaves_no_device_and_no_session(rust_server):
    """The session is committed before the device is bound, and the way is in a task of its own: a page that goes in between must not
    leave a device "Lumen Mobile" that no phone holds, nor the session it was bound to."""
    client, user = account()
    path = "/api/auth/mobile/password"
    credentials = {"email": user["email"], "password": PHRASE}

    def state():
        with connection() as db:
            return (db.execute("SELECT count(*) AS n FROM devices WHERE user_id=%s", (user["id"],)).fetchone()["n"],
                    db.execute("SELECT count(*) AS n FROM sessions WHERE user_id=%s", (user["id"],)).fetchone()["n"])

    devices, sessions = state()
    slow_inserts("devices", SLOW)
    leaves(rust_server, path, json.dumps(credentials).encode(), ORIGIN)
    assert state() == (devices, sessions), "a device was bound, or a session was kept, for a page that never got them"
    # The same sign-in with the page staying binds its device and gives its token.
    kept = rust_server.post(path, json=credentials, headers=ORIGIN)
    assert kept.status_code == 200 and kept.json()["revoke_token"]
    assert state() == (devices + 1, sessions + 1)


def test_a_password_link_is_not_made_for_an_administrator_whose_page_has_gone(rust_server):
    client, boss = account()
    _, person = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (boss["id"],))
    path = f"/api/people/{person['id']}/password-link"
    slow_inserts("people_history", SLOW)

    def state():
        with connection() as db:
            return [db.execute(f"SELECT count(*) AS n FROM {table} WHERE {column}=%s", (person["id"],)).fetchone()["n"]
                    for table, column in (("recovery_codes", "user_id"), ("people_history", "target_id"), ("notifications", "user_id"))]

    leaves(rust_server, path, b"", auth(client))
    assert state() == [0, 0, 0], "a link nobody received was made, logged or announced"
    kept = rust_server.post(path, headers=auth(client))
    assert kept.status_code == 200 and kept.json()["link"]
    assert state() == [1, 1, 1]
