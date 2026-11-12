"""Native session lifecycle: stored formats, immediate revocation, budgets and CSRF."""
import re
import uuid

import httpx
from argon2 import PasswordHasher

from server.db import connection, migrate
from server.identity import create_user, digest, new_session
from test_rust_api import rust_server as rust_server

ORIGIN = {"Origin": "http://testserver"}
PHRASE = "a sufficiently long test phrase"


def peer(server, address):
    return httpx.Client(base_url=server.base_url, timeout=5, transport=httpx.HTTPTransport(local_address=address))


def browser(server, token, csrf):
    return {"Cookie": "lumen_session=" + token, "X-Lumen-CSRF": csrf, **ORIGIN}


def test_existing_sessions_stay_valid_and_revocation_is_immediate(rust_server):
    migrate()
    user = create_user(uuid.uuid4().hex + "@test.invalid", "Old", PHRASE)
    other = create_user(uuid.uuid4().hex + "@test.invalid", "Other", PHRASE)
    with connection() as db:
        token, csrf = new_session(db, user["id"])
        other_token, _ = new_session(db, other["id"])
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
        stored = db.execute("SELECT password_hash FROM users WHERE id=%s", (user["id"],)).fetchone()["password_hash"]
    # A session and hash written by the previous implementation authenticate unchanged.
    assert PasswordHasher().verify(stored, PHRASE)
    assert rust_server.get("/api/me", headers=browser(rust_server, token, csrf)).json()["user"]["id"] == str(user["id"])
    response = rust_server.post("/api/auth/login", json={"email": user["email"].upper(), "password": PHRASE}, headers=ORIGIN)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    fresh = re.match(r"lumen_session=([A-Za-z0-9_-]{64}); HttpOnly; Max-Age=604800; Path=/; SameSite=strict$", cookie).group(1)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", response.json()["csrf"])
    with connection() as db:
        row = db.execute("SELECT csrf,expires-created AS lifetime FROM sessions WHERE token_hash=%s", (digest(fresh),)).fetchone()
    assert row["csrf"] == response.json()["csrf"] and 6.99 < row["lifetime"].total_seconds() / 86400 <= 7.0001
    # The admin disables another account; its live session ends before the next request.
    assert rust_server.get("/api/people", headers=browser(rust_server, other_token, "")).status_code == 403
    assert rust_server.get("/api/me", headers=browser(rust_server, other_token, "")).status_code == 200
    assert rust_server.post("/api/people/" + str(other["id"]) + "/disable", headers=browser(rust_server, token, csrf)).json() == {"ok": True}
    assert rust_server.get("/api/me", headers=browser(rust_server, other_token, "")).status_code == 401
    assert rust_server.post("/api/auth/login", json={"email": other["email"], "password": PHRASE}, headers=ORIGIN).status_code == 401
    # CSRF and origin are checked before a session is revoked.
    assert rust_server.post("/api/auth/logout", headers={**browser(rust_server, token, csrf), "X-Lumen-CSRF": "x"}).status_code == 403
    assert rust_server.post("/api/auth/logout", headers={**browser(rust_server, token, csrf), "Origin": "https://evil.test"}).status_code == 403
    out = rust_server.post("/api/auth/logout", headers=browser(rust_server, token, csrf))
    assert out.status_code == 200 and "Max-Age=0" in out.headers["set-cookie"]
    assert rust_server.get("/api/me", headers=browser(rust_server, token, csrf)).status_code == 401


def test_login_budget_dummy_hash_and_new_password_format(rust_server):
    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    user = create_user(email, "Budget", PHRASE)
    with peer(rust_server, "127.31.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        assert client.post("/api/auth/login", json={"email": email, "password": "wrong"}, headers=ORIGIN).json() == {"detail": "Anmeldung fehlgeschlagen."}
        unknown = client.post("/api/auth/login", json={"email": "nobody-" + email, "password": "wrong"}, headers=ORIGIN)
        assert unknown.status_code == 401 and unknown.json() == {"detail": "Anmeldung fehlgeschlagen."}
        assert client.post("/api/auth/login", json={"email": "no-at-sign", "password": "x"}, headers=ORIGIN).json() == {"detail": "Bitte prüfe deine Eingaben."}
        assert client.post("/api/auth/login", json={"email": email, "password": PHRASE}).status_code == 403
        codes = [client.post("/api/auth/login", json={"email": email, "password": "wrong"}, headers=ORIGIN).status_code for _ in range(9)]
        assert codes == [401] * 9
        # Validation and origin failures are not counted; the eleventh counted try is refused even when correct.
        assert client.post("/api/auth/login", json={"email": email, "password": PHRASE}, headers=ORIGIN).status_code == 429
    with peer(rust_server, "127.32.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        assert client.post("/api/auth/login", json={"email": email, "password": PHRASE}, headers=ORIGIN).status_code == 200
        with connection() as db:
            db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
        csrf = client.post("/api/auth/login", json={"email": email, "password": PHRASE}, headers=ORIGIN).json()["csrf"]
        invite = client.post("/api/people/invitations", headers={**ORIGIN, "X-Lumen-CSRF": csrf})
        token = invite.json()["token"]
        guest = uuid.uuid4().hex + "@test.invalid"
        body = {"token": token, "email": guest, "name": "  Guest  ", "password": "another long test phrase"}
        assert client.post("/api/auth/accept", json={**body, "password": "short"}, headers=ORIGIN).status_code == 400
        assert client.post("/api/auth/accept", json=body, headers=ORIGIN).status_code == 200
        assert client.post("/api/auth/accept", json=body, headers=ORIGIN).json() == {"detail": "Einladung ungültig oder abgelaufen."}
    with connection() as db:
        saved = db.execute("SELECT name,password_hash FROM users WHERE email=%s", (guest,)).fetchone()
    assert saved["name"] == "Guest" and saved["password_hash"].startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert PasswordHasher().verify(saved["password_hash"], "another long test phrase")


def test_paired_sessions_keep_their_route_grants(rust_server):
    from test_mobile_scopes import paired_mobile

    owner, user, mobile, device = paired_mobile()
    assert mobile.get("/api/mobile/catalog?client=3").json()["version"] == 3
    assert mobile.get("/api/mobile/catalog?client=4").status_code == 422
    assert mobile.get("/api/health").json() == {"detail": "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben."}
    assert mobile.post("/api/auth/mobile/enrol").status_code == 403
    receipt = mobile.post("/api/auth/mobile/revocation").json()["revoke_token"]
    assert owner.post("/api/auth/mobile/revocation").json() == {"detail": "Eine mobile Geräteverbindung wird benötigt."}
    # The revoke receipt ends the phone connection without a session cookie.
    assert httpx.post(str(rust_server.base_url) + "/api/auth/mobile/revoke", json={"token": receipt}, headers=ORIGIN).json() == {"ok": True}
    assert mobile.get("/api/me").status_code == 401
    with connection() as db:
        assert db.execute("SELECT revoked FROM devices WHERE id=%s", (device,)).fetchone()["revoked"]
