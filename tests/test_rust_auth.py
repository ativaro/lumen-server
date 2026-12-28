"""Native session lifecycle: stored formats, immediate revocation, budgets and CSRF."""
import os
import re
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import psycopg
import pytest
from argon2 import PasswordHasher

from database import connection, migrate
from accounts import create_user, new_session
from database import digest
from test_rust_api import rust_server as rust_server

ORIGIN = {"Origin": "http://testserver"}
PHRASE = "a sufficiently long test phrase"


def peer(server, address):
    return httpx.Client(base_url=server.base_url, timeout=5, transport=httpx.HTTPTransport(local_address=address))


def browser(server, token, csrf):
    return {"Cookie": "lumen_session=" + token, "X-Lumen-CSRF": csrf, **ORIGIN}


def refused_code(secret):
    """A six-digit code that no step the server can check during the request gives: the steps -1, 0
    and +1 around now and the next one, should the step change while the request runs."""
    import time
    import pyotp

    near = {pyotp.TOTP(secret).at(time.time(), counter_offset=offset) for offset in (-1, 0, 1, 2)}
    return next(code for code in ("000000", "111111", "222222", "333333", "444444") if code not in near)


def matching_steps(secret, code, before):
    """For an unexpected 200: the steps, relative to the step at `before`, whose code this is. Empty
    means that no window can have matched: a server fault, not a coincidence."""
    import pyotp

    return [offset for offset in (-1, 0, 1, 2) if pyotp.TOTP(secret).at(before, counter_offset=offset) == code]


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_page_must_still_speak_for_the_account_it_opened(rust_server, method):
    migrate()
    user = create_user(uuid.uuid4().hex + "@test.invalid", "Page", PHRASE)
    with connection() as db:
        headers = browser(rust_server, *new_session(db, user["id"]))
    path = "/api/me" if method == "GET" else "/api/auth/logout"
    for wrong in (str(uuid.uuid4()), "", "invalid"):
        assert rust_server.request(method, path, headers=headers | {"X-Lumen-Account": wrong}).status_code == 412
    same = headers | {"X-Lumen-Account": str(user["id"])}
    assert rust_server.get("/api/me", headers=headers).status_code == 200
    assert rust_server.post("/api/auth/logout", headers=same | {"X-Lumen-CSRF": ""}).status_code == 403
    assert rust_server.request(method, path, headers=same).status_code == 200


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


def test_only_failed_sign_ins_count_and_a_lock_lasts_its_window(rust_server):
    import pyotp

    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    user = create_user(email, "Often", PHRASE)
    address = "127.34.0.%d" % (uuid.uuid4().int % 200 + 2)
    right, wrong = {"email": email, "password": PHRASE}, {"email": email, "password": "wrong"}
    with peer(rust_server, address) as client:
        post = lambda body: client.post("/api/auth/login", json=body, headers=ORIGIN).status_code
        # Twelve correct sign-ins in a row: each clears its own count, none is refused.
        assert [post(right) for _ in range(12)] == [200] * 12
        assert attempts(address, email) is None
        # Nine failures, one success, nine failures: the success clears the count, nothing locks.
        assert [post(wrong) for _ in range(9)] == [401] * 9
        assert post(right) == 200 and attempts(address, email) is None
        assert [post(wrong) for _ in range(9)] == [401] * 9
        assert attempts(address, email) == 9
        # The tenth failure fills the budget; the eleventh try is refused, even with the right password,
        # and the answer does not tell whether the password was right.
        assert post(wrong) == 401
        locked = client.post("/api/auth/login", json=right, headers=ORIGIN)
        assert locked.status_code == 429 and locked.json() == {"detail": "Zu viele Versuche. Bitte in zehn Minuten erneut versuchen."}
        assert post(wrong) == 429 and attempts(address, email) == 12
        # Only the end of the window lifts the lock; then the right password signs in again.
        with connection() as db:
            db.execute("UPDATE login_limits SET until=now()-interval '1 second' WHERE key=%s", (digest("account:" + address + ":" + email),))
        assert post(right) == 200 and attempts(address, email) is None
    # The right password with a wrong second factor is a failed sign-in.
    with connection() as db:
        token, csrf = new_session(db, user["id"])
    headers = browser(rust_server, token, csrf)
    secret = rust_server.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).json()["secret"]
    code = pyotp.TOTP(secret).now()
    activated = rust_server.post("/api/security/totp/activate", json={"password": PHRASE, "code": code}, headers=headers)
    assert activated.status_code == 200
    other = "127.35.0.%d" % (uuid.uuid4().int % 200 + 2)
    with peer(rust_server, other) as client:
        assert client.post("/api/auth/login", json={**right, "code": refused_code(secret)}, headers=ORIGIN).status_code == 401
        assert attempts(other, email) == 1
        # The code used for activation cannot be replayed; a recovery code completes the sign-in.
        assert client.post("/api/auth/login", json={**right, "code": code}, headers=ORIGIN).status_code == 401
        assert attempts(other, email) == 2
        assert client.post("/api/auth/login", json={**right, "code": activated.json()["recovery_codes"][0]}, headers=ORIGIN).status_code == 200
        assert attempts(other, email) is None


def test_many_people_sign_in_at_once_from_one_address_and_only_failures_use_it_up(rust_server):
    from concurrent.futures import ThreadPoolExecutor

    migrate()
    people = [create_user(uuid.uuid4().hex + "@test.invalid", "Colleague", PHRASE)["email"] for _ in range(20)]
    address = "127.38.0.%d" % (uuid.uuid4().int % 200 + 2)

    def sign_in(email, password=PHRASE):
        with peer(rust_server, address) as client:
            client.timeout = 40  # A turn can take a while: two checks run at once.
            return client.post("/api/auth/login", json={"email": email, "password": password}, headers=ORIGIN)

    def used():
        with connection() as db:
            return db.execute("SELECT attempts FROM login_limits WHERE key=%s", (digest("ip:" + address),)).fetchone()["attempts"]

    # All at the same moment: they wait their turn, and none of them uses up anything of the shared address.
    with ThreadPoolExecutor(len(people)) as pool:
        answers = list(pool.map(sign_in, people))
    assert [answer.status_code for answer in answers] == [200] * 20, [answer.text for answer in answers if answer.status_code != 200]
    assert used() == 0
    # Failures are counted as before, also with sign-ins that succeed between them.
    assert [sign_in(people[0], "wrong").status_code for _ in range(3)] == [401] * 3
    assert sign_in(people[1]).status_code == 200 and used() == 3
    # And the address is closed after its hundred, whoever comes then.
    with connection() as db:
        db.execute("UPDATE login_limits SET attempts=99 WHERE key=%s", (digest("ip:" + address),))
    assert sign_in(people[2], "wrong").status_code == 401 and used() == 100
    assert sign_in(people[1]).status_code == 429


def address_attempts(address):
    with connection() as db:
        row = db.execute("SELECT attempts FROM login_limits WHERE key=%s", (digest("ip:" + address),)).fetchone()
    return row["attempts"] if row else 0


def test_many_invitations_are_accepted_from_one_address_and_only_refused_ones_use_it_up(rust_server):
    migrate()
    admin = create_user(uuid.uuid4().hex + "@test.invalid", "Admin", PHRASE)
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (admin["id"],))
        headers = browser(rust_server, *new_session(db, admin["id"]))
    office = "127.39.0.%d" % (uuid.uuid4().int % 100 + 2)
    with peer(rust_server, office) as client:
        def invitations(count):
            return [rust_server.post("/api/people/invitations", headers=headers).json()["token"] for _ in range(count)]

        def accept(token):
            person = {"token": token, "email": uuid.uuid4().hex + "@test.invalid", "name": "New", "password": PHRASE}
            return client.post("/api/auth/accept", json=person, headers=ORIGIN).status_code

        # Twelve people accept their invitation from the same address: nothing of it is used up.
        assert [accept(token) for token in invitations(12)] == [200] * 12
        assert address_attempts(office) == 0 and attempts(office, "invite") == 0
        # Refused ones are counted as before, and one that succeeds between them clears none of them.
        spare = invitations(2)
        assert [accept("nobody") for _ in range(9)] == [400] * 9
        assert accept(spare[0]) == 200 and attempts(office, "invite") == 9 and address_attempts(office) == 9
        assert accept("nobody") == 400 and accept(spare[1]) == 429


def test_many_phones_pair_from_one_address_and_only_failed_or_repeated_scans_use_it_up(rust_server):
    migrate()
    people = [create_user(uuid.uuid4().hex + "@test.invalid", "Colleague", PHRASE) for _ in range(2)]
    with connection() as db:
        sessions = [browser(rust_server, *new_session(db, person["id"])) for person in people]
    office = "127.39.0.%d" % (uuid.uuid4().int % 100 + 110)
    with peer(rust_server, office) as client:
        def code(headers):
            made = client.post("/api/auth/mobile", json={}, headers=headers)
            assert made.status_code == 200, made.text
            return {"token": made.json()["token"], "verifier": uuid.uuid4().hex * 2}

        def scan(body):
            return client.post("/api/auth/mobile/claim", json=body, headers=ORIGIN).status_code

        # Twelve phones, six codes for each of two people: neither making nor scanning uses anything up.
        for headers in sessions:
            for _ in range(6):
                phone = code(headers)
                assert scan(phone) == 200
        assert address_attempts(office) == 0 and attempts(office, "mobile-claim") == 0
        # A person's own codes stay counted: ten in ten minutes.
        assert attempts(office, "mobile:" + str(people[0]["id"])) == 6
        # The same code asked again, with the same or another proof, and unknown codes count as before.
        assert scan(phone) == 200 and attempts(office, "mobile-claim") == 1
        assert scan({**phone, "verifier": "0" * 64}) == 409 and attempts(office, "mobile-claim") == 2
        assert [scan({**phone, "token": "A" * 43}) for _ in range(8)] == [410] * 8
        assert attempts(office, "mobile-claim") == 10 and address_attempts(office) == 10
        assert scan(code(sessions[1])) == 429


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


def test_second_factor_formats_stay_compatible_with_python_values(rust_server):
    import time
    import pyotp
    from service_keys import cipher

    migrate()
    user = create_user(uuid.uuid4().hex + "+x@test.invalid", "Second", PHRASE)
    address = "127.33.0.%d" % (uuid.uuid4().int % 200 + 2)
    with connection() as db:
        token, csrf = new_session(db, user["id"])
    with peer(rust_server, address) as client:
        headers = browser(rust_server, token, csrf)
        assert client.get("/api/security", headers=headers).json() == {"two_factor": False, "codes": 0, "log": []}
        assert client.post("/api/security/totp/start", json={"password": "wrong"}, headers=headers).json() == {"detail": "Passwort stimmt nicht."}
        start = client.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).json()
        secret = start["secret"]
        assert re.fullmatch(r"[A-Z2-7]{32}", secret)
        assert start["uri"] == pyotp.TOTP(secret).provisioning_uri(name=user["email"], issuer_name="Lumen Server")
        with connection() as db:
            stored = db.execute("SELECT totp_pending FROM users WHERE id=%s", (user["id"],)).fetchone()["totp_pending"]
            key = digest("account:" + address + ":security:" + str(user["id"]))
            assert db.execute("SELECT attempts FROM login_limits WHERE key=%s", (key,)).fetchone()["attempts"] == 2
        # The native writer uses the Python Fernet key derivation; Python reads the pending secret back.
        assert cipher().decrypt(stored.encode()).decode() == secret
        assert client.post("/api/security/totp/activate", json={"password": PHRASE, "code": refused_code(secret)}, headers=headers).status_code == 400
        codes = client.post("/api/security/totp/activate", json={"password": PHRASE, "code": pyotp.TOTP(secret).now()}, headers=headers).json()["recovery_codes"]
        assert len(codes) == 8 and all(re.fullmatch(r"[0-9A-F]{24}", code) for code in codes)
        assert client.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).status_code == 409
        assert client.get("/api/security", headers=headers).json()["two_factor"] is True
    with connection() as db:
        row = db.execute("SELECT totp_cipher,totp_counter FROM users WHERE id=%s", (user["id"],)).fetchone()
        hashes = {r["code_hash"] for r in db.execute("SELECT code_hash FROM recovery_codes WHERE user_id=%s", (user["id"],)).fetchall()}
    assert cipher().decrypt(row["totp_cipher"].encode()).decode() == secret
    assert abs(row["totp_counter"] - int(time.time()) // 30) <= 1 and hashes == {digest(code) for code in codes}
    # A Python-written secret and recovery hash are accepted natively; the replay counter holds.
    python_secret = pyotp.random_base32()
    with connection() as db:
        db.execute("UPDATE users SET totp_cipher=%s,totp_counter=-1 WHERE id=%s", (cipher().encrypt(python_secret.encode()).decode(), user["id"]))
    with peer(rust_server, "127.34.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        login = {"email": user["email"], "password": PHRASE, "code": pyotp.TOTP(python_secret).now()}
        assert client.post("/api/auth/login", json=login, headers=ORIGIN).status_code == 200
        assert client.post("/api/auth/login", json=login, headers=ORIGIN).status_code == 401
        assert client.post("/api/auth/login", json={**login, "code": codes[0].lower()}, headers=ORIGIN).status_code == 200
        recover = {"email": user["email"].upper(), "code": " " + codes[1].lower(), "password": "a recovered long phrase"}
        assert client.post("/api/auth/recover", json={**recover, "code": "0" * 24}, headers=ORIGIN).json() == {"detail": "Wiederherstellung nicht möglich. Eingaben prüfen."}
        assert client.post("/api/auth/recover", json=recover).status_code == 403
        assert client.post("/api/auth/recover", json=recover, headers=ORIGIN).json() == {"ok": True}
        assert client.get("/api/me", headers=browser(rust_server, token, csrf)).status_code == 401
    with connection() as db:
        row = db.execute("SELECT password_hash,totp_cipher,totp_pending,totp_counter FROM users WHERE id=%s", (user["id"],)).fetchone()
        assert db.execute("SELECT count(*) AS n FROM recovery_codes WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0
    assert (row["totp_cipher"], row["totp_pending"], row["totp_counter"]) == (None, None, -1)
    assert PasswordHasher().verify(row["password_hash"], "a recovered long phrase")


def test_second_factor_routes_refuse_paired_sessions(rust_server):
    from test_desktop_app_session import connect
    from test_mobile_scopes import paired_mobile

    _, _, mobile, _ = paired_mobile()
    assert mobile.get("/api/security").json() == {"detail": "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben."}
    desktop = connect()[4]
    assert desktop.post("/api/security/totp/start", json={"password": PHRASE}).json() == {"detail": "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben."}


def forwarded_server(monkeypatch, request, trusted):
    """A native API started with (or without) the one trusted gateway address."""
    if trusted:
        monkeypatch.setenv("FORWARDED_ALLOW_IPS", trusted)
    else:
        monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    return request.getfixturevalue("rust_server")


def attempts(address, subject):
    with connection() as db:
        row = db.execute("SELECT attempts FROM login_limits WHERE key=%s", (digest("account:" + address + ":" + subject),)).fetchone()
    return row and row["attempts"]


def test_login_budgets_follow_the_trusted_gateway_client(monkeypatch, request, tmp_path):
    import ipaddress

    gateway = "127.40.%d.%d" % (uuid.uuid4().int % 250 + 1, uuid.uuid4().int % 200 + 2)
    server = forwarded_server(monkeypatch, request, gateway)
    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    create_user(email, "Gateway", PHRASE)
    first, second, third = (str(ipaddress.IPv6Address(0x20010DB8 << 96 | uuid.uuid4().int % 2**64)) for _ in range(3))
    wrong = {"email": email, "password": "wrong"}

    def login(client, path, xff):
        headers = httpx.Headers([*ORIGIN.items(), *(("X-Forwarded-For", value) for value in xff)])
        return client.post(path, json=wrong, headers=headers).status_code

    with peer(server, gateway) as proxy:
        # Two clients behind the gateway count separately: one exhausted budget does not refuse the other.
        assert login(proxy, "/api/auth/login", [first]) == 401
        assert login(proxy, "/api/auth/login", ["203.0.113.7, " + second]) == 401
        assert attempts(first, email) == attempts(second, email) == 1 and attempts(gateway, email) is None
        with connection() as db:
            db.execute("UPDATE login_limits SET attempts=10 WHERE key=%s", (digest("account:" + first + ":" + email),))
        assert login(proxy, "/api/auth/login", [first]) == 429
        assert login(proxy, "/api/auth/login", [second]) == 401
        # Mobile password login uses the same client address.
        assert login(proxy, "/api/auth/mobile/password", [third]) == 401
        assert attempts(third, email) == 1
        # Malformed, list-with-garbage, port-suffixed and repeated headers never widen: they count on the gateway.
        for xff in (["not-an-ip"], [first + ","], ["192.0.2.1:443"], ["", third], [first, second], []):
            assert login(proxy, "/api/auth/login", xff) == 401
        assert login(proxy, "/api/auth/mobile/password", [first, third]) == 401
        assert attempts(gateway, email) == 7 and attempts(third, email) == 1
        recover = {"email": email, "code": "0" * 24, "password": PHRASE}
        assert proxy.post("/api/auth/recover", json=recover, headers={**ORIGIN, "X-Forwarded-For": second}).status_code == 403
        assert attempts(second, "recover:" + email) == 1
    untrusted = "127.41.%d.%d" % (uuid.uuid4().int % 250 + 1, uuid.uuid4().int % 200 + 2)
    with peer(server, untrusted) as client:
        # A spoofed header from anyone but the gateway is ignored, for both login forms.
        assert login(client, "/api/auth/login", [third]) == 401
        assert login(client, "/api/auth/mobile/password", [third]) == 401
        assert attempts(untrusted, email) == 2 and attempts(third, email) == 1
    assert "warning: FORWARDED_ALLOW_IPS" not in (tmp_path / "rust.log").read_text()


def test_without_trusted_gateway_every_forwarded_header_is_ignored(monkeypatch, request, tmp_path):
    server = forwarded_server(monkeypatch, request, None)
    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    address = "127.42.%d.%d" % (uuid.uuid4().int % 250 + 1, uuid.uuid4().int % 200 + 2)
    with peer(server, address) as client:
        for path in ("/api/auth/login", "/api/auth/mobile/password"):
            response = client.post(path, json={"email": email, "password": "wrong"}, headers={**ORIGIN, "X-Forwarded-For": "198.51.100.23"})
            assert response.status_code == 401
    assert attempts(address, email) == 2 and attempts("198.51.100.23", email) is None
    assert (tmp_path / "rust.log").read_text().count("warning: FORWARDED_ALLOW_IPS is not one proxy IP address") == 1


def test_a_code_wrong_in_every_window_is_refused_400_times_with_fresh_secrets(rust_server):
    import time

    migrate()
    user = create_user(uuid.uuid4().hex + "@test.invalid", "Window", PHRASE)
    with connection() as db:
        # A cheap hash of the same phrase keeps 800 password checks quick; the server reads its parameters.
        cheap = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(PHRASE)
        db.execute("UPDATE users SET password_hash=%s WHERE id=%s", (cheap, user["id"]))
        token, csrf = new_session(db, user["id"])
    headers, secrets = browser(rust_server, token, csrf), set()
    for n in range(400):
        # Each round its own peer: start and activate count against the budget of peer and account.
        with peer(rust_server, "127.36.%d.%d" % (n // 200, n % 200 + 2)) as client:
            secret = client.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).json()["secret"]
            code, before = refused_code(secret), time.time()
            status = client.post("/api/security/totp/activate", json={"password": PHRASE, "code": code}, headers=headers).status_code
            assert status == 400, "round %d: answer %d; steps relative to the request whose code it is: %s" % (n, status, matching_steps(secret, code, before))
        secrets.add(secret)
    assert len(secrets) == 400
    with connection() as db:
        rows = db.execute("SELECT event,accepted,matched_window FROM second_factor_log WHERE user_id=%s", (user["id"],)).fetchall()
    assert rows == [{"event": "activate", "accepted": False, "matched_window": None}] * 400


def test_second_factor_log_holds_result_and_window_never_a_code(rust_server):
    import json
    import time

    import psycopg
    import pyotp
    import pytest

    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    user = create_user(email, "Log", PHRASE)
    other = create_user(uuid.uuid4().hex + "@test.invalid", "Other", PHRASE)
    admin = create_user(uuid.uuid4().hex + "@test.invalid", "Admin", PHRASE, admin=True)
    with connection() as db:
        token, csrf = new_session(db, user["id"])
        other_token, other_csrf = new_session(db, other["id"])
    headers, login = browser(rust_server, token, csrf), {"email": email, "password": PHRASE}
    with peer(rust_server, "127.37.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        secret = client.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).json()["secret"]
        totp = pyotp.TOTP(secret)
        assert client.post("/api/security/totp/activate", json={"password": PHRASE, "code": refused_code(secret)}, headers=headers).status_code == 400
        if time.time() % 30 > 20:
            time.sleep(30.5 - time.time() % 30)  # the steps below then stay within one server step
        ahead = totp.at(time.time(), counter_offset=1)
        activated = client.post("/api/security/totp/activate", json={"password": PHRASE, "code": ahead}, headers=headers)
        assert activated.status_code == 200
        codes = activated.json()["recovery_codes"]
        # The used step is the matched one: the next step's code that set up the factor does not sign in again.
        assert client.post("/api/auth/login", json={**login, "code": ahead}, headers=ORIGIN).status_code == 401
        with connection() as db:
            assert db.execute("SELECT totp_counter FROM users WHERE id=%s", (user["id"],)).fetchone()["totp_counter"] == int(time.time()) // 30 + 1
            db.execute("UPDATE users SET totp_counter=-1 WHERE id=%s", (user["id"],))
        behind = totp.at(time.time(), counter_offset=-1)
        assert client.post("/api/auth/login", json={**login, "code": behind}, headers=ORIGIN).status_code == 200
        # The same code again in its window is refused (replay at sign-in); so is a used recovery code.
        assert client.post("/api/auth/login", json={**login, "code": behind}, headers=ORIGIN).status_code == 401
        assert client.post("/api/auth/login", json={**login, "code": codes[0]}, headers=ORIGIN).status_code == 200
        assert client.post("/api/auth/login", json={**login, "code": codes[0]}, headers=ORIGIN).status_code == 401
        # A first step without a code is no check and leaves no row.
        assert client.post("/api/auth/login", json=login, headers=ORIGIN).status_code == 401
        state = client.get("/api/security", headers=headers).json()
        recover = {"email": email, "code": codes[1], "password": "a recovered long phrase"}
        assert client.post("/api/auth/recover", json=recover, headers=ORIGIN).json() == {"ok": True}
    expected = [("activate", False, None), ("activate", True, 1), ("sign_in", False, None), ("sign_in", True, -1),
                ("sign_in", False, None), ("recovery_code", True, None), ("recovery_code", False, None)]
    assert state["two_factor"] is True
    assert [(entry["event"], entry["accepted"], entry["window"]) for entry in reversed(state["log"])] == expected
    assert all(set(entry) == {"at", "event", "accepted", "window"} for entry in state["log"])
    with connection() as db:
        columns = [row["column_name"] for row in db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='second_factor_log' ORDER BY ordinal_position").fetchall()]
        rows = db.execute("SELECT * FROM second_factor_log WHERE user_id=%s ORDER BY created,id", (user["id"],)).fetchall()
    # Account, time, event, result and window: no column can hold a code or a secret, and none does.
    assert columns == ["id", "user_id", "created", "event", "accepted", "matched_window"]
    assert [(row["event"], row["accepted"], row["matched_window"]) for row in rows] == expected + [("disable", True, None)]
    stored = json.dumps(rows, default=str)
    assert secret not in stored and not any(code in stored for code in codes)
    # Row level security: the own account and administrators read the rows, another account does not,
    # and the app role cannot write them.
    count = "SELECT count(*) AS n FROM second_factor_log WHERE user_id=%s"
    for reader, seen in ((user, 8), (other, 0), (admin, 8)):
        with connection(reader["id"]) as db:
            assert db.execute(count, (user["id"],)).fetchone()["n"] == seen
    with connection(user["id"]) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("INSERT INTO second_factor_log(user_id,event,accepted) VALUES (%s,'activate',false)", (user["id"],))
    assert rust_server.get("/api/security", headers=browser(rust_server, other_token, other_csrf)).json() == {"two_factor": False, "codes": 0, "log": []}


def test_a_new_password_ends_her_other_sign_ins_and_keeps_her_own(rust_server):
    migrate()
    email, new = uuid.uuid4().hex + "@test.invalid", "a completely different long phrase"
    user = create_user(email, "Change", PHRASE)
    bearer = uuid.uuid4().hex
    with connection() as db:
        token, csrf = new_session(db, user["id"])
        other, other_csrf = new_session(db, user["id"])
        db.execute("INSERT INTO devices(id,user_id,name,token_hash,capabilities) VALUES (%s,%s,'Computer',%s,ARRAY['notes'])",
                   (uuid.uuid4(), user["id"], digest(bearer)))
        # The code of a password link that is still open.
        db.execute("INSERT INTO recovery_codes VALUES (%s,%s,now()+interval '1 hour')", (user["id"], digest("A" * 24)))
    # Somebody else who knows the password keeps a way back in: a code and an unconfirmed computer.
    theirs = browser(rust_server, other, other_csrf)
    kept = rust_server.post("/api/security/recovery-codes", json={"password": PHRASE}, headers=theirs).json()["recovery_codes"][0]
    pairing = start_pairing(rust_server, theirs)
    me = lambda session: rust_server.get("/api/me", headers=browser(rust_server, session, "")).status_code
    computer = lambda: rust_server.get("/bridge/me", headers={"Authorization": "Bearer " + bearer}).status_code
    with peer(rust_server, "127.40.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        paired = client.post("/api/auth/mobile/password", json={"email": email, "password": PHRASE}, headers=ORIGIN)
        phone = paired.cookies["lumen_session"]
        client.cookies.clear()
        change = lambda body: client.post("/api/security/password", json=body, headers=browser(rust_server, token, csrf))
        assert change({"password": "wrong", "new_password": new}).json() == {"detail": "Passwort stimmt nicht."}
        assert change({"password": PHRASE, "new_password": "short"}).status_code == 422
        assert (me(other), me(phone), computer()) == (200, 200, 200), "a refused change ends nothing"
        assert change({"password": PHRASE, "new_password": new}).json() == {"ok": True}
        # Her own sign-in stays; the other browser and the phone end. A paired computer hangs on its pairing.
        assert (me(token), me(other), me(phone), computer()) == (200, 401, 401, 200)
        assert client.post("/api/auth/login", json={"email": email, "password": PHRASE}, headers=ORIGIN).status_code == 401
        assert client.post("/api/auth/login", json={"email": email, "password": new}, headers=ORIGIN).status_code == 200
        for code in (kept, "A" * 24):
            taken = {"email": email, "code": code, "password": "chosen by somebody else"}
            assert client.post("/api/auth/recover", json=taken, headers=ORIGIN).status_code == 403
        assert client.post("/bridge/pairings/approve", json=pairing).status_code == 410
    with connection() as db:
        devices = db.execute("SELECT kind,revoked FROM devices WHERE user_id=%s ORDER BY kind", (user["id"],)).fetchall()
        assert db.execute("SELECT count(*) AS n FROM recovery_codes WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0
    assert [(d["kind"], d["revoked"]) for d in devices] == [("desktop", False), ("mobile", True)]


def start_pairing(server, headers):
    """What a signed-in browser leaves open for five minutes until a computer confirms it."""
    started = server.post("/api/device-pairings", json={"name": "Not confirmed yet"}, headers=headers).json()
    return {"id": started["id"], "code": started["code"]}


def test_a_new_password_leaves_the_window_of_her_paired_computer_open(rust_server):
    from test_desktop_app_session import RENEW, connect

    owner, _, _, computer, window, _, _ = connect()
    change = {"password": PHRASE, "new_password": "a completely different long phrase"}
    assert owner.post("/api/security/password", json=change).status_code == 200
    assert window.get("/api/me").status_code == 200
    renewal = {"app": "notes", "session_hash": digest(window.cookies.get("lumen_session"))}
    assert computer.post(RENEW, json=renewal).status_code == 200


def test_with_a_second_factor_a_new_code_takes_that_factor_too(rust_server):
    import pyotp

    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    user = create_user(email, "Two factors", PHRASE)
    with connection() as db:
        token, csrf = new_session(db, user["id"])
    headers = browser(rust_server, token, csrf)
    secret = rust_server.post("/api/security/totp/start", json={"password": PHRASE}, headers=headers).json()["secret"]
    activate = {"password": PHRASE, "code": pyotp.TOTP(secret).now()}
    codes = rust_server.post("/api/security/totp/activate", json=activate, headers=headers).json()["recovery_codes"]
    kept = lambda: rust_server.get("/api/security", headers=headers).json()["codes"]
    with peer(rust_server, "127.42.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        make = lambda **factor: client.post("/api/security/recovery-codes", json={"password": PHRASE, **factor}, headers=headers)
        for factor in ({}, {"code": refused_code(secret)}):
            refused = make(**factor)
            assert (refused.status_code, refused.json()) == (400, {"detail": "Zweiten Faktor oder Wiederherstellungscode prüfen."})
        assert kept() == 8
        # The step that activated the factor is used up; forget it instead of waiting for the next one.
        with connection() as db:
            db.execute("UPDATE users SET totp_counter=-1 WHERE id=%s", (user["id"],))
        now = pyotp.TOTP(secret).now()
        assert make(code=now).status_code == 200 and kept() == 9
        assert make(code=now).status_code == 400, "a code counts once"
        # A kept code stands in for the app, and is used up as at a sign-in.
        assert make(code=codes[0]).status_code == 200 and kept() == 9
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM second_factor_log WHERE user_id=%s AND NOT accepted", (user["id"],)).fetchone()["n"] >= 1


def test_a_recovery_code_without_a_second_factor_sets_a_new_password(rust_server):
    migrate()
    email, new = uuid.uuid4().hex + "@test.invalid", "a recovered long passphrase"
    user = create_user(email, "Password only", PHRASE)
    with connection() as db:
        token, csrf = new_session(db, user["id"])
    headers = browser(rust_server, token, csrf)
    with peer(rust_server, "127.41.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
        kept = lambda: client.get("/api/security", headers=headers).json()["codes"]
        make = lambda password: client.post("/api/security/recovery-codes", json={"password": password}, headers=headers)
        assert kept() == 0
        assert make("wrong").json() == {"detail": "Passwort stimmt nicht."}
        first, second = (make(PHRASE).json()["recovery_codes"] for _ in range(2))
        assert len(first) == len(second) == 1 and first != second
        assert re.fullmatch(r"[0-9A-F]{24}", first[0])
        assert kept() == 2, "a new code leaves the earlier ones valid"
        pairing = start_pairing(rust_server, headers)
        # Whoever forgot the password has often tried it ten times before reaching for the code.
        guess = lambda: client.post("/api/auth/login", json={"email": email, "password": "a forgotten guess"}, headers=ORIGIN).status_code
        assert [guess() for _ in range(10)] == [401] * 10
        client.cookies.clear()
        body = {"email": email, "code": first[0], "password": new}
        assert client.post("/api/auth/recover", json=body, headers=ORIGIN).json() == {"ok": True}
        assert client.get("/api/me", headers=headers).status_code == 401
        assert client.post("/api/auth/login", json={"email": email, "password": new}, headers=ORIGIN).status_code == 200
        assert client.post("/bridge/pairings/approve", json=pairing).status_code == 410
    with connection() as db:
        # There was no second factor to switch off, so none is written into its log.
        assert db.execute("SELECT count(*) AS n FROM second_factor_log WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0


def test_the_server_command_gives_a_link_that_works_once_and_for_an_hour(isolated_database, rust_server):
    import pyotp
    from native_worker import binary
    from service_keys import cipher

    backend = binary()

    def command(*arguments, **more):
        return subprocess.run([backend, "password-link", *arguments], env={**rust_server.rust_env, **more},
                              capture_output=True, text=True, timeout=30)

    def link(*arguments, **more):
        done = command(*arguments, **more)
        assert done.returncode == 0, done.stderr
        return re.search(r"^http://testserver/#recover=([0-9A-F]{24})$", done.stdout, re.M).group(1), done.stdout

    def use(user, code):
        body = {"email": user["email"], "code": code, "password": "a password set by the link"}
        return rust_server.post("/api/auth/recover", json=body, headers=ORIGIN).status_code

    def codes(user):
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM recovery_codes WHERE user_id=%s", (user["id"],)).fetchone()["n"]

    assert command().returncode == 1, "no account, no link"
    admin = create_user(uuid.uuid4().hex + "@test.invalid", "Admin", PHRASE, admin=True)
    member = create_user(uuid.uuid4().hex + "@test.invalid", "Member", PHRASE)
    # Without an address it is the only administrator's; the command sets no password.
    code, said = link()
    assert admin["email"] in said and "one hour" in said
    with connection() as db:
        assert PasswordHasher().verify(db.execute("SELECT password_hash FROM users WHERE id=%s", (admin["id"],)).fetchone()["password_hash"], PHRASE)
        # The link is no second factor: with one switched on, a sign-in with it is refused.
        db.execute("UPDATE users SET totp_cipher=%s,totp_counter=-1 WHERE id=%s",
                   (cipher().encrypt(pyotp.random_base32().encode()).decode(), admin["id"]))
    signed = {"email": admin["email"], "password": PHRASE, "code": code}
    assert rust_server.post("/api/auth/login", json=signed, headers=ORIGIN).status_code == 401
    assert (use(admin, code), use(admin, code)) == (200, 403)
    # A newer link replaces the earlier one; an expired one is worth nothing.
    earlier, _ = link(member["email"].upper())
    newer, said = link(member["email"], LUMEN_LANG="de")
    assert "eine Stunde" in said and codes(member) == 1
    assert use(member, earlier) == 403
    with connection() as db:
        db.execute("UPDATE recovery_codes SET expires=now()-interval '1 second' WHERE user_id=%s", (member["id"],))
    assert use(member, newer) == 403
    assert use(member, link(member["email"])[0]) == 200
    # A locked account gets none, and with several administrators one is named.
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (member["id"],))
    assert command(member["email"]).returncode == 1 and codes(member) == 0
    second = create_user(uuid.uuid4().hex + "@test.invalid", "Second", PHRASE, admin=True)
    several = command()
    assert several.returncode == 1 and admin["email"] in several.stderr and second["email"] in several.stderr


def test_the_administration_gives_a_person_a_link_and_she_is_told(isolated_database, rust_server):
    """The same link as `password-link`, made in the browser: once, for an hour, the newer replaces the open one. The
    person gets a Mitteilung and reads in her sign-in protocol who made it and when."""
    import json

    migrate()
    boss = create_user(uuid.uuid4().hex + "@test.invalid", "Ada Admin", PHRASE, admin=True)
    person = create_user(uuid.uuid4().hex + "@test.invalid", "Mia Muster", PHRASE)
    with connection() as db:
        admin = browser(rust_server, *new_session(db, boss["id"]))
        hers = browser(rust_server, *new_session(db, person["id"]))
    kept = rust_server.post("/api/security/recovery-codes", json={"password": PHRASE}, headers=hers).json()["recovery_codes"][0]

    def link():
        answer = rust_server.post(f"/api/people/{person['id']}/password-link", headers=admin)
        assert answer.status_code == 200, answer.text
        return re.fullmatch(r"http://testserver/#recover=([0-9A-F]{24})", answer.json()["link"]).group(1)

    def use(code):
        body = {"email": person["email"], "code": code, "password": "a password set by the link"}
        return rust_server.post("/api/auth/recover", json=body, headers=ORIGIN).status_code

    earlier, newer = link(), link()
    # The link is no code she keeps: her own stays, and only the newer link is open.
    assert rust_server.get("/api/security", headers=hers).json()["codes"] == 1
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM recovery_codes WHERE user_id=%s", (person["id"],)).fetchone()["n"] == 2
    # Each link is announced and stays in her protocol with who made it; neither place holds the link.
    notices = rust_server.get("/api/notifications/feed", headers=hers).json()["items"]
    assert [notice["title"] for notice in notices] == ["Link für ein neues Passwort erstellt"] * 2
    assert all(notice["source_key"].startswith("password-link:") for notice in notices)
    assert notices[0]["body"] == ("Ada Admin aus der Serververwaltung hat einen Link erstellt, mit dem man für dein Konto ein neues Passwort setzen kann. "
                                  "Er gilt eine Stunde und nur einmal. Hast du nicht darum gebeten, ändere dein Passwort unter „Anmeldung und Sicherheit“: Damit verfällt der Link.")
    assert not rust_server.get("/api/notifications/feed", headers=admin).json()["items"]
    log = rust_server.get("/api/security", headers=hers).json()["log"]
    assert [(entry["event"], entry["by"], entry["accepted"]) for entry in log] == [("password_link", "Ada Admin", True)] * 2
    assert log[0]["at"] >= log[1]["at"]
    history = rust_server.get("/api/people/history", headers=admin).json()["items"]
    assert [(entry["kind"], entry["actor_id"], entry["target_id"]) for entry in history] == [("password_link", str(boss["id"]), str(person["id"]))] * 2
    said = json.dumps([notices, log, history])
    assert earlier not in said and newer not in said
    # A link changes nothing about the account: the version an open list holds is still the current one.
    row = next(row for row in rust_server.get("/api/people", headers=admin).json() if row["id"] == str(person["id"]))
    assert row["version"] == 0 and "password" in row["actions"]
    assert rust_server.post(f"/api/people/{person['id']}/role", headers=admin, json={"role": "admin", "version": 0}).status_code == 200
    assert (use(earlier), use(newer), use(newer), use(kept)) == (403, 200, 403, 403)
    # The person who used it reads afterwards who made it: the protocol outlives the sign-ins the link ended.
    with connection() as db:
        hers = browser(rust_server, *new_session(db, person["id"]))
    assert [entry["by"] for entry in rust_server.get("/api/security", headers=hers).json()["log"]] == ["Ada Admin"] * 2


def until_waiting(count, done=lambda: False):
    """Until `count` requests wait for a lock of this database, or the one that should wait has answered."""
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as db:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            query = ("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                     "AND cardinality(pg_blocking_pids(pid))>0")
            if db.execute(query).fetchone()[0] >= count or done():
                return
            time.sleep(0.01)
    raise AssertionError(f"no {count} requests are waiting")


@pytest.mark.parametrize("paired", [False, True], ids=["browser", "phone"])
@pytest.mark.parametrize("by_link", [False, True], ids=["change", "link"])
def test_a_sign_in_that_runs_while_the_password_changes_ends_with_it(rust_server, by_link, paired):
    """Who knows the old password signs in over and over while she replaces it: none of these sign-ins stays."""
    migrate()
    email, new = uuid.uuid4().hex + "@test.invalid", "a completely different long phrase"
    user = create_user(email, "Race", PHRASE)
    spare, linked = (uuid.uuid4().hex[:24].upper() for _ in range(2))
    with connection() as db:
        token, csrf = new_session(db, user["id"])
        db.execute("INSERT INTO recovery_codes VALUES (%s,%s)", (user["id"], digest(spare)))
        db.execute("INSERT INTO recovery_codes VALUES (%s,%s,now()+interval '1 hour')", (user["id"], digest(linked)))

    def post(address, path, body, headers=ORIGIN):
        with peer(rust_server, "%s.%d" % (address, uuid.uuid4().int % 200 + 2)) as client:
            return client.post(path, json=body, headers=headers)

    def replace():
        if by_link:
            return post("127.43.0", "/api/auth/recover", {"email": email, "code": linked, "password": new})
        return post("127.43.0", "/api/security/password", {"password": PHRASE, "new_password": new},
                    browser(rust_server, token, csrf))

    def sign_in():
        path = "/api/auth/mobile/password" if paired else "/api/auth/login"
        return post("127.44.0", path, {"email": email, "password": PHRASE})

    if not paired:
        # What her running requests hold on the account does not stand in the way of a sign-in.
        with connection() as held:
            held.execute("SELECT 1 FROM users WHERE id=%s FOR SHARE", (user["id"],))
            assert sign_in().status_code == 200
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE user_id=%s AND token_hash<>%s", (user["id"], digest(token)))
    with connection() as held, ThreadPoolExecutor(2) as pool:
        # Holds the change after it has written the new password and before it is committed.
        held.execute("SELECT 1 FROM recovery_codes WHERE code_hash=%s FOR UPDATE", (digest(spare),))
        replacing = pool.submit(replace)
        until_waiting(1, replacing.done)
        signing = pool.submit(sign_in)
        until_waiting(2, signing.done)
        held.rollback()
        assert replacing.result().json() == {"ok": True}
        assert (signing.result().status_code, signing.result().json()) == (401, {"detail": "Anmeldung fehlgeschlagen."})
    with connection() as db:
        sessions = db.execute("SELECT token_hash FROM sessions WHERE user_id=%s", (user["id"],)).fetchall()
        phones = db.execute("SELECT count(*) AS n FROM devices WHERE user_id=%s AND NOT revoked", (user["id"],)).fetchone()["n"]
    assert [row["token_hash"] for row in sessions] == ([] if by_link else [digest(token)]) and phones == 0


def test_a_phone_whose_sign_in_ended_before_it_was_bound_leaves_no_device(rust_server):
    migrate()
    email = uuid.uuid4().hex + "@test.invalid"
    user = create_user(email, "Between", PHRASE)

    def sign_in():
        with peer(rust_server, "127.45.0.%d" % (uuid.uuid4().int % 200 + 2)) as client:
            return client.post("/api/auth/mobile/password", json={"email": email, "password": PHRASE}, headers=ORIGIN)

    with connection() as held, ThreadPoolExecutor(1) as pool:
        # The sign-in makes its session; binding the phone to it waits for the account, and meanwhile the session ends.
        held.execute("SELECT 1 FROM users WHERE id=%s FOR SHARE", (user["id"],))
        pairing = pool.submit(sign_in)
        until_waiting(1, pairing.done)
        assert held.execute("DELETE FROM sessions WHERE user_id=%s", (user["id"],)).rowcount == 1
        held.commit()
        assert pairing.result().status_code == 401
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM devices WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0


def test_an_open_link_ends_with_the_access_of_who_made_it(isolated_database, rust_server):
    """Whoever of the administration loses the access, or replaces her password, takes her open links with her."""
    migrate()
    people = {name: create_user(uuid.uuid4().hex + "@test.invalid", name, PHRASE, admin=name in ("ada", "bo", "cyd"))
              for name in ("ada", "bo", "cyd", "mia", "nia")}
    with connection() as db:
        sessions = {name: browser(rust_server, *new_session(db, person["id"])) for name, person in people.items()}

    def link(maker, person):
        answer = rust_server.post(f"/api/people/{people[person]['id']}/password-link", headers=sessions[maker])
        assert answer.status_code == 200, answer.text
        return answer.json()["link"].rsplit("=", 1)[1]

    def use(person, code):
        body = {"email": people[person]["email"], "code": code, "password": "a password set by the link"}
        return rust_server.post("/api/auth/recover", json=body, headers=ORIGIN).status_code

    def administer(maker, person, action, body):
        path = f"/api/people/{people[person]['id']}/{action}"
        assert rust_server.post(path, headers=sessions[maker], json=body).json() == {"ok": True}

    for_mia, for_bo, _, newer = link("ada", "mia"), link("ada", "bo"), link("ada", "nia"), link("cyd", "nia")
    administer("bo", "ada", "disable", {})
    # The newer link of somebody else for the same person is not hers and stays.
    assert (use("mia", for_mia), use("bo", for_bo), use("nia", newer)) == (403, 403, 200)
    held = link("cyd", "mia")
    administer("bo", "cyd", "role", {"role": "member", "version": 0})
    assert use("mia", held) == 403
    held = link("bo", "mia")
    change = {"password": PHRASE, "new_password": "a completely different long phrase"}
    assert rust_server.post("/api/security/password", headers=sessions["bo"], json=change).status_code == 200
    assert use("mia", held) == 403
