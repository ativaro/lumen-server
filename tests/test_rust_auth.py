"""Native session lifecycle: stored formats, immediate revocation, budgets and CSRF."""
import re
import uuid

import httpx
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
        assert client.get("/api/security", headers=headers).json() == {"two_factor": False, "log": []}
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
    assert rust_server.get("/api/security", headers=browser(rust_server, other_token, other_csrf)).json() == {"two_factor": False, "log": []}
