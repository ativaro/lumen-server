import json
from urllib.parse import urlsplit
from uuid import uuid4
import pytest
from server import service_access as broker
from server.db import connection
from test_auth import account

SECRET = "synthetic-service-secret-321"
pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture(autouse=True)
def isolated_service_key(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "keys" / "key"))


def setup_service(monkeypatch, always=False):
    owner, user = account()
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by) VALUES(%s,%s) ON CONFLICT DO NOTHING", ("https://service.test", user["id"]))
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
                    else ('{"value":"' + SECRET + '","ok":true}').encode()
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
    cfg = {"token_secret": SECRET, "token_id": ""}
    headers = {"Authorization": "Bearer " + SECRET, "Accept": "application/json"}
    try:
        status, _, payload = broker.https_request(urlsplit(target), "GET", "/status", None, headers)
        value = broker.redact(json.loads(payload), cfg)
        assert status == 200 and value == {"value": "[redacted]", "ok": True}
        assert received == [("/status", "Bearer " + SECRET)]
        for path in ("/redirect", "/big"):
            with pytest.raises(ValueError):
                broker.https_request(urlsplit(target), "GET", path, None, headers)
        with pytest.raises(ssl.SSLCertVerificationError):
            broker.https_request(urlsplit("https://wrong.test:" + str(httpd.server_port)), "GET", "/status", None, headers)
        assert len(received) == 3
        timer = threading.Timer
        monkeypatch.setattr(broker.threading, "Timer", lambda seconds, callback: timer(0.1, callback))
        with pytest.raises(TimeoutError):
            broker.https_request(urlsplit(target), "GET", "/slow", None, headers)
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
    path.chmod(0o644)
    assert owner.get("/api/services").status_code == 423
    path.chmod(0o600)
    assert owner.get("/api/services").status_code == 200
    with connection() as db:
        db.execute("UPDATE service_access SET origin='https://other.test' WHERE id=%s", (service["id"],))
    assert owner.get("/api/services").status_code == 409
