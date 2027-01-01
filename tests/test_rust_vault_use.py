"""vault2: native one-use Vault consent against real local peers; credentials are never echoed."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import socket
import ssl
import threading
from urllib.parse import parse_qs
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from fastapi import HTTPException
import pytest

from rust_tool_fixture import drive_tools as drive_tools, receipt, running
import native_worker
import tool_dispatch as assistant_tools
from database import connection
from test_auth import account
from test_run_continuity import folder, keep, started

pytestmark = pytest.mark.usefixtures("isolated_database", "vault_storage", "drive_tools")
SECRET = "synthetic-vault-only-secret-12345"
ORIGIN = "https://vault-fixture.example"
BLOB = bytes.fromhex("03d9a29a67fb4bb501000400") + b"fixture"


def lan_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]


class Peer:
    """A local service on a non-loopback address; the native connector rejects loopback."""

    def __init__(self, context=None):
        self.requests, self.handler, host, peer = [], (lambda request: (200, [], {"ok": True})), lan_address(), self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                request = dict(method=self.command, path=self.path, headers=self.headers, body=body)
                peer.requests.append(request)
                status, headers, value = peer.handler(request)
                payload = value if isinstance(value, bytes) else json.dumps(value).encode()
                self.send_response(status)
                for name, header in [("Content-Type", "application/json"), *headers]:
                    self.send_header(name, header)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer

        self.server = ThreadingHTTPServer((host, 0), Handler)
        if context:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.origin = f"{'https' if context else 'http'}://{host}:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def peers(monkeypatch, tmp_path):
    host = ipaddress.ip_address(lan_address())
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic Vault peer")])
    now = datetime.now(timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
          .not_valid_after(now + timedelta(days=1)).add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
          .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), True)
          .sign(key, hashes.SHA256()))
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(host))]))
            .issuer_name(name).public_key(leaf_key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(host)]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .sign(key, hashes.SHA256()))
    ca_file, cert_file, key_file = tmp_path / "ca.pem", tmp_path / "peer.pem", tmp_path / "peer.key"
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_file.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    # Read when the native owner starts, i.e. on the first native request of the test.
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))
    started = []

    def make(tls=True):
        started.append(Peer(context if tls else None))
        return started[-1]
    yield make
    for peer in started:
        peer.close()


def setup(monkeypatch, origin=ORIGIN, kind="token", allowed=True):
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", origin if allowed else "")
    client, user = account()
    version = str(uuid4())
    client.post("/api/vault/personal/versions/" + version, content=BLOB).raise_for_status()
    entry = dict(id=str(uuid4()), title="Synthetic API", kind=kind, origin=origin)
    body = dict(scope="personal", version_id=version, entries=[entry])
    client.put("/api/vault/assistant/catalogue", json=body).raise_for_status()
    return client, user, body, entry


def tool(client, user, name, arguments, task=None, call=None):
    """The tool body with its receipt: a repeated `call` replays there, and changed arguments are refused."""
    import native_tool
    task = task or running(client, user)
    return native_tool.execute(task, name, arguments, call or receipt(task, name, arguments))


def token_request(client, user, entry, method="POST", path="/api/items", body=None):
    arguments = dict(scope="personal", entry_id=entry["id"], method=method, path=path, reason="Create one item")
    if method not in ("GET", "DELETE"):
        arguments["body"] = body if body is not None else {"name": "sample"}
    return tool(client, user, "lumen_vault_request", arguments)


def token(target, **change):
    return {**dict(origin=target, auth="bearer", header="X-API-Key", id_header="", token_id="", token_secret=SECRET), **change}


def login(origin, **extra):
    return dict(origin=origin, auth="login", username="synthetic-user", password=SECRET, **extra)


def approve(client, identity, envelope, **kwargs):
    return client.post(f"/api/vault/assistant/requests/{identity}/approve", json=envelope, **kwargs)


def stored(user):
    with connection(user["id"]) as db:
        return json.dumps(db.execute("SELECT action,result,state FROM vault_use_requests").fetchall(), default=str)


def test_token_action_runs_once_with_exact_consent_and_no_secret_echo(peers, monkeypatch):
    peer = peers()
    peer.handler = lambda request: (200, [], {"saved": True})
    client, user, _, entry = setup(monkeypatch, peer.origin)
    proposal = token_request(client, user, entry)
    assert proposal["state"] == "pending" and not proposal["target_approval_required"] and peer.requests == []
    assert proposal["can_approve_target"] is False
    stranger, _ = account()
    assert approve(stranger, proposal["id"], token(peer.origin)).status_code == 409
    assert approve(client, proposal["id"], token(peer.origin), headers={"X-Lumen-CSRF": "wrong"}).status_code == 403
    assert approve(client, proposal["id"], token(peer.origin, token_secret="")).status_code == 422
    assert approve(client, proposal["id"], token(peer.origin, origin="https://elsewhere.invalid")).status_code == 422
    assert approve(client, proposal["id"], token(peer.origin, token_secret=SECRET + "\r\nInjected: yes")).status_code == 422
    assert client.post(f"/api/vault/assistant/requests/{proposal['id']}/approve", content=b"{").status_code == 422
    assert client.post(f"/api/vault/assistant/requests/{proposal['id']}/approve", content=b" " * 20001).status_code == 413
    client.post(f"/api/vault/assistant/requests/{proposal['id']}/decline").raise_for_status()
    assert approve(client, proposal["id"], token(peer.origin)).status_code == 409
    assert peer.requests == []

    proposal = token_request(client, user, entry)
    result = approve(client, proposal["id"], token(peer.origin))
    assert result.status_code == 200, result.text
    assert result.json() == {"state": "completed", "result": {"http_status": 200, "data": {"saved": True}, "untrusted_content": True}}
    assert len(peer.requests) == 1
    sent = peer.requests[0]
    assert (sent["method"], sent["path"], json.loads(sent["body"])) == ("POST", "/api/items", {"name": "sample"})
    assert sent["headers"]["Authorization"] == "Bearer " + SECRET and sent["headers"].get("X-API-Key") is None
    assert sent["headers"]["Accept-Encoding"] == "identity"
    assert approve(client, proposal["id"], token(peer.origin)).status_code == 409 and len(peer.requests) == 1
    status = client.get(f"/api/vault/assistant/requests/{proposal['id']}")
    assert status.json()["state"] == "completed" and SECRET not in status.text
    described = tool(client, user, "lumen_vault_request_status", {"id": proposal["id"]})
    assert described["result"]["data"] == {"saved": True}
    assert SECRET not in stored(user) + json.dumps(described, default=str)

    # Custom header pairs keep their names; reflection of a write is uncertain and never stored.
    peer.handler = lambda request: (200, [], {"token": SECRET})
    proposal = token_request(client, user, entry)
    pair = token(peer.origin, auth="headers", header="X-Api-Key", id_header="X-Api-Id", token_id="synthetic-id")
    assert approve(client, proposal["id"], pair).json() == {"state": "uncertain", "result": None}
    assert peer.requests[-1]["headers"]["X-Api-Key"] == SECRET and peer.requests[-1]["headers"]["X-Api-Id"] == "synthetic-id"
    peer.handler = lambda request: (200, [], {"echo": "Token synthetic-id:" + SECRET})
    proposal = token_request(client, user, entry, method="GET", path="/status")
    pair = token(peer.origin, auth="token_pair", token_id="synthetic-id")
    assert approve(client, proposal["id"], pair).json() == {"state": "failed", "result": None}
    assert peer.requests[-1]["headers"]["Authorization"] == "Token synthetic-id:" + SECRET
    for denied in ("Authorization", "Cookie", "Sec-Fetch-Site", "Proxy-Authorization", "bad header"):
        proposal = token_request(client, user, entry)
        assert approve(client, proposal["id"], token(peer.origin, auth="api_key", header=denied)).status_code == 422
    assert SECRET not in stored(user)


def test_bearer_expiry_version_change_hidden_entry_and_removed_catalogue_deny_use(peers, monkeypatch):
    peer = peers()
    client, user, body, entry = setup(monkeypatch, peer.origin)
    proposal = token_request(client, user, entry)
    device = client.post("/api/devices", json={"name": "Synthetic Vault", "capabilities": ["vault_sync"]}).json()
    bearer = {"Authorization": "Bearer " + device["token"], "Cookie": "", "X-Lumen-CSRF": ""}
    assert approve(client, proposal["id"], token(peer.origin), headers=bearer).status_code == 401
    with connection() as db:
        db.execute("UPDATE vault_use_requests SET expires=now()-interval '1 second' WHERE id=%s", (proposal["id"],))
    assert approve(client, proposal["id"], token(peer.origin)).status_code == 409

    proposal = token_request(client, user, entry)
    client.post("/api/vault/personal/versions/" + str(uuid4()), params=dict(expected=body["version_id"]),
                content=BLOB + b"new").raise_for_status()
    found = tool(client, user, "lumen_vault_entries", {})
    assert found["entries"] == [] and found["catalogue_state"] == "needs_refresh"
    assert client.get(f"/api/vault/assistant/requests/{proposal['id']}").status_code == 404
    assert approve(client, proposal["id"], token(peer.origin)).status_code == 409
    with pytest.raises(HTTPException) as stale:
        token_request(client, user, entry)
    assert stale.value.status_code == 409 and stale.value.detail.startswith("Eintragsverzeichnis fehlt")
    client.delete("/api/vault/assistant/catalogue?scope=personal").raise_for_status()
    assert approve(client, proposal["id"], token(peer.origin)).status_code == 409
    assert peer.requests == []


def test_hidden_entry_disappears_from_search_requests_and_use(peers, monkeypatch):
    peer = peers()
    client, user, body, entry = setup(monkeypatch, peer.origin)
    pending = token_request(client, user, entry)
    client.put("/api/vault/assistant/catalogue", json={**body, "entries": []}).raise_for_status()
    for query in ("", entry["title"], entry["origin"]):
        result = tool(client, user, "lumen_vault_entries", {"query": query})
        assert result["entries"] == [] and result["next_offset"] is None
    assert client.get("/api/vault/assistant/requests").json() == []
    assert approve(client, pending["id"], token(peer.origin)).status_code == 409
    with pytest.raises(HTTPException) as hidden:
        token_request(client, user, entry)
    assert hidden.value.status_code == 400
    assert peer.requests == []


def test_an_entry_that_left_the_catalogue_leaves_no_name_in_requests_and_receipts(peers, monkeypatch):
    peer = peers()
    client, user, body, entry = setup(monkeypatch, peer.origin)
    task = running(client, user)
    task = task if isinstance(task, dict) else dict(task)
    assert assistant_tools.invoke(task, "lumen_vault_entries", {})["entries"]
    token_request(client, user, entry)
    def words():
        with connection() as db:
            return db.execute("SELECT arguments::text||coalesce(result::text,'') t FROM assistant_tool_calls"
                              " UNION ALL SELECT title||origin||reason FROM vault_use_requests").fetchall()

    # In the bin, hidden from Lumen or a conflict copy: gone from the catalogue, not from her vault.
    client.put("/api/vault/assistant/catalogue", json={**body, "entries": []}).raise_for_status()
    assert any(entry["title"] in row["t"] for row in words())
    client.put("/api/vault/assistant/catalogue",
               json={**body, "entries": [], "deleted": [entry["id"]]}).raise_for_status()
    kept = words()
    assert kept and not any(entry["title"] in row["t"] or entry["origin"] in row["t"] for row in kept), kept


def test_unapproved_target_persists_intent_and_stays_blocked_before_network(peers, monkeypatch):
    peer = peers()
    client, user, _, entry = setup(monkeypatch, peer.origin, allowed=False)
    pending = token_request(client, user, entry)
    assert pending["state"] == "pending" and pending["target_approval_required"]
    denied = approve(client, pending["id"], token(peer.origin))
    assert denied.status_code == 400
    assert denied.json()["detail"] == "Dieses Dienstziel ist noch nicht von der Serververwaltung freigegeben."
    assert client.get(f"/api/vault/assistant/requests/{pending['id']}").json()["state"] == "pending"
    assert peer.requests == []


def test_shared_membership_revocation_hides_labels_and_denies_use(peers, monkeypatch):
    peer = peers()
    owner, _, _, entry = setup(monkeypatch, peer.origin)
    reader, user = account()
    shared = owner.post("/api/vault/shared", json={"title": "Synthetic shared"}).json()
    route = "/api/vault/shared/" + shared["id"]
    version = str(uuid4())
    owner.post(route + "/versions/" + version + "?epoch=1", content=BLOB).raise_for_status()
    owner.post(route + "/members", json={"email": user["email"], "role": "reader"}).raise_for_status()
    scope = "shared/" + shared["id"]
    reader.put("/api/vault/assistant/catalogue", json=dict(scope=scope, version_id=version, entries=[entry])).raise_for_status()
    pending = tool(reader, user, "lumen_vault_request", dict(scope=scope, entry_id=entry["id"], method="GET",
                                                            path="/status", reason="Read service status"))
    assert pending["scope"] == scope
    with pytest.raises(HTTPException) as personal_only:
        tool(reader, user, "lumen_vault_mcp_propose", dict(entry_id=entry["id"], title="MCP", reason="Connect"))
    assert personal_only.value.status_code == 409
    owner.post(route + "/versions/" + str(uuid4()) + "?epoch=1&expected=" + version + "&revoke=" + str(user["id"]),
               content=BLOB + b"new-key").raise_for_status()
    assert reader.get("/api/vault/assistant/catalogue").json() == []
    assert reader.get("/api/vault/assistant/requests").json() == []
    assert approve(reader, pending["id"], token(peer.origin)).status_code == 404
    assert peer.requests == []


def test_login_plan_keeps_cookies_tokens_and_captures_inside_the_connector(peers, monkeypatch):
    peer = peers(tls=False)
    cookie, bearer = "cookie-private-7654321", "private-token-654321"

    def handler(request):
        if request["path"] == "/login":
            assert json.loads(request["body"]) == {"username": "synthetic-user", "password": SECRET, "text": "日本語 · Grüße"}
            return 200, [("Set-Cookie", f"session={cookie}; Path=/; HttpOnly")], {"token": bearer, "password": SECRET}
        assert request["headers"]["Cookie"] == "session=" + cookie
        if request["path"] == "/flows/flow-7":
            assert parse_qs(request["body"].decode()) == {"code": ["flow-7"], "password": [SECRET]}
            return 200, [], {"accepted": True}
        assert request["headers"]["Authorization"] == "Bearer " + bearer
        if request["path"] == "/redirect":
            return 302, [("Location", "http://elsewhere.invalid/")], {}
        if request["path"] == "/profile":
            return 200, [], {"ok": True, "name": "Synthetic"}
        return 200, [], {"cookie": cookie} if request["path"] == "/reflection" else {"ok": True, "id": "flow-7"}
    peer.handler = handler
    client, user, _, entry = setup(monkeypatch, peer.origin, kind="login")
    found = tool(client, user, "lumen_vault_entries", {"query": "synthetic"})["entries"][0]
    assert found["http_request_supported"] and not found["api_request_supported"]
    steps = [
        dict(method="POST", path="/login", body={"username": {"$vault": "username"}, "password": {"$vault": "password"},
                                                 "text": "日本語 · Grüße"}, capture_token="/token"),
        dict(method="GET", path="/status", capture_values={"flow": "/id"}),
        dict(method="POST", path="/flows/{flow}", encoding="form_urlencoded",
             body={"code": {"$response": "flow"}, "password": {"$vault": "password"}}),
        dict(method="GET", path="/profile", expect={"pointer": "/ok", "equals": True}),
        dict(method="GET", path="/reflection"),
    ]
    arguments = dict(scope="personal", entry_id=entry["id"], requests=steps, reason="Use the documented login")
    task = running(client, user)
    call = receipt(task, "lumen_vault_http_request", arguments)
    proposal = tool(client, user, "lumen_vault_http_request", arguments, task, call)
    assert proposal["action"]["requests"][2]["encoding"] == "form_urlencoded"
    assert "encoding" not in proposal["action"]["requests"][0]
    assert tool(client, user, "lumen_vault_http_request", arguments, task, call)["id"] == proposal["id"]
    # The receipt binds the proposal to its exact arguments: the body reads them from the receipt.
    with connection() as db:
        stored_arguments = db.execute("SELECT arguments FROM assistant_tool_calls WHERE id=%s", (call,)).fetchone()["arguments"]
    assert stored_arguments == arguments
    # Plain HTTP needs the separate plaintext consent in the confirmed envelope.
    assert approve(client, proposal["id"], login(peer.origin)).status_code == 422
    assert approve(client, proposal["id"], token(peer.origin)).status_code == 422
    result = approve(client, proposal["id"], login(peer.origin, allow_plaintext=True))
    assert result.status_code == 200, result.text
    value = result.json()
    assert value["state"] == "completed", value
    receipts = value["result"]["steps"]
    assert [s["http_status"] for s in receipts] == [200] * 5
    assert receipts[0] == {"http_status": 200, "untrusted_content": True, "response_withheld": True,
                           "authentication_verified": False, "token_stored": True}
    assert receipts[1]["response_withheld"] and receipts[2]["response_withheld"]
    assert receipts[3]["data"] == {"ok": True, "name": "Synthetic"} and receipts[3]["expectation_met"] is True
    assert receipts[4]["response_withheld"] and "data" not in receipts[4]
    assert approve(client, proposal["id"], login(peer.origin, allow_plaintext=True)).status_code == 409
    assert len(peer.requests) == 5
    for private in (SECRET, cookie, bearer):
        assert private not in result.text + stored(user)

    plan = dict(arguments, requests=[steps[0], dict(method="GET", path="/redirect"), dict(method="GET", path="/never")])
    proposal = tool(client, user, "lumen_vault_http_request", plan)
    result = approve(client, proposal["id"], login(peer.origin, allow_plaintext=True)).json()
    assert result["state"] == "uncertain" and result["result"]["error"] == "plan_stopped"
    assert all(r["path"] != "/never" for r in peer.requests)


@pytest.mark.parametrize("revoke", ["catalogue", "session", "target"])
def test_live_approval_is_rechecked_between_steps(peers, monkeypatch, revoke):
    peer = peers(tls=False)
    client, user, body, entry = setup(monkeypatch, peer.origin, kind="login", allowed=revoke != "target")
    if revoke == "target":
        with connection() as db:
            db.execute("INSERT INTO service_origins(origin,purpose,approved_by) VALUES(%s,'service',%s)", (peer.origin, user["id"]))

    def handler(request):
        with connection() as db:
            if revoke == "catalogue":
                db.execute("UPDATE vault_catalogues SET entries='[]'::jsonb WHERE user_id=%s", (user["id"],))
            elif revoke == "session":
                db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s",
                           (client.headers["X-Lumen-CSRF"],))
            else:
                db.execute("DELETE FROM service_origins WHERE origin=%s", (peer.origin,))
        return 200, [], {"ok": True}
    peer.handler = handler
    steps = [dict(method="POST", path="/write-one", body={}), dict(method="POST", path="/write-two", body={})]
    proposal = tool(client, user, "lumen_vault_http_request",
                    dict(scope="personal", entry_id=entry["id"], requests=steps, reason="Two writes"))
    response = approve(client, proposal["id"], login(peer.origin, allow_plaintext=True))
    assert response.status_code == 200, response.text
    result = response.json()
    assert [r["path"] for r in peer.requests] == ["/write-one"]
    if revoke == "catalogue":
        # Revoked scope authority cannot receive the reply of the step that already ran.
        assert result == {"state": "uncertain", "result": None}
        return
    assert result["state"] == "uncertain" and result["result"]["error"] == "plan_stopped"
    assert result["result"]["steps"] == [{"http_status": 200, "untrusted_content": True, "data": {"ok": True}}]


def test_parallel_confirmation_sends_only_once(peers, monkeypatch):
    peer = peers()
    entered, release = threading.Event(), threading.Event()

    def handler(request):
        entered.set()
        assert release.wait(5)
        return 200, [], {}
    peer.handler = handler
    client, user, _, entry = setup(monkeypatch, peer.origin)
    pending = token_request(client, user, entry)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(approve, client, pending["id"], token(peer.origin))
        assert entered.wait(10)
        try:
            assert approve(client, pending["id"], token(peer.origin)).status_code == 409
        finally:
            release.set()
        assert first.result().json()["state"] == "completed"
    assert len(peer.requests) == 1


def test_tool_views_expose_labels_and_proposals_but_no_approval_or_secret(peers, monkeypatch):
    peer = peers()
    client, user, body, entry = setup(monkeypatch, peer.origin)
    login_entry = dict(id=str(uuid4()), title="Synthetic login", kind="login", origin="")
    extra = [dict(id=str(uuid4()), title=f"Bulk {i:02d}", kind="note") for i in range(25)]
    client.put("/api/vault/assistant/catalogue", json={**body, "entries": [entry, login_entry, *extra]}).raise_for_status()
    task = running(client, user)
    assert not any("approve" in t["name"] for t in assistant_tools.catalogue(task))
    first = tool(client, user, "lumen_vault_entries", {})
    assert first["catalogue_state"] == "current" and first["next_offset"] == 20 and len(first["entries"]) == 20
    assert first["requires_confirmation"] and not first["secrets_available"]
    assert len(tool(client, user, "lumen_vault_entries", {"offset": 20})["entries"]) == 7
    by_id = {e["id"]: e for e in tool(client, user, "lumen_vault_entries", {"query": "SYNTHETIC"})["entries"]}
    assert by_id[entry["id"]]["api_request_supported"] and not by_id[login_entry["id"]]["http_request_supported"]
    assert tool(client, user, "lumen_vault_status", {})[0]["id"] == body["version_id"]
    stranger_client, stranger = account()
    assert tool(stranger_client, stranger, "lumen_vault_entries", {})["catalogue_state"] == "not_published"
    with pytest.raises(HTTPException) as unknown:
        tool(client, user, "lumen_vault_request_status", {"id": str(uuid4())})
    assert unknown.value.status_code == 404
    with pytest.raises(HTTPException) as invalid:
        tool(client, user, "lumen_vault_http_request", dict(scope="personal", entry_id=entry["id"], reason="Bad",
                                                           requests=[dict(method="GET", path="/{missing}")]))
    assert invalid.value.status_code == 422
    with pytest.raises(HTTPException) as no_login:
        tool(client, user, "lumen_vault_http_request", dict(scope="personal", entry_id=login_entry["id"], reason="No origin",
                                                           requests=[dict(method="GET", path="/")]))
    assert no_login.value.status_code == 400
    mcp = tool(client, user, "lumen_vault_mcp_propose", dict(entry_id=entry["id"], title="Lumen service", path="/mcp",
                                                             reason="Use service"))
    assert mcp["state"] == "pending" and mcp["action"]["kind"] == "mcp" and mcp["grant_expires"] is None
    assert approve(client, mcp["id"], token(peer.origin)).status_code == 422
    assert peer.requests == [] and SECRET not in stored(user)


def test_target_approval_capability_requires_full_browser_admin(monkeypatch):
    from test_vault_remote_unlock import mobile
    client, user, _, entry = setup(monkeypatch)
    row = token_request(client, user, entry)
    route = "/api/vault/assistant/requests/" + str(row["id"])
    assert client.get(route).json()["can_approve_target"] is False
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    assert client.get(route).json()["can_approve_target"] is True
    # A model tool never advertises elevation, even for an administrator's task.
    assert tool(client, user, "lumen_vault_request_status", {"id": row["id"]})["can_approve_target"] is False
    phone = mobile(user)
    assert phone.get(route).json()["can_approve_target"] is False
    other, _ = account()
    assert other.get(route).status_code == 404


def test_only_new_committed_intents_emit_notification(monkeypatch):
    import os
    import psycopg
    client, user, _, entry = setup(monkeypatch)
    arguments = dict(scope="personal", entry_id=entry["id"], method="GET", path="/status", reason="Read status")
    task = running(client, user)
    call = receipt(task, "lumen_vault_request", arguments)
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"], autocommit=True) as listener:
        listener.execute("LISTEN lumen_vault_use")
        tool(client, user, "lumen_vault_request", arguments, task, call)
        assert [n.payload for n in listener.notifies(timeout=0.5, stop_after=1)] == [str(call)]
        tool(client, user, "lumen_vault_request", arguments, task, call)
        assert list(listener.notifies(timeout=0.2)) == []
        with pytest.raises(HTTPException):
            tool(client, user, "lumen_vault_request", {**arguments, "path": "/../escape"})
        assert list(listener.notifies(timeout=0.2)) == []




def test_consent_stays_bound_to_the_proposing_task_run(peers, monkeypatch):
    """A rerun, a cancellation or a revoked device grant ends a pending consent before any
    network I/O, and a reply that arrives after the run lost its authority is never stored."""
    peer = peers()
    client, user, _, entry = setup(monkeypatch, peer.origin)
    device = client.post("/api/devices", json={"name": "Synthetic Vault desktop",
                                               "capabilities": ["tasks", "vault_sync"]}).json()
    arguments = dict(scope="personal", entry_id=entry["id"], method="POST", path="/api/items",
                     reason="Create one item", body={"name": "sample"})

    def propose(device_id=None):
        task = running(client, user, device=device_id)
        return task, tool(client, user, "lumen_vault_request", arguments, task)

    def change(sql, *values):
        with connection() as db:
            db.execute(sql, values)

    task, pending = propose()
    # Handed to another device: the request belongs to the run as it stood before.
    change("UPDATE tasks SET generation=generation+1 WHERE id=%s", task["id"])
    change("INSERT INTO handoffs(id,task_id,data_owner,generation,source,target,checkpoint,idempotency_key,request_hash) "
           "SELECT %s,id,data_owner,generation,'server','server','',%s,'synthetic' FROM tasks WHERE id=%s", uuid4(), str(uuid4()), task["id"])
    assert approve(client, pending["id"], token(peer.origin)).status_code == 409
    task, pending = propose()
    change("UPDATE tasks SET state='cancelled' WHERE id=%s", task["id"])
    assert approve(client, pending["id"], token(peer.origin)).status_code == 409
    task, pending = propose(device["id"])
    change("UPDATE devices SET capabilities=ARRAY['tasks'] WHERE id=%s", device["id"])
    refused = approve(client, pending["id"], token(peer.origin))
    assert refused.status_code == 409 and "Auftrag" in refused.json()["detail"]
    assert peer.requests == []

    # A finished run keeps the consent its user still has to give.
    change("UPDATE devices SET capabilities=ARRAY['tasks','vault_sync'] WHERE id=%s", device["id"])
    task, pending = propose(device["id"])
    change("UPDATE tasks SET state='completed' WHERE id=%s", task["id"])
    assert approve(client, pending["id"], token(peer.origin)).json()["state"] == "completed"
    assert len(peer.requests) == 1


def test_reply_after_the_run_lost_its_authority_is_not_stored(peers, monkeypatch):
    plain = peers(tls=False)
    client, user, _, entry = setup(monkeypatch, plain.origin, kind="login")
    task = running(client, user)

    def stop_while_sending(request):
        with connection() as db:
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
        return 200, [], {"saved": True}
    plain.handler = stop_while_sending
    proposal = tool(client, user, "lumen_vault_http_request",
                    dict(scope="personal", entry_id=entry["id"], reason="One write",
                         requests=[dict(method="POST", path="/write", body={})]), task)
    response = approve(client, proposal["id"], login(plain.origin, allow_plaintext=True))
    assert response.status_code == 200, response.text
    assert response.json() == {"state": "uncertain", "result": None}
    assert [r["path"] for r in plain.requests] == ["/write"]
    assert "saved" not in stored(user)


@pytest.mark.parametrize("name", ["lumen_vault_request", "lumen_vault_http_request"])
def test_a_consent_being_carried_out_goes_on_with_a_run_that_is_put_back_meanwhile(peers, monkeypatch, name):
    """The model provider takes no request while her yes is carried out: the run is queued anew (`taskexec_later::postpone`)
    and what the service answers is still hers."""
    http = name == "lumen_vault_http_request"
    peer = peers(tls=not http)
    client, user, _, entry = setup(monkeypatch, peer.origin, kind="login" if http else "token")
    task = running(client, user)

    def put_back(request):
        if len(peer.requests) == 1:
            with connection() as db:
                db.execute("UPDATE tasks SET state='queued',generation=generation+1,lease_until=NULL WHERE id=%s", (task["id"],))
        return 200, [], {"saved": True}
    peer.handler = put_back
    arguments = (dict(scope="personal", entry_id=entry["id"], reason="Zwei Schritte",
                      requests=[dict(method="POST", path="/one", body={}), dict(method="GET", path="/two")]) if http
                 else dict(scope="personal", entry_id=entry["id"], method="POST", path="/one", reason="Ein Schritt", body={}))
    proposal = tool(client, user, name, arguments, task)
    envelope = login(peer.origin, allow_plaintext=True) if http else token(peer.origin)
    response = approve(client, proposal["id"], envelope)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "completed", response.text
    assert [r["path"] for r in peer.requests] == (["/one", "/two"] if http else ["/one"])


@pytest.mark.parametrize("after", ["restart", "failed", "interrupted"])
def test_her_consent_goes_through_after_the_run_went_on_or_ended_badly(peers, monkeypatch, tmp_path, after):
    """A restart puts the run into its next generation; a limit, the provider or a restart ends it. Only her own stop
    or a handoff ends what it asked her."""
    peer = peers()
    client, user, _, entry = setup(monkeypatch, peer.origin)
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    task = running(client, user)
    pending = tool(client, user, "lumen_vault_request",
                   dict(scope="personal", entry_id=entry["id"], method="POST", path="/api/items", reason="Create one item",
                        body={"name": "sample"}), task)
    if after == "restart":
        keep(folder(tmp_path, user, task["id"]))
        started(task["id"])
        native_worker.recover_expired()
        with connection() as db:
            row = db.execute("SELECT state,generation FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert (row["state"], row["generation"]) == ("queued", 2), row
    else:
        with connection() as db:
            db.execute("UPDATE tasks SET state=%s,lease_until=NULL WHERE id=%s", (after, task["id"]))
    response = approve(client, pending["id"], token(peer.origin))
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "completed", response.text
    assert len(peer.requests) == 1


def test_plan_waits_run_only_as_confirmed(peers, monkeypatch):
    import time
    peer = peers(tls=False)
    client, user, _, entry = setup(monkeypatch, peer.origin, kind="login")
    steps = [dict(method="POST", path="/on", body={}), dict(method="GET", path="/state", delay_before_ms=1500)]
    proposal = tool(client, user, "lumen_vault_http_request",
                    dict(scope="personal", entry_id=entry["id"], requests=steps, reason="Switch, then read"))
    assert [s.get("delay_before_ms", 0) for s in proposal["action"]["requests"]] == [0, 1500]
    for refused in ({}, {"confirmed_delays": [0, 1000]}, {"confirmed_delays": [1500]}):
        response = approve(client, proposal["id"], {**login(peer.origin, allow_plaintext=True), **refused})
        assert response.status_code == 409, response.text
    assert peer.requests == []
    started = time.monotonic()
    response = approve(client, proposal["id"], {**login(peer.origin, allow_plaintext=True), "confirmed_delays": [0, 1500]})
    assert response.json()["state"] == "completed", response.text
    assert time.monotonic() - started >= 1.5
    assert [r["path"] for r in peer.requests] == ["/on", "/state"]
    for invalid in (10001, -1, 2.5, "100"):
        with pytest.raises(HTTPException) as refused:
            tool(client, user, "lumen_vault_http_request",
                 dict(scope="personal", entry_id=entry["id"], reason="Bad wait",
                      requests=[dict(method="GET", path="/", delay_before_ms=invalid)]))
        assert refused.value.status_code == 422
    with pytest.raises(HTTPException) as total:
        tool(client, user, "lumen_vault_http_request",
             dict(scope="personal", entry_id=entry["id"], reason="Too long",
                  requests=[dict(method="GET", path="/a", delay_before_ms=6000),
                            dict(method="GET", path="/b", delay_before_ms=6000)]))
    assert total.value.status_code == 422
