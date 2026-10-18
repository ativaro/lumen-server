import base64
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from uuid import uuid4
from fastapi.testclient import TestClient
import pytest
from server import service_access as broker
from server.app import app
from server.db import connection
from test_auth import account

SECRET = "synthetic-service-secret-321"


@pytest.fixture(autouse=True)
def isolated_service_key(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "keys" / "key"))


def setup_service(monkeypatch, always=False):
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", "https://service.test")
    owner, user = account()
    config = {
        "id": str(uuid4()),
        "title": "Synthetic service",
        "origin": "https://service.test",
        "token_secret": SECRET,
        "always_on": always,
        "operations": [
            {"id": "status", "title": "Read status", "path": "/api/status"},
            {"id": "change", "title": "Change selected item", "path": "/api/item/1", "method": "PATCH"},
        ],
    }
    saved = owner.post("/api/services", json=config)
    assert saved.status_code == 200, saved.text
    assert SECRET not in saved.text
    return owner, user, config


def test_owner_revision_unlock_redaction_and_single_write(monkeypatch):
    owner, user, config = setup_service(monkeypatch)
    other, _ = account()
    assert other.get("/api/services").json() == []
    sent = []

    def send(cfg, op, body):
        sent.append((op, body))
        return 200, broker.redact(
            {"secret": SECRET, "escaped": base64.b64encode(SECRET.encode()).decode(), "ok": True}, cfg
        )

    monkeypatch.setattr(broker, "send", send)
    url = "/api/services/" + config["id"] + "/calls"
    read = {"id": str(uuid4()), "operation": "status"}
    result = owner.post(url, json=read)
    assert result.status_code == 200 and result.json()["state"] == "completed"
    assert SECRET not in result.text and result.json()["result"]["ok"] is True
    assert owner.post(url, json=read).json()["state"] == "completed" and len(sent) == 1
    write = {"id": str(uuid4()), "operation": "change", "body": {"title": "Approved"}}
    proposal = owner.post(url, json=write).json()
    assert proposal["state"] == "pending" and len(sent) == 1
    approval = "/api/services/calls/" + proposal["id"] + "/approve"
    assert other.post(approval).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: owner.post(approval).status_code, range(2)))
    assert sorted(responses) == [200, 409] and len(sent) == 2
    broker._unlocked.clear()
    assert owner.post(url, json={"id": str(uuid4()), "operation": "status"}).status_code == 423
    assert (
        owner.post("/api/services/" + config["id"] + "/unlock", json={"password": "wrong"}).status_code == 403
    )
    assert (
        owner.post(
            "/api/services/" + config["id"] + "/unlock", json={"password": "a sufficiently long test phrase"}
        ).status_code
        == 200
    )
    pending = owner.post(url, json={**write, "id": str(uuid4())}).json()
    changed = owner.post("/api/services", json={**config, "revision": 1, "token_secret": ""})
    assert changed.status_code == 200
    assert owner.post("/api/services/calls/" + pending["id"] + "/approve").status_code == 409
    owner.delete("/api/services/" + config["id"])
    assert owner.post(url, json={"id": str(uuid4()), "operation": "status"}).status_code == 404
    with connection() as db:
        row = db.execute("SELECT config_cipher FROM service_access WHERE id=%s", (config["id"],)).fetchone()
        assert SECRET not in row["config_cipher"]


def test_restart_opt_in_device_scope_and_uncertain_write(monkeypatch):
    owner, user, config = setup_service(monkeypatch, always=True)
    broker._unlocked.clear()
    assert owner.get("/api/services").json()[0]["unlocked"]
    device = owner.post("/api/devices", json={"name": "Services disabled", "capabilities": []}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    assert "services" not in native.get("/bridge/me").json()["capabilities"]
    calls = []

    def failed(*args):
        calls.append(args)
        raise OSError("synthetic transport lost")

    monkeypatch.setattr(broker, "send", failed)
    payload = {"id": str(uuid4()), "operation": "change", "body": {"title": "Once"}}
    url = "/api/services/" + config["id"] + "/calls"
    item = owner.post(url, json=payload).json()
    approved = owner.post("/api/services/calls/" + item["id"] + "/approve")
    assert approved.json()["state"] == "uncertain"
    assert owner.post(url, json=payload).json()["state"] == "uncertain" and len(calls) == 1
    assert owner.post("/api/services/calls/" + item["id"] + "/approve").status_code == 409


def test_target_boundary_and_redaction_do_not_corrupt_json(monkeypatch):
    for ip in ("127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "224.0.0.1", "::ffff:127.0.0.1"):
        monkeypatch.setattr(broker.socket, "getaddrinfo", lambda *a, ip=ip, **k: [(2, 1, 6, "", (ip, 443))])
        with pytest.raises(ValueError):
            broker.resolve(urlsplit("https://service.test"))
    cfg = {"token_secret": SECRET, "token_id": "r"}
    assert broker.redact({"ok": True, "number": 10, "str": "r " + SECRET}, cfg) == {
        "ok": True,
        "numbe[redacted]": 10,
        "st[redacted]": "[redacted] [redacted]",
    }
    for path in ("//other.test/api", "/api/../admin", "/api/%2e%2e/admin", "/api/\r\nX: injected"):
        with pytest.raises(ValueError):
            broker.Operation(id="x", title="x", path=path)


@pytest.mark.parametrize("control", [chr(value) for value in (*range(32), 127)],
                         ids=[f"U+{value:04X}" for value in (*range(32), 127)])
@pytest.mark.parametrize("position", ["prefix", "hostname", "suffix"])
def test_origin_rejects_ascii_controls_before_allowlist_or_dns(monkeypatch, control, position):
    from fastapi import HTTPException

    def forbidden(*args, **kwargs):
        pytest.fail("Malformed origin reached the allowlist/database or DNS")

    monkeypatch.setattr(broker, "allowed_origins", forbidden)
    monkeypatch.setattr(broker.socket, "getaddrinfo", forbidden)
    target = {"prefix": control + "https://service.test",
              "hostname": "https://service" + control + ".test",
              "suffix": "https://service.test" + control}[position]
    for check in (False, True):
        with pytest.raises(HTTPException) as denied:
            broker.origin(target, check=check)
        assert denied.value.status_code == 400


@pytest.mark.parametrize("target,hostname,port", [
    ("https://service.test", "service.test", None),
    ("https://host.lan", "host.lan", None),
    ("https://machine-name.local:8443", "machine-name.local", 8443),
    ("https://192.168.1.2", "192.168.1.2", None),
    ("https://192.168.1.2:8443", "192.168.1.2", 8443),
    ("https://[fd00::1234]", "fd00::1234", None),
    ("https://[fd00::1234]:8443", "fd00::1234", 8443),
    ("https://xn--bcher-kva.example:443", "xn--bcher-kva.example", 443),
])
def test_origin_preserves_ascii_dns_lan_and_ip_targets(monkeypatch, target, hostname, port):
    monkeypatch.setattr(broker, "allowed_origins", lambda: [target])

    def forbidden(*args, **kwargs):
        pytest.fail("Origin validation must not resolve DNS")

    monkeypatch.setattr(broker.socket, "getaddrinfo", forbidden)
    for check in (False, True):
        parsed = broker.origin(target, check=check)
        assert parsed.scheme == "https" and parsed.netloc == target[len("https://"):]
        assert parsed.hostname == hostname and parsed.port == port


@pytest.mark.parametrize("uppercase", [False, True], ids=["lowercase", "uppercase"])
def test_redacts_finite_hex_forms_without_corrupting_json(uppercase):
    cfg = {"token_secret": SECRET, "token_id": "synthetic-service-id", "prefix": "Token"}
    combined = cfg["token_id"] + ":" + SECRET
    for secret in (SECRET, cfg["token_id"], combined, "Bearer " + SECRET, "Token " + combined):
        encoded = secret.encode().hex()
        if uppercase:
            encoded = encoded.upper()
        value = {encoded: ["before " + encoded + " after", 17, True, None],
                 "public": "public control".encode().hex()}
        assert broker.redact(value, cfg) == {
            "[redacted]": ["before [redacted] after", 17, True, None],
            "public": "public control".encode().hex(),
        }


def test_hex_service_reply_is_redacted_before_task_history(monkeypatch, caplog):
    import json
    from server import worker

    owner, user, service = setup_service(monkeypatch, always=True)
    lower, upper = SECRET.encode().hex(), SECRET.encode().hex().upper()
    reply = {"raw": SECRET, "lower": lower, "upper": upper,
             "nested": {lower: [upper]}, "public": {"count": 3, "enabled": True}}
    requests = []

    def transport(parsed, method, path, body, headers):
        requests.append((method, path))
        assert headers["Authorization"] == "Bearer " + SECRET
        return 200, {"content-type": "application/json"}, json.dumps(reply).encode()

    # Preserve real send()/JSON parsing/redaction; isolate only the wire transport.
    monkeypatch.setattr(broker, "https_request", transport)
    prompts = []

    def respond(task, context, *args):
        prompts.append(task["_service_protocol"] + context)
        if len(prompts) == 1:
            return json.dumps({"action": "call", "service_id": service["id"], "operation": "status"})
        return json.dumps({"action": "answer", "text": "Synthetic service completed."})

    monkeypatch.setattr(worker, "respond", respond)
    task = owner.post("/api/tasks", json={"prompt": "Read the synthetic status",
                      "service_ids": [service["id"]], "idempotency_key": str(uuid4())}).json()
    worker.execute(task["id"])
    response = owner.get("/api/tasks/" + task["id"])
    assert response.json()["state"] == "completed"
    assert requests == [("GET", "/api/status")] and len(prompts) == 2
    expected = {"raw": "[redacted]", "lower": "[redacted]", "upper": "[redacted]",
                "nested": {"[redacted]": ["[redacted]"]}, "public": {"count": 3, "enabled": True}}
    with connection() as db:
        calls = db.execute("SELECT result FROM service_calls WHERE task_id=%s", (task["id"],)).fetchall()
    assert [call["result"] for call in calls] == [expected]
    for value in (SECRET, lower, upper):
        assert all(value not in prompt for prompt in prompts)
        assert value not in response.text and value not in caplog.text
    assert "[redacted]" in prompts[1]


def test_admin_origin_validation_secret_errors_and_device_revocation(monkeypatch):
    owner, user, config = setup_service(monkeypatch)
    assert owner.post("/api/services/origins", json={"origin": "https://new.test"}).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    monkeypatch.setattr(broker, "resolve", lambda parsed: "192.168.1.10")
    target = "https://" + uuid4().hex + ".test"
    assert owner.post("/api/services/origins", json={"origin": target}).status_code == 200
    assert target in broker.allowed_origins()
    assert owner.request("DELETE", "/api/services/origins", json={"origin": target}).status_code == 200
    assert target not in broker.allowed_origins()
    for value in (
        "http://new.test",
        "https://u:p@new.test",
        "https://new.test/path",
        "https://new.test:999999",
    ):
        assert owner.post("/api/services/origins", json={"origin": value}).status_code == 400
    bad = owner.post("/api/services", json={**config, "token_secret": SECRET * 1000})
    assert bad.status_code == 422 and SECRET not in bad.text
    from server import mcp

    device = owner.post("/api/devices", json={"name": "Service device", "capabilities": ["services"]}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    identity = native.get("/bridge/me").json()
    # Match the authenticated device identity used by the MCP transport.
    from server.devices import token_user

    identity = token_user(device["token"])
    token = mcp.caller.set(identity)
    try:
        assert len(mcp.lumen_service_catalogue()) == 1
        owner.delete("/api/devices/" + device["id"])
        with pytest.raises(Exception) as denied:
            mcp.lumen_service_catalogue()
        assert denied.value.status_code in (401, 403)
    finally:
        mcp.caller.reset(token)


def test_real_tls_no_redirect_bounded_response_and_hostname_verification(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import ssl
    import threading
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "service.test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("service.test")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    certfile = tmp_path / "cert.pem"
    keyfile = tmp_path / "key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            received.append((self.path, self.headers.get("Authorization")))
            self.send_response(302 if self.path == "/redirect" else 200)
            self.send_header("Content-Type", "application/json")
            if self.path == "/redirect":
                self.send_header("Location", "https://elsewhere.test/token")
            self.end_headers()
            if self.path == "/slow":
                import time

                time.sleep(0.4)
            try:
                self.wfile.write(
                    b"x" * (1024 * 1024 + 1)
                    if self.path == "/big"
                    else ('{"value":"' + SECRET + '","hex_lower":"' + SECRET.encode().hex()
                          + '","hex_upper":"' + SECRET.encode().hex().upper() + '","ok":true}').encode()
                )
            except (BrokenPipeError, ConnectionResetError):
                pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile, keyfile)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    target = "https://service.test:" + str(httpd.server_port)
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", target + ",https://wrong.test:" + str(httpd.server_port))
    # Only this controlled test maps a validated hostname to loopback.
    monkeypatch.setattr(broker, "resolve", lambda parsed: "127.0.0.1")
    verified = ssl.create_default_context(cafile=str(certfile))
    monkeypatch.setattr(broker.ssl, "create_default_context", lambda: verified)
    cfg = {
        "origin": target,
        "token_secret": SECRET,
        "token_id": "",
        "auth": "bearer",
        "header": "Authorization",
    }
    try:
        status, value = broker.send(cfg, {"method": "GET", "path": "/status"}, {})
        assert status == 200 and value == {"value": "[redacted]", "hex_lower": "[redacted]",
                                           "hex_upper": "[redacted]", "ok": True}
        assert received == [("/status", "Bearer " + SECRET)]
        for path in ("/redirect", "/big"):
            with pytest.raises(ValueError):
                broker.send(cfg, {"method": "GET", "path": path}, {})
        with pytest.raises(ssl.SSLCertVerificationError):
            broker.send(
                {**cfg, "origin": "https://wrong.test:" + str(httpd.server_port)},
                {"method": "GET", "path": "/status"},
                {},
            )
        assert len(received) == 3
        timer = threading.Timer
        monkeypatch.setattr(broker.threading, "Timer", lambda seconds, callback: timer(0.1, callback))
        with pytest.raises(TimeoutError):
            broker.send(cfg, {"method": "GET", "path": "/slow"}, {})
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_separate_key_restore_and_encrypted_owner_binding(monkeypatch):
    import os
    from pathlib import Path

    owner, user, service = setup_service(monkeypatch)
    path = Path(os.environ["LUMEN_SERVICE_KEY_FILE"])
    key = path.read_bytes()
    assert path.stat().st_mode & 0o777 == 0o600
    path.unlink()
    assert owner.get("/api/services").status_code == 423
    path.write_bytes(key)
    assert owner.get("/api/services").status_code == 200
    with connection() as db:
        db.execute("UPDATE service_access SET origin='https://other.test' WHERE id=%s", (service["id"],))
    assert owner.get("/api/services").status_code == 409
