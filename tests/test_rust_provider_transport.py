"""Local TLS provider: real certificates, redirects, response bounds and withdrawal."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
import pytest

from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_provider import allow


@pytest.fixture
def peer(request, monkeypatch, tmp_path):
    scheme = getattr(request, "param", "https")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic provider")])
    now = datetime.now(timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
            .not_valid_after(now+timedelta(days=1)).add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True)
            .sign(key, hashes.SHA256()))
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(leaf_key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1))
            .not_valid_after(now+timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .sign(key, hashes.SHA256()))
    ca_file, cert_file, key_file = tmp_path / "ca.pem", tmp_path / "provider.pem", tmp_path / "provider.key"
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    key_file.chmod(0o600)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_file, key_file)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca_file))
    state = {"mode": "normal", "requests": [], "entered": threading.Event(), "release": threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            state["requests"].append(self.path)
            assert self.headers.get("Authorization") == "Bearer synthetic-provider-key"
            state["entered"].set()
            if state["mode"] == "blocked":
                assert state["release"].wait(5)
            if state["mode"] == "redirect":
                self.send_response(302)
                self.send_header("Location", state["origin"] + "/credential-leak")
                self.end_headers()
                return
            data = {"data": [{"id": "custom-one"}, {"id": "another-model"}, {"id": ""}, {"id": 123}]}
            if state["mode"] == "malformed":
                data = {"private-detail": "do-not-return"}
            payload = json.dumps(data).encode() if state["mode"] != "oversized" else b" " * (2 * 1024 * 1024 + 1)
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    if scheme == "https":
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    state["origin"] = f"{scheme}://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        state["release"].set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def body(peer):
    return {"provider": "private-models", "base_url": peer["origin"] + "/v1", "api_key": "synthetic-provider-key"}


@pytest.mark.parametrize("peer", ["http"], indirect=True)
def test_native_custom_catalogue_over_an_approved_http_address(peer, rust_server):
    owner, user = account()
    assert peer["origin"].startswith("http://")
    # The scheme belongs to the grant: the same host and port approved as https is no approval of http.
    allow(user, peer["origin"].replace("http://", "https://"))
    assert rust_server.post("/api/provider/models", headers=auth(owner), json=body(peer)).status_code == 400
    assert peer["requests"] == []
    allow(user, peer["origin"])
    result = rust_server.post("/api/provider/models", headers=auth(owner), json=body(peer))
    assert result.status_code == 200, result.text
    assert {m["id"] for m in result.json()} == {"private-models/custom-one", "private-models/another-model"}
    assert peer["requests"] == ["/v1/models"]
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE origin=%s AND purpose='provider'", (peer["origin"],))
    assert rust_server.post("/api/provider/models", headers=auth(owner), json=body(peer)).status_code == 400
    assert peer["requests"] == ["/v1/models"]


def test_native_custom_catalogue_uses_tls_and_current_grant(peer, rust_server):
    owner, user = account()
    allow(user, peer["origin"])
    result = rust_server.post("/api/provider/models", headers=auth(owner), json=body(peer))
    assert result.status_code == 200, result.text
    assert {m["id"] for m in result.json()} == {"private-models/custom-one", "private-models/another-model"}
    assert peer["requests"] == ["/v1/models"]
    assert "synthetic-provider-key" not in result.text
    with connection() as db:
        db.execute("DELETE FROM service_origins WHERE origin=%s AND purpose='provider'", (peer["origin"],))
    assert rust_server.post("/api/provider/models", headers=auth(owner), json=body(peer)).status_code == 400
    assert peer["requests"] == ["/v1/models"]


@pytest.mark.parametrize("mode", ["redirect", "malformed", "oversized"])
def test_native_custom_provider_rejects_redirect_and_invalid_body(peer, rust_server, mode):
    owner, user = account()
    allow(user, peer["origin"])
    peer["mode"] = mode
    result = rust_server.post("/api/provider/models", headers=auth(owner), json=body(peer))
    assert result.status_code == 502, result.text
    assert "synthetic-provider-key" not in result.text and "do-not-return" not in result.text
    assert peer["requests"] == ["/v1/models"]


def test_native_custom_provider_withdrawal_stops_inflight_response(peer, rust_server):
    owner, user = account()
    allow(user, peer["origin"])
    peer["mode"] = "blocked"
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(rust_server.post, "/api/provider/models", headers=auth(owner), json=body(peer))
        assert peer["entered"].wait(3)
        with connection() as db:
            db.execute("DELETE FROM service_origins WHERE origin=%s AND purpose='provider'", (peer["origin"],))
        result = pending.result(timeout=3)
        assert result.status_code == 403, result.text
        peer["release"].set()


def test_native_custom_provider_verifies_certificate_hostname(peer, rust_server):
    owner, user = account()
    incorrect = peer["origin"].replace("127.0.0.1", "localhost")
    allow(user, incorrect)
    request = {**body(peer), "base_url": incorrect + "/v1"}
    result = rust_server.post("/api/provider/models", headers=auth(owner), json=request)
    assert result.status_code == 502, result.text
    assert peer["requests"] == []
