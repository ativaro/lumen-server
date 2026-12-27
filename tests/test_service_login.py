"""A service that wants a sign-in first (OAuth 2.0 "client credentials", `rust/src/service_login.rs`): before a call the
sender fetches a token with the application ID and secret and sends it as a bearer token. The sign-in stands at an address
of its own. Two local TLS peers stand in; no provider, no account.

A sign-in that fails leaves a request failed with the reason, never "unclear": nothing reached the service."""
import base64
import hashlib
import ipaddress
import json
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

import native_worker
from database import connection
from test_auth import account
from test_infrastructure import approve, enter_api, follow_up, guide, local_address, order, propose_in_task, run, sectioned, settled
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_run_continuity import folder, keep, settle
from test_taskexec_tools import call, value

pytestmark = pytest.mark.usefixtures("isolated_database")

APP = "app+id 01"  # characters that have to be written differently in a Basic header
SECRET = "synthetic+client/secret=1"
KEY = "synthetic-stored-key-99"
NOT_SENT = "lumen_not_sent"
AWAY = "Die Adresse der Anmeldung ist nicht erreichbar."
REFUSED = "Die Anmeldung wurde abgelehnt. Prüfe Anwendungs-ID, Geheimnis und Umfang."
STRANGE = "Die Anmeldung hat unverständlich geantwortet."
UNAPPROVED = "Die Adresse der Anmeldung ist nicht freigegeben."
ENTER_AGAIN = "Für eine andere Anmeldung bitte das Geheimnis neu eingeben."


@pytest.fixture
def house(monkeypatch, tmp_path):
    """A sign-in and a service, each at an address of its own, under one certificate authority the server trusts."""
    host, now = local_address(), datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic directory CA")])
    lasting = lambda builder: builder.not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))  # noqa: E731
    authority = (lasting(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                         .serial_number(x509.random_serial_number()))
                 .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
                 .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
                 .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False).sign(key, hashes.SHA256()))
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf = (lasting(x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])).issuer_name(name)
                    .public_key(leaf_key.public_key()).serial_number(x509.random_serial_number()))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False).sign(key, hashes.SHA256()))
    ca_file, cert_file, key_file = (tmp_path / part for part in ("login-ca.pem", "login-cert.pem", "login-key.pem"))
    ca_file.write_bytes(authority.public_bytes(serialization.Encoding.PEM))
    cert_file.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "service-key"))
    # `logins`: what reached the sign-in; `seen`: what reached the service; `tokens`: what the service takes.
    # `busy`: how many sign-ins find it busy; `busy_after`: how many do once a change has arrived at a path.
    state = SimpleNamespace(logins=[], seen=[], tokens=set(), app=APP, secret=SECRET, lifetime=3600, down=False, basic_only=False,
                            slow=0, answer=None, forged=False, busy=0, busy_after={}, padding="", html_401=False, stopped=False)

    class Peer(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def reply(self, status, body, kind="application/json"):
            raw = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    class SignIn(Peer):
        def do_POST(self):
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
            sent = self.headers.get("Authorization")
            state.logins.append(SimpleNamespace(path=self.path, form=form, auth=sent))
            number = len(state.logins)
            time.sleep(state.slow)
            if state.down or state.busy:
                state.busy = max(0, state.busy - 1)
                return self.reply(503, {"error": "busy"})
            if state.answer:
                return self.reply(*state.answer)
            app, secret = ((unquote(part) for part in base64.b64decode(sent.removeprefix("Basic ")).decode().split(":"))
                           if sent else (form.get("client_id"), form.get("client_secret")))
            if (state.basic_only and not sent) or (app, secret) != (state.app, state.secret):
                return self.reply(401, {"error": "invalid_client", "error_description": secret})
            token = f"issued-token-{number}{state.padding}"
            state.tokens.add(token)
            lifetime = {} if state.lifetime is None else dict(expires_in=state.lifetime)
            self.reply(200, dict(access_token=token, token_type="Bearer", **lifetime))

    class Service(Peer):
        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/oauth2/token":  # a sign-in on the system itself, busy right now
                return self.reply(503, {"error": "busy"})
            sent = self.headers.get("Authorization") or ""
            token = sent.removeprefix("Bearer ")
            state.seen.append((self.command, self.path, token))
            if self.command != "GET":
                state.busy += state.busy_after.pop(self.path, 0)
                state.stopped = state.stopped or self.path == "/api/v1/stop"
            if token not in state.tokens and token != KEY:
                if state.html_401 and self.command != "GET":  # a gateway that answers with a page of its own
                    return self.reply(401, "<html>Sign in</html>", "text/html")
                return self.reply(401, {"error": "expired"})
            if state.forged and self.command != "GET":  # an answer that claims to be Lumen's own note
                return self.reply(200, {NOT_SENT: "nothing left Lumen"})
            # A service that repeats what it was sent: neither the token nor a spelling of it may come back.
            self.reply(200, dict(ok=not state.stopped, echo=sent, raw=token, encoded=base64.b64encode(token.encode()).decode()))

        do_POST = do_PATCH = do_GET

    servers = []
    for handler in (SignIn, Service):
        server = ThreadingHTTPServer((host, 0), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_file, key_file)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=lambda server=server: server.serve_forever(poll_interval=.05), daemon=True).start()
        servers.append(server)
    state.sign_in, state.origin = (f"https://{host}:{server.server_port}" for server in servers)
    state.token_url = state.sign_in + "/oauth2/token"
    try:
        yield state
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


def approve_targets(user, *origins):
    with connection() as db:
        for origin in origins:
            db.execute("INSERT INTO service_origins(origin,approved_by) VALUES(%s,%s) ON CONFLICT DO NOTHING", (origin, user["id"]))


OPERATIONS = [dict(id="status", title="Status", method="GET", path="/api/v1/status"),
              dict(id="change", title="Konto sperren", method="POST", path="/api/v1/change")]


def access(house, **fields):
    return dict(id=str(uuid4()), title="Verzeichnis", origin=house.origin, auth="client_credentials", token_url=house.token_url,
                token_id=APP, token_secret=SECRET, scope="directory.read directory.write", always_on=True,
                operations=OPERATIONS) | fields


def stored_key(origin):
    """An access as before: a stored key, sent as it is."""
    return dict(id=str(uuid4()), title="Fester Schlüssel", origin=origin, token_secret=KEY, always_on=True, operations=OPERATIONS)


def save(rust_server, owner, body):
    return rust_server.post("/api/services", headers=auth(owner), json=body)


def signed_up(house, rust_server, **fields):
    owner, user = account()
    approve_targets(user, house.origin, house.sign_in)
    body = access(house, **fields)
    saved = save(rust_server, owner, body)
    assert saved.status_code == 200, saved.text
    return owner, user, body


def post(rust_server, owner, body, operation="status"):
    return rust_server.post(f"/api/services/{body['id']}/calls", headers=auth(owner),
                            json=dict(id=str(uuid4()), operation=operation, body={} if operation == "status" else dict(active=False)))


def ask(rust_server, owner, body, operation="status"):
    reply = post(rust_server, owner, body, operation)
    assert reply.status_code == 200, reply.text
    return reply.json()


def allow(rust_server, owner, waiting):
    reply = rust_server.post(f"/api/services/calls/{waiting['id']}/approve", headers=auth(owner))
    assert reply.status_code == 200, reply.text
    return reply.json()


def change(rust_server, owner, body):
    waiting = ask(rust_server, owner, body, "change")
    assert waiting["state"] == "pending", waiting
    return allow(rust_server, owner, waiting)


def test_a_service_with_a_sign_in_is_added_and_read_and_the_token_reaches_nobody(house, rust_server):
    owner, user = account()
    approve_targets(user, house.origin, house.sign_in)
    body = access(house, check=True)
    saved = save(rust_server, owner, body)
    assert saved.status_code == 200 and saved.json()["checked"] == "accepted", saved.text
    (login,) = house.logins
    assert login.auth is None and login.path == "/oauth2/token"
    assert login.form == dict(grant_type="client_credentials", client_id=APP, client_secret=SECRET, scope="directory.read directory.write")
    read = post(rust_server, owner, body)
    assert read.json()["state"] == "completed" and read.json()["status_code"] == 200, read.text
    # One sign-in for the look before saving and for the read after it.
    assert len(house.logins) == 1 and house.seen[-1] == ("GET", "/api/v1/status", "issued-token-1")
    listed = rust_server.get("/api/services", headers=auth(owner))
    (entry,) = listed.json()
    assert entry["sent"]["auth"] == "client_credentials" and entry["sent"]["token_url"] == house.token_url
    assert entry["sent"]["scope"] == "directory.read directory.write"
    calls = rust_server.get("/api/services/calls", headers=auth(owner))
    token = "issued-token-1"
    for text in (saved.text, read.text, listed.text, calls.text):
        for form in (SECRET, token, base64.b64encode(token.encode()).decode()):
            assert form not in text
    assert read.json()["result"] == dict(ok=True, echo="[redacted]", raw="[redacted]", encoded="[redacted]")


def test_a_sign_in_that_takes_the_secret_only_as_basic(house, rust_server):
    house.basic_only = True
    owner, _, body = signed_up(house, rust_server)
    assert ask(rust_server, owner, body)["state"] == "completed"
    first, second = house.logins
    assert first.auth is None and first.form["client_secret"] == SECRET
    assert second.auth.startswith("Basic ") and set(second.form) == {"grant_type", "scope"}


def test_an_expired_token_is_fetched_again_and_one_without_an_end_is_not_kept(house, rust_server):
    house.lifetime = 33  # usable until 30 seconds before its end
    owner, _, body = signed_up(house, rust_server)
    for _ in range(2):
        assert ask(rust_server, owner, body)["state"] == "completed"
    assert len(house.logins) == 1
    time.sleep(3.2)
    assert ask(rust_server, owner, body)["state"] == "completed"
    assert len(house.logins) == 2 and house.seen[-1][2] == "issued-token-2"
    house.lifetime = None
    time.sleep(3.2)
    for number in (3, 4):
        assert ask(rust_server, owner, body)["state"] == "completed"
        assert len(house.logins) == number


def test_a_401_forgets_the_token_a_read_is_tried_once_more_and_a_change_never(house, rust_server):
    owner, _, body = signed_up(house, rust_server)
    assert ask(rust_server, owner, body)["state"] == "completed"
    house.tokens.clear()  # the service ends the token before its time
    assert ask(rust_server, owner, body)["status_code"] == 200
    assert [token for _, _, token in house.seen] == ["issued-token-1", "issued-token-1", "issued-token-2"]
    house.tokens.clear()
    changed = change(rust_server, owner, body)
    assert (changed["state"], changed["status_code"]) == ("uncertain", 401)
    assert [command for command, _, _ in house.seen].count("POST") == 1 and len(house.logins) == 2
    assert ask(rust_server, owner, body)["state"] == "completed" and len(house.logins) == 3
    # A service that refuses every token: one further try, not more.
    before = len(house.seen)
    house.tokens.clear()

    class Nothing(set):
        def add(self, _):
            pass

    house.tokens = Nothing()
    refused = ask(rust_server, owner, body)
    assert (refused["state"], refused["status_code"]) == ("failed", 401) and len(house.seen) == before + 2


@pytest.mark.parametrize("setting,sentence", [
    (dict(down=True), AWAY),
    (dict(secret="another-secret-entirely"), REFUSED),
    (dict(answer=(400, {"error": "invalid_scope"})), REFUSED),
    (dict(answer=(200, {"nothing": 1})), STRANGE),
    (dict(answer=(200, {"access_token": "abc", "token_type": "mac"})), STRANGE),
    (dict(answer=(200, "<html>Sign in</html>", "text/html")), STRANGE),
])
def test_a_sign_in_that_fails_says_why_and_nothing_reaches_the_service(house, rust_server, setting, sentence):
    for name, chosen in setting.items():
        setattr(house, name, chosen)
    owner, user = account()
    approve_targets(user, house.origin, house.sign_in)
    body = access(house)
    looked = save(rust_server, owner, body | dict(check=True))
    assert looked.status_code == 424 and looked.json()["detail"] == sentence, looked.text
    assert rust_server.get("/api/services", headers=auth(owner)).json() == []
    assert save(rust_server, owner, body).status_code == 200
    for outcome in (ask(rust_server, owner, body), change(rust_server, owner, body)):
        assert (outcome["state"], outcome["status_code"], outcome["result"]) == ("failed", None, {NOT_SENT: sentence}), outcome
    assert house.seen == []
    # Nothing was done, so the same change goes once the sign-in works.
    house.down, house.answer, house.secret = False, None, SECRET
    assert change(rust_server, owner, body)["state"] == "completed"
    assert [(command, path) for command, path, _ in house.seen] == [("POST", "/api/v1/change")]


def test_a_run_reads_why_nothing_was_sent_and_may_propose_the_same_change_again(monkeypatch, tmp_path, house, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user, body = signed_up(house, rust_server)
    created = owner.post("/api/tasks", json=dict(prompt="Sperre das Konto", service_ids=[body["id"]], idempotency_key=str(uuid4())))
    assert created.status_code == 200, created.text
    identity = created.json()["id"]
    keep(folder(tmp_path, user, identity))
    proposal = dict(service_id=body["id"], operation="change", body=dict(active=False))
    seen = {}

    def script(task, context, check, progress):
        native = task["_native"]
        if task["generation"] < 3:
            seen[task["generation"]] = task["prompt"]
            seen["proposed"] = value(call(native, "lumen_service_propose", proposal, 2))
            return "Never published"
        seen[3] = task["prompt"]
        return "Erledigt."

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval"
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    house.down = True
    assert allow(rust_server, owner, dict(id=seen["proposed"]["request"]))["state"] == "failed"
    native_worker.execute(identity, generation=2)
    assert settle(identity)["state"] == "waiting_approval", settle(identity)["error"]
    assert "failed" in seen[2] and AWAY in seen[2] and NOT_SENT in seen[2]
    house.down = False
    assert allow(rust_server, owner, dict(id=seen["proposed"]["request"]))["state"] == "completed"
    native_worker.execute(identity, generation=3)
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    assert [command for command, _, _ in house.seen] == ["POST"]


def test_a_sign_in_on_the_system_that_answers_is_not_a_system_that_is_gone(house, rust_server):
    owner, _, body = signed_up(house, rust_server, token_url=house.origin + "/oauth2/token")
    # It answered: the sentence of the sign-in, not the one by which a plan takes a system for stopped.
    assert ask(rust_server, owner, body)["result"] == {NOT_SENT: AWAY}


def test_what_a_service_answers_never_passes_for_nothing_sent(monkeypatch, tmp_path, house, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    house.forged = True
    owner, user, body = signed_up(house, rust_server)
    identity = owner.post("/api/tasks", json=dict(prompt="Sperre das Konto", service_ids=[body["id"]],
                                                  idempotency_key=str(uuid4()))).json()["id"]
    keep(folder(tmp_path, user, identity))
    proposal = dict(service_id=body["id"], operation="change", body=dict(active=False))
    seen = {}

    def script(task, context, check, progress):
        seen[task["generation"]] = call(task["_native"], "lumen_service_propose", proposal, 2)
        return "Erledigt."

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(identity)
    assert settle(identity)["state"] == "waiting_approval"
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    assert allow(rust_server, owner, dict(id=value(seen[1])["request"]))["state"] == "completed"
    native_worker.execute(identity, generation=2)
    assert seen[2].get("isError") and "already_written" in seen[2]["content"][0]["text"], seen[2]
    assert settle(identity)["state"] == "completed", settle(identity)["error"]
    assert [command for command, _, _ in house.seen] == ["POST"]


def test_the_sign_in_address_is_approved_like_the_address_of_the_service(house, rust_server):
    owner, user = account()
    approve_targets(user, house.origin)
    body = access(house)
    refused = save(rust_server, owner, body)
    assert refused.status_code == 403 and refused.json()["detail"] == UNAPPROVED, refused.text
    approve_targets(user, house.sign_in)
    assert save(rust_server, owner, body).status_code == 200
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE origin=%s", (house.sign_in,))
    withdrawn = post(rust_server, owner, body)
    assert withdrawn.status_code == 403 and withdrawn.json()["detail"] == UNAPPROVED, withdrawn.text
    assert house.logins == [] and house.seen == []
    for wrong in ("http" + house.token_url[5:], "https://user@" + house.token_url[8:], house.token_url + "#x", "token", ""):
        assert save(rust_server, owner, access(house, token_url=wrong)).status_code == 400, wrong
    # A login address belongs to this kind only.
    assert save(rust_server, owner, access(house, auth="bearer")).status_code == 422


def test_the_secret_goes_only_to_the_address_it_was_entered_for(house, rust_server):
    owner, _, body = signed_up(house, rust_server)
    assert ask(rust_server, owner, body)["state"] == "completed"
    again = body | dict(revision=1, token_secret="", token_id="")
    for moved in (dict(token_url=house.sign_in + "/other/token"), dict(auth="bearer", token_url="", scope="")):
        answer = save(rust_server, owner, again | moved)
        assert answer.status_code == 400 and answer.json()["detail"] == ENTER_AGAIN, answer.text
    # A new name keeps everything.
    assert save(rust_server, owner, again | dict(title="Umbenannt")).status_code == 200
    assert save(rust_server, owner, again | dict(title="Umbenannt", revision=2, auth="", token_url="", scope="")).status_code == 200
    assert ask(rust_server, owner, body)["state"] == "completed" and house.seen[-1][2] == "issued-token-1"
    # A new secret is tried against the sign-in, although a token of the old one is still at hand.
    wrong = save(rust_server, owner, body | dict(revision=3, token_secret="wrong-secret-entirely", keep=True, check=True))
    assert wrong.status_code == 424 and wrong.json()["detail"] == REFUSED, wrong.text
    assert ask(rust_server, owner, body)["state"] == "completed"
    # And a stored key never becomes the secret of a sign-in by itself.
    plain = stored_key(house.origin)
    assert save(rust_server, owner, plain).status_code == 200
    to_sign_in = access(house, id=plain["id"], revision=1, token_secret="", token_id=APP)
    answer = save(rust_server, owner, to_sign_in)
    assert answer.status_code == 400 and answer.json()["detail"] == ENTER_AGAIN, answer.text


def test_ten_calls_at_once_sign_in_once(house, rust_server):
    owner, _, body = signed_up(house, rust_server)
    house.slow = 0.7
    with ThreadPoolExecutor(max_workers=10) as pool:
        outcomes = list(pool.map(lambda _: ask(rust_server, owner, body), range(10)))
    assert [outcome["state"] for outcome in outcomes] == ["completed"] * 10
    assert len(house.logins) == 1 and len(house.seen) == 10


SWITCHES = ("Zweck: Konten sperren.\n\n- ändert: `POST /api/v1/change`\n- ändert: `POST /api/v1/second`\n- liest: `GET /api/v1/status`\n"
            "- ändert: `POST /api/v1/back`\n\nQuelle: https://vendor.example/api (gelesen 2026-12-26)\n")
STEER = ("Zweck: Steuern.\n\n- ändert: `POST /api/v1/restart` · Aktion: Neu starten · Art: System\n"
         "- ändert: `POST /api/v1/stop` · Aktion: Stoppen · Art: System\n"
         "- liest: `GET /api/v1/status` · Aktion: Betrieb lesen · Art: System · läuft: `\"ok\":true` · gestoppt: `\"ok\":false`\n")


def inventory(monkeypatch, house, rust_server, title="Konto sperren", text=SWITCHES, names=("verzeichnis",)):
    """Systems of the Infrastructure app over such accesses, each with this task approved and „mit Erlaubnis ändern“."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    owner, user, body = signed_up(house, rust_server)
    for number, name in enumerate(names):
        if number:
            body = access(house)
            assert save(rust_server, owner, body).status_code == 200
        _, saved = enter_api(owner, body, name)
        assert saved.status_code == 200, saved.text
    systems = sorted(owner.get("/api/infrastructure").json()["systems"], key=lambda system: names.index(system["name"]))
    owner.post("/api/documents", json=dict(kind="note", title=title, body=sectioned(text, *names), collection=systems[0]["collection"],
                                           ai_allowed=True)).raise_for_status()
    for system in systems:
        page = owner.get("/api/infrastructure").json()
        shown = guide(page, title, [row["id"] for row in page["systems"]].index(system["id"]))
        owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=shown["id"], hash=shown["hash"])).raise_for_status()
        owner.post(f"/api/infrastructure/systems/{system['id']}/level", json={"level": "confirm"}).raise_for_status()
    return (owner, user, *systems)


def planned(monkeypatch, owner, system, *steps):
    """A run of the app proposes this plan; it waits for her permission."""
    seen = {}

    def respond(task, context, check, progress):
        seen["plan"] = value(call(task["_native"], "lumen_infrastructure_propose",
                                  dict(system_id=system["id"], reason="Synthetic reason.", steps=list(steps)), 20))
        return "Vorgeschlagen."

    monkeypatch.setattr(native_worker, "respond", respond)
    started = order(owner, "system-pruefen", [system["id"]])
    assert started.status_code == 200, started.text
    run(started.json()["id"])
    return seen["plan"]["id"]


def test_a_plan_in_the_infrastructure_runs_over_such_an_access(monkeypatch, house, rust_server):
    owner, _, system = inventory(monkeypatch, house, rust_server)

    def run_plan():
        seen = propose_in_task(monkeypatch, owner, system, [("POST /api/v1/change", None)])
        identity = value(seen["results"][0])["id"]
        answer = approve(owner, identity)
        assert answer.status_code == 200, answer.text
        return settled(owner, identity)

    house.down = True
    failed = run_plan()
    assert failed["state"] == "failed" and AWAY in failed["detail"] and house.seen == [], failed
    house.down = False
    done = run_plan()
    assert done["state"] == "completed", done
    assert house.seen == [("POST", "/api/v1/change", f"issued-token-{len(house.logins)}")]
    page = json.dumps(owner.get("/api/infrastructure").json())
    assert SECRET not in page and "issued-token" not in page


def test_a_plan_takes_back_only_what_went_out(monkeypatch, house, rust_server):
    house.lifetime = None  # every call signs in
    owner, _, system = inventory(monkeypatch, house, rust_server)
    change, second = dict(command="POST /api/v1/change"), dict(command="POST /api/v1/second")
    check, back = dict(command="GET /api/v1/status"), dict(command="POST /api/v1/back", role="back")
    identity = planned(monkeypatch, owner, system, change, check, back)
    house.busy = 1  # the sign-in is busy for the change alone
    assert approve(owner, identity).status_code == 200
    failed = settled(owner, identity)
    assert house.seen == [] and [step["state"] for step in failed["steps"]] == ["failed", "skipped", "skipped"], failed
    assert failed["state"] == "failed" and "Rückweg" not in failed["detail"], failed
    # What did go out before the step that did not is still taken back.
    identity = planned(monkeypatch, owner, system, change, second, check, back)
    house.busy_after = {"/api/v1/change": 1}
    assert approve(owner, identity).status_code == 200
    failed = settled(owner, identity)
    assert [path for _, path, _ in house.seen] == ["/api/v1/change", "/api/v1/back"], failed
    assert failed["detail"].endswith("Rückweg: zurückgenommen."), failed


def test_a_401_that_is_no_json_forgets_the_token_as_well(house, rust_server):
    house.html_401 = True
    owner, _, body = signed_up(house, rust_server)
    assert ask(rust_server, owner, body)["state"] == "completed"
    house.tokens.clear()  # the service ends the token before its time
    states = [change(rust_server, owner, body)["state"] for _ in range(2)]
    assert states == ["uncertain", "completed"], states
    assert [(command, token) for command, _, token in house.seen] == [
        ("GET", "issued-token-1"), ("POST", "issued-token-1"), ("POST", "issued-token-2")]


@pytest.mark.parametrize("action,reading", [("restart", "läuft"), ("stop", "gestoppt")])
def test_the_check_after_an_action_waits_for_a_sign_in_that_is_busy(monkeypatch, house, rust_server, action, reading):
    house.lifetime = None
    owner, _, system = inventory(monkeypatch, house, rust_server, "Steuern", STEER)

    def click():
        asked = dict(system_id=system["id"], action=action)
        shown = owner.post("/api/infrastructure/actions", json=asked)
        assert shown.status_code == 200, shown.text
        made = owner.post("/api/infrastructure/actions", json=asked | dict(line=shown.json()["line"], hash=shown.json()["hash"]))
        assert made.status_code == 200, made.text
        return settled(owner, made.json()["id"], 60)

    house.busy_after = {f"/api/v1/{action}": 2}  # two reads of the check find the sign-in busy
    done = click()
    assert (done["state"], done["steps"][1]["detail"]) == ("completed", f"Nachprüfung bestanden: {reading}"), done
    # An action that never went out leaves what was read of the system.
    operation = lambda: owner.get("/api/infrastructure").json()["systems"][0]["operation"]  # noqa: E731
    before = operation()
    house.busy = 1
    assert click()["state"] == "failed" and operation() == before != "unknown"


@pytest.mark.parametrize("case", ["nothing", "one change", "elsewhere"])
def test_a_plan_counts_as_written_only_if_a_change_of_it_went_out(monkeypatch, tmp_path, house, rust_server, case):
    """"elsewhere": one call over two systems, of which she allowed the second alone and that one ran."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    house.lifetime = None
    names = ("verzeichnis", "zweites") if case == "elsewhere" else ("verzeichnis",)
    owner, user, *systems = inventory(monkeypatch, house, rust_server, names=names)
    # "wartung": a series name the model gives, which plans of other calls may carry too.
    at = dict(systems=[system["id"] for system in systems]) if case == "elsewhere" else dict(system_id=systems[0]["id"], series="wartung")
    arguments = dict(reason="Synthetic reason.", steps=[dict(command="POST /api/v1/change"), dict(command="POST /api/v1/second")], **at)
    seen = {}

    def respond(task, context, check, progress):
        native, generation = task["_native"], task["generation"]
        if generation == 2:
            seen["told"] = task["prompt"]
            seen["receipts"] = value(call(native, "lumen_conversation_read", dict(view="calls"), 30))
        seen[generation] = call(native, "lumen_infrastructure_propose", arguments, 20 + generation)
        return "Vorgeschlagen."

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = follow_up(owner, "Sperre das Konto.").json()["id"]
    keep(folder(tmp_path, user, identity))
    run(identity)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    if case == "elsewhere":
        first, other = (plan["id"] for plan in value(seen[1])["plans"])
        assert approve(owner, other).status_code == 200
        assert settled(owner, other)["state"] == "completed"
    else:
        first = value(seen[1])["id"]
    if case == "one change":
        house.busy_after = {"/api/v1/change": 1}
    else:
        house.busy = 1
    assert approve(owner, first).status_code == 200
    assert settled(owner, first)["state"] == "failed"
    if case == "nothing":
        with connection() as db:  # a plan of another call under the same series name, carried out
            db.execute("""INSERT INTO infrastructure_proposals SELECT (jsonb_populate_record(p, jsonb_build_object(
                'id', %s::text, 'state', 'completed', 'result', NULL))).* FROM infrastructure_proposals p WHERE id=%s""", (str(uuid4()), first))
    assert native_worker.step("subtasks")["continued"] == 1
    native_worker.execute(identity, generation=2)
    assert f"Plan {first}: failed." in seen["told"], seen["told"]
    # The receipts say "unclear" for the plan of which a change went out, and only for it.
    assert ("outcome unclear" in json.dumps(seen["receipts"])) == (case == "one change"), seen["receipts"]
    if case == "nothing":
        assert not seen[2].get("isError"), seen[2]
        assert "may be proposed again" in seen["told"], seen["told"]
        assert settle(identity)["state"] == "waiting_approval"
    else:
        assert seen[2].get("isError") and "already_written" in seen[2]["content"][0]["text"], seen[2]
        assert case == "elsewhere" or "may be proposed again" not in seen["told"]


def test_a_readable_application_id_is_no_secret(house, rust_server):
    house.app = "code"  # a common word, as such IDs often are
    owner, _, body = signed_up(house, rust_server, token_id="code")
    assert ask(rust_server, owner, body)["result"] == dict(ok=True, echo="[redacted]", raw="[redacted]", encoded="[redacted]")


def test_a_long_access_token_is_taken_and_kept(house, rust_server):
    house.padding = "x" * 5000  # a JWT with many roles
    owner, _, body = signed_up(house, rust_server)
    outcomes = [ask(rust_server, owner, body) for _ in range(2)]
    assert [outcome["state"] for outcome in outcomes] == ["completed"] * 2, outcomes[0]["result"]
    assert len(house.logins) == 1


def test_a_certificate_held_fast_counts_for_a_sign_in_on_the_system_and_for_no_other(monkeypatch, tmp_path, house, rust_server):
    """A device whose certificate no authority vouches for, with its own sign-in or one somewhere else."""
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    host, now, asked = local_address(), datetime.now(timezone.utc), []
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "geraet-09")])
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
                   .not_valid_after(now + timedelta(days=1))
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), False)
                   .sign(key, hashes.SHA256()))
    (tmp_path / "own.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "own.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                        serialization.NoEncryption()))
    pin = "SHA256:" + hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest()

    class Device(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            asked.append((self.path, self.headers.get("Authorization")))
            raw = json.dumps({"access_token": "device-token", "token_type": "Bearer", "expires_in": 3600}
                             if self.command == "POST" else {"product": "Synthetic Device"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_POST = do_GET

    server = ThreadingHTTPServer((host, 0), Device)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "own.pem", tmp_path / "own.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True).start()
    try:
        origin = f"https://{host}:{server.server_port}"
        owner, user = account()
        approve_targets(user, origin, house.sign_in)
        operations = [dict(id="status", title="Status", method="GET", path="/api/v1/status")]
        systems = []
        for number, token_url in enumerate((origin + "/oauth2/token", house.token_url)):
            body = access(house, origin=origin, token_url=token_url, operations=operations, title=f"Gerät {number}")
            assert save(rust_server, owner, body).status_code == 200
            free = next(row for row in owner.get("/api/infrastructure").json()["services"] if row["id"] == body["id"])
            entered = owner.post("/api/infrastructure/systems", json=dict(
                service_id=body["id"], name=f"geraet-{number}", kind="storage", location="", intro=free["intro"]["hash"], pin=pin))
            assert entered.status_code == 200, entered.text
            systems.append(entered.json()["id"])
        task = native_worker.running_task(user)
        for system_id, bearer in zip(systems, ("Bearer device-token", "Bearer issued-token-1")):
            asked.clear()
            read = native_worker.tool(task, "lumen_infrastructure_run", dict(system_id=system_id, command="GET /api/v1/status"))
            assert "Synthetic Device" in read["output"], read
            assert asked[-1] == ("/api/v1/status", bearer), asked
        assert len(house.logins) == 1
    finally:
        server.shutdown()
        server.server_close()
