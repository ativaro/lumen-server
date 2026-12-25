"""A stored service access is changed: the key tried before it replaces the old one, and what was permitted stays
for the same service at the same address."""
import hashlib
import ipaddress
import json
import ssl
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

import native_worker
from accounts import no_quiet
from database import connection
from gateway_app import app
from test_auth import account
from test_desktop_seat import app_session, bearer, pair
from test_infrastructure import (ORIGINS, SECRET, administrator, call, device as device, enter_api, follow_up, guide,  # noqa: F401
                                 local_address, run, sectioned, value)
from test_native_tools import offered  # noqa: F401
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_mcp_watch import peer as peer  # noqa: F401
from test_service_headers import gate

pytestmark = pytest.mark.usefixtures("isolated_database")
modern = pytest.mark.parametrize("peer", ["modern"], indirect=True)

OLD, NEW, WRONG = "synthetic-old-token-1111", "synthetic-new-token-2222", "synthetic-wrong-token-33"


def access(origin, **fields):
    return {"id": str(uuid4()), "title": "Speicher", "origin": origin, "token_secret": OLD, "always_on": True,
            "operations": [{"id": "status", "title": "Status", "path": "/api/status"}], **fields}


def post(rust_server, owner, body, **change):
    return rust_server.post("/api/services", headers=auth(owner), json={**body, **change})


def stored(identity):
    with connection() as db:
        return db.execute("SELECT config_cipher,revision FROM service_access WHERE id=%s", (identity,)).fetchone()


def status(rust_server, owner, body):
    response = rust_server.post(f"/api/services/{body['id']}/calls", headers=auth(owner),
                                json={"id": str(uuid4()), "operation": "status", "body": {}})
    return response.json()["status_code"] if response.status_code == 200 else response.status_code


def created(peer, rust_server, **fields):
    owner, user = account()
    peer["gate"] = gate("Authorization", "Bearer " + OLD)
    body = access(peer["origin"], **fields)
    assert post(rust_server, owner, body).status_code == 200
    return owner, user, body


def reading(monkeypatch, body):
    """What a run of a task reads over the access it was handed."""
    seen = []

    def respond(task, context, check, progress):
        seen.append(call(task["_native"], "lumen_service_read", dict(service_id=body["id"], operation="status"), 2))
        return "Gelesen."

    monkeypatch.setattr(native_worker, "run", respond)
    return seen


def task_of(owner, body):
    response = owner.post("/api/tasks", json={"prompt": "Lies den Stand.", "service_ids": [body["id"]], "idempotency_key": str(uuid4())})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def routine_of(owner, body):
    no_quiet(owner)
    response = owner.post("/api/routines", json={"name": "Stand prüfen", "kind": "assistant", "prompt": "Lies den Stand.",
                                                 "service_ids": [body["id"]]})
    assert response.status_code == 200, response.text
    return response.json()


def run_routine(owner, routine):
    """The clock starts the routine's next run."""
    owner.patch(f"/api/routines/{routine['id']}", json={"enabled": True, "revision": routine["revision"]}).raise_for_status()
    now = datetime.now(timezone.utc)
    with connection() as db:
        db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (now - timedelta(minutes=1), routine["id"]))
    native_worker.routine_tick(now)
    with connection() as db:
        return str(db.execute("SELECT id FROM tasks WHERE routine_id=%s ORDER BY created DESC LIMIT 1", (routine["id"],)).fetchone()["id"])


@modern
def test_a_new_token_is_tried_first_and_what_was_permitted_stays(monkeypatch, tmp_path, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "service-key"))
    operations = [{"id": "status", "title": "Status", "path": "/api/status"},
                  {"id": "change", "title": "Update", "method": "PATCH", "path": "/api/item/1"}]
    owner, _, body = created(peer, rust_server, operations=operations)
    routine, waiting = routine_of(owner, body), task_of(owner, body)
    asked = rust_server.post(f"/api/services/{body['id']}/calls", headers=auth(owner),
                             json={"id": str(uuid4()), "operation": "change", "body": {"title": "Erlaubt"}})
    assert asked.json()["state"] == "pending", asked.text
    events = owner.post("/api/code-library/service-inputs/" + body["id"], json={"revision": 1})
    assert events.status_code == 200, events.text
    peer["gate"] = gate("Authorization", "Bearer " + NEW)
    before = stored(body["id"])
    # A key the service refuses replaces nothing, and nothing of either key comes back.
    refused = post(rust_server, owner, body, revision=1, token_secret=WRONG, keep=True, check=True)
    assert refused.status_code == 424 and "nicht angenommen" in refused.text, refused.text
    assert WRONG not in refused.text and OLD not in refused.text and stored(body["id"]) == before
    saved = post(rust_server, owner, body, revision=1, token_secret=NEW, keep=True, check=True)
    assert saved.status_code == 200, saved.text
    assert (saved.json()["checked"], saved.json()["revision"]) == ("accepted", 1) and NEW not in saved.text
    assert status(rust_server, owner, body) == 200
    # The change that waited for the person's Erlaubnis still takes it, sent with the new token, and the event
    # input still answers.
    peer["bearer"] = "Bearer " + NEW
    allowed = rust_server.post(f"/api/services/calls/{asked.json()['id']}/approve", headers=auth(owner))
    assert allowed.status_code == 200 and allowed.json()["state"] == "completed", allowed.text
    event = TestClient(app).post(events.json()["path"], headers={"Authorization": "Bearer " + events.json()["token"]},
                                 json={"id": "event-1", "event": "ready", "text": "Synthetic event"})
    assert event.status_code == 200, event.text
    # The task made before and the routine's next run still read, with the new token.
    seen = reading(monkeypatch, body)
    native_worker.execute(waiting)
    native_worker.execute(run_routine(owner, routine))
    assert len(seen) == 2 and [value(result)["status"] for result in seen] == [200, 200], seen


@modern
def test_saving_all_the_same_is_the_persons_word(peer, rust_server):
    owner, _, body = created(peer, rust_server)
    peer["gate"] = gate("Authorization", "Bearer " + NEW)
    assert post(rust_server, owner, body, revision=1, token_secret=WRONG, keep=True, check=True).status_code == 424
    saved = post(rust_server, owner, body, revision=1, token_secret=WRONG, keep=True, check=False)
    assert saved.status_code == 200 and "checked" not in saved.json() and saved.json()["revision"] == 1
    assert status(rust_server, owner, body) == 401


@modern
def test_name_and_header_change_without_entering_the_token(peer, rust_server):
    owner, _, body = created(peer, rust_server, auth="api_key", header="X-API-KEY", lead="Key ")
    peer["gate"] = gate("X-API-KEY", "Key " + OLD)
    blank = {"revision": 1, "token_secret": "", "keep": True, "check": True}
    # The name alone, the way of sending left as it is: nothing about the key changed, so nothing is tried.
    renamed = post(rust_server, owner, {k: v for k, v in body.items() if k not in ("auth", "header", "lead")}, **blank, title="Neuer Name")
    assert renamed.status_code == 200 and "checked" not in renamed.json(), renamed.text
    assert status(rust_server, owner, body) == 200
    listed = rust_server.get("/api/services", headers=auth(owner))
    assert listed.json()[0]["sent"] == {"auth": "api_key", "header": "X-API-KEY", "prefix": "Token", "text": True}
    assert "Key " not in listed.text and OLD not in listed.text
    # Another header and text, the token kept: tried with the stored token before it is stored.
    peer["gate"] = gate("Authorization", "Token " + OLD)
    moved = post(rust_server, owner, body, **blank, auth="api_key", header="Authorization", lead="Token ")
    assert moved.status_code == 200 and moved.json()["checked"] == "accepted", moved.text
    assert status(rust_server, owner, body) == 200


def listening(tmp_path, host):
    """A second service on another port, with the peer's certificate; it keeps the Authorization it is sent."""
    got = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            got.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer((host, 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, got


@modern
def test_the_text_before_the_token_does_not_follow_another_address(peer, rust_server, tmp_path):
    host = urlsplit(peer["origin"]).hostname
    server, got = listening(tmp_path, host)
    elsewhere = f"https://{host}:{server.server_port}"
    admin, _ = administrator()
    assert admin.post(ORIGINS, json={"origin": elsewhere}).status_code == 200
    owner, _, body = created(peer, rust_server, auth="api_key", header="Authorization", lead="PVEAPIToken=reader!")
    before = stored(body["id"])
    # What "as before" sends: the way of sending is left as it is, the token is entered for the new address.
    kept = dict(revision=1, origin=elsewhere, auth="", header="Authorization", lead="", token_secret=NEW, keep=True, check=True)
    refused = post(rust_server, owner, body, **kept)
    assert refused.status_code == 400 and "Text vor dem Token" in refused.text, refused.text
    assert got == [] and stored(body["id"]) == before
    # Entered anew for that address, it goes there with the new token.
    entered = post(rust_server, owner, body, **{**kept, "auth": "api_key", "lead": "Key "})
    server.shutdown()
    assert entered.status_code == 200 and entered.json()["checked"] == "accepted", entered.text
    assert got == ["Key " + NEW]


@modern
def test_a_locked_access_stays_locked_without_its_passphrase(peer, rust_server):
    owner, _, body = created(peer, rust_server, always_on=False)
    rust_server.rust_restart()
    assert status(rust_server, owner, body) == 423
    renamed = post(rust_server, owner, body, revision=1, token_secret="", title="Neuer Name", keep=True)
    assert renamed.status_code == 200 and renamed.json()["unlocked"] is False and status(rust_server, owner, body) == 423
    assert post(rust_server, owner, body, revision=1, token_secret="", title="Neuer Name").json()["unlocked"] is False
    # Its token is not used to try a change, and unattended use is not opened without it.
    shut = post(rust_server, owner, body, revision=2, token_secret="", auth="api_key", header="X-API-KEY", check=True)
    assert shut.status_code == 424 and "gesperrt" in shut.text, shut.text
    assert post(rust_server, owner, body, revision=2, token_secret="", always_on=True).status_code == 403
    entered = post(rust_server, owner, body, revision=2, always_on=True)
    assert entered.status_code == 200 and entered.json()["unlocked"] is True, entered.text


@modern
@pytest.mark.parametrize("change", [
    {"operations": [{"id": "status", "title": "Status", "path": "/api/other"}]},
    {"origin": "elsewhere", "token_secret": NEW},
    "revoked",
])
def test_another_address_other_actions_or_a_revocation_end_what_was_permitted(monkeypatch, tmp_path, peer, rust_server, change):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    admin, _ = administrator()
    elsewhere = f"https://{local_address()}:1"
    assert admin.post(ORIGINS, json={"origin": elsewhere}).status_code == 200
    owner, _, body = created(peer, rust_server)
    waiting = task_of(owner, body)
    if change == "revoked":
        rust_server.delete(f"/api/services/{body['id']}", headers=auth(owner)).raise_for_status()
        change = {}
    # A stored token goes to the address it was entered for, and to no other.
    elif "origin" in change:
        change = {**change, "origin": elsewhere}
        kept = post(rust_server, owner, body, revision=1, origin=change["origin"], token_secret="", keep=True)
        assert kept.status_code == 400 and "Token neu eingeben" in kept.text, kept.text
    saved = post(rust_server, owner, body, revision=1, keep=True, **change)
    assert saved.status_code == 200 and saved.json()["revision"] == 2, saved.text
    seen = reading(monkeypatch, body)
    native_worker.execute(waiting)
    assert len(seen) == 1 and seen[0]["isError"], seen


@modern
def test_another_account_and_a_desktop_without_the_key_change_nothing(peer, rust_server):
    owner, user, body = created(peer, rust_server)
    other, _ = account()
    before = stored(body["id"])
    for revision in (0, 1):
        foreign = post(rust_server, other, body, revision=revision, token_secret=WRONG, keep=True, check=True)
        assert foreign.status_code in (403, 409, 424) and OLD not in foreign.text, foreign.text
        assert stored(body["id"]) == before
    assert rust_server.get("/api/services", headers=auth(other)).json() == []
    # Her chat window of the desktop holds what the device holds; changing needs her own key there, as making does.
    desktop = pair(owner)
    changed = {**body, "revision": 1, "token_secret": NEW, "keep": True}
    plain, _ = app_session(bearer(desktop["token"]), user, desktop, app="chat")
    for asked in (access(peer["origin"]), changed):
        refused = rust_server.post("/api/services", headers=auth(plain), json=asked)
        assert refused.status_code == 403 and "Schlüssel der Person" in refused.text, refused.text
    assert stored(body["id"]) == before
    keyed, _ = app_session(bearer(desktop["seat_token"]), user, desktop, app="chat")
    saved = rust_server.post("/api/services", headers=auth(keyed), json=changed)
    assert saved.status_code == 200, saved.text


def test_a_system_keeps_its_findings_and_approvals_and_holds_its_address(monkeypatch, device, rust_server):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    admin, _ = administrator()
    owner, user = account()
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    body = access(device.origin, auth="api_key", header="X-API-KEY", token_secret=WRONG,
                  operations=[{"id": "keyed", "title": "Status", "path": "/api/v1/keyed"}])
    assert post(rust_server, owner, body).status_code == 200
    assert enter_api(owner, body)[1].status_code == 200
    system = owner.get("/api/infrastructure").json()["systems"][0]
    owner.post("/api/documents", json=dict(kind="note", title="Stand", collection=system["collection"], ai_allowed=True, body=sectioned(
        "Zweck: Stand lesen.\n\n- liest: `GET /api/v1/keyed`\n- ändert: `POST /api/v1/update/install`\n", system["name"]))).raise_for_status()
    note = guide(owner.get("/api/infrastructure").json(), "Stand")
    owner.post("/api/infrastructure/guides", json=dict(system_id=system["id"], note_id=note["id"], hash=note["hash"])).raise_for_status()

    def lumen(do):
        def respond(task, context, check, progress):
            do(task["_native"])
            check()
            return "Erledigt."

        monkeypatch.setattr(native_worker, "respond", respond)
        _, task = run(follow_up(owner, "Lies den Stand.").json()["id"])
        assert task["state"] == "completed", task["error"]

    lumen(lambda native: value(call(native, "lumen_infrastructure_record", {"items": [dict(
        kind="finding", area="compute", aspect="stability", severity="notice", title="Befund bleibt", text="", system_id=system["id"])]}, 30)))

    # A standing Erlaubnis („ohne Rückfrage“) for the guide's changing line, as the person would have allowed it.
    given = guide(owner.get("/api/infrastructure").json(), "Stand")
    with connection() as db:
        db.execute("INSERT INTO infrastructure_allowances(id,user_id,system_id,note_id,hash,guide,line) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                   (str(uuid4()), user["id"], system["id"], given["id"], given["hash"], "Stand", "POST /api/v1/update/install"))

    def held():
        page = owner.get("/api/infrastructure").json()
        note = guide(page, "Stand")
        return ([row["title"] for row in page["findings"]], [(row["id"], row["name"]) for row in page["systems"]],
                (note["state"], note["approval_id"]), page["systems"][0]["level"],
                [(row["line"], row["resting"]) for row in page["systems"][0]["without_asking"]])

    before = held()
    assert before[0] == ["Befund bleibt"] and before[2][0] == "approved" and [line for line, _ in before[4]] == ["POST /api/v1/update/install"]
    # The key had expired: the new one is tried on the system and takes its place.
    saved = post(rust_server, owner, body, revision=1, token_secret=SECRET, keep=True, check=True)
    assert saved.status_code == 200 and saved.json()["checked"] == "accepted", saved.text
    assert held() == before and stored(body["id"])["revision"] == 1
    read = {}
    lumen(lambda native: read.update(value(call(native, "lumen_infrastructure_run", dict(system_id=system["id"], command="GET /api/v1/keyed"), 31))))
    assert read["http_status"] == 200, read
    # Under a system the address stays: its approvals were given for that device.
    elsewhere = f"https://{local_address()}:1"
    assert admin.post(ORIGINS, json={"origin": elsewhere}).status_code == 200
    moved = post(rust_server, owner, body, revision=1, origin=elsewhere, token_secret=NEW, keep=True)
    assert moved.status_code == 409 and "benutzt diesen Zugang" in moved.text, moved.text

    # The key exchange of the system tries the same way, and keeps the same.
    exchange = f"/api/infrastructure/systems/{system['id']}/secret"
    refused = owner.post(exchange, json={"token_secret": WRONG, "check": True, "keep": True})
    assert refused.status_code == 424 and "nicht angenommen" in refused.text and WRONG not in refused.text, refused.text
    taken = owner.post(exchange, json={"token_secret": SECRET, "check": True, "keep": True})
    assert taken.json() == {"ok": True, "checked": "accepted"} and stored(body["id"])["revision"] == 1, taken.text
    # Whoever manages the shared inventory replaces the key the same way; the owner's permissions stay.
    manager, managing = account()
    assert owner.post("/api/infrastructure/shares", json=dict(email=managing["email"], role="manage")).status_code == 200
    theirs = f"{exchange}?owner={user['id']}"
    assert manager.post(theirs, json={"token_secret": WRONG, "check": True, "keep": True}).status_code == 424
    shared = manager.post(theirs, json={"token_secret": SECRET, "check": True, "keep": True})
    assert shared.json() == {"ok": True, "checked": "accepted"} and stored(body["id"])["revision"] == 1, shared.text

    # Locked, or under the Not-Aus, nothing is sent; the person may still store the key.
    before_requests = len(device.requests)
    for path, on, off in ((f"/api/infrastructure/systems/{system['id']}/lock", {"locked": True}, {"locked": False}),
                          ("/api/infrastructure/stop", {"stopped": True}, {"stopped": False})):
        owner.post(path, json=on).raise_for_status()
        held_back = post(rust_server, owner, body, revision=1, token_secret=NEW, keep=True, check=True)
        assert held_back.status_code == 424 and "nichts gesendet" in held_back.text, held_back.text
        assert owner.post(exchange, json={"token_secret": NEW, "check": True}).status_code in (409, 423, 424)
        owner.post(path, json=off).raise_for_status()
    assert len(device.requests) == before_requests


def test_a_sign_in_page_is_stored_and_not_called_accepted(device, rust_server):
    admin, _ = administrator()
    owner, _ = account()
    assert admin.post(ORIGINS, json={"origin": device.origin}).status_code == 200
    body = access(device.origin, operations=[{"id": "status", "title": "Start", "path": "/"}])
    assert post(rust_server, owner, body).status_code == 200
    saved = post(rust_server, owner, body, revision=1, token_secret=NEW, keep=True, check=True)
    assert saved.status_code == 200 and saved.json()["checked"] == "unclear", saved.text
    assert NEW not in saved.text and "Synthetic OS" not in saved.text
    # Without a reading action there is nothing to try the key with.
    writes = [{"id": "install", "title": "Update", "method": "POST", "path": "/api/v1/update/install"}]
    none = post(rust_server, owner, body, revision=1, operations=writes, check=True)
    assert none.status_code == 424 and "keine lesende Aktion" in none.text and device.bodies == [], none.text


def test_the_check_trusts_the_certificate_held_fast_for_the_system(monkeypatch, tmp_path, device, rust_server):
    """A device with a certificate of its own, as many are: only the system's pin lets Lumen reach it."""
    host, now = local_address(), datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "geraet")])
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
                   .not_valid_after(now + timedelta(days=1))
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(host))]), False)
                   .sign(key, hashes.SHA256()))
    (tmp_path / "own.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "own.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                          serialization.NoEncryption()))
    pin = "SHA256:" + hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            status = 200 if self.headers.get("Authorization") == "Bearer " + NEW else 401
            raw = json.dumps({"ok": status == 200}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer((host, 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "own.pem", tmp_path / "own.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=lambda: server.serve_forever(poll_interval=.05), daemon=True).start()
    try:
        monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
        admin, _ = administrator()
        owner, _ = account()
        origin = f"https://{host}:{server.server_port}"
        assert admin.post(ORIGINS, json={"origin": origin}).status_code == 200
        body = access(origin)
        assert post(rust_server, owner, body).status_code == 200
        unheld = post(rust_server, owner, body, revision=1, token_secret=NEW, keep=True, check=True)
        assert unheld.status_code == 424 and "nicht geantwortet" in unheld.text, unheld.text
        free = next(row for row in owner.get("/api/infrastructure").json()["services"] if row["id"] == body["id"])
        assert owner.post("/api/infrastructure/systems", json=dict(service_id=body["id"], name="geraet", kind="storage", location="",
                                                                   intro=free["intro"]["hash"], pin=pin)).status_code == 200
        refused = post(rust_server, owner, body, revision=1, token_secret=WRONG, keep=True, check=True)
        assert refused.status_code == 424 and "nicht angenommen" in refused.text, refused.text
        saved = post(rust_server, owner, body, revision=1, token_secret=NEW, keep=True, check=True)
        assert saved.status_code == 200 and saved.json()["checked"] == "accepted", saved.text
    finally:
        server.shutdown()
        server.server_close()
