"""Real TLS + SDK + native relay + API middleware, using disposable credentials only."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import threading
import time
from uuid import UUID, uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import httpx
import httpx2
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel.server import Server
import pytest
from starlette.responses import Response
import uvicorn

from server import engine, native_tools, remote_mcp, service_access, vault_mcp
from server.app import app
from server.db import connection
from test_native_tools import running
import test_vault_catalogue as vault_fixture

pytestmark = pytest.mark.usefixtures("vault_storage")
HOST = "vault-runtime.test"
PRIVATE_PATH = "/private-runtime-capability"


@pytest.fixture(autouse=True)
def isolated_runtime(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "service-key"))


def certificates(tmp_path):
    """A private test CA, not an unverified server certificate or global trust edit."""
    now = datetime.now(timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Lumen disposable runtime CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                      crl_sign=True, encipher_only=None, decipher_only=None), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=True,
                                        data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                        crl_sign=False, encipher_only=None, decipher_only=None), critical=True)
            .sign(ca_key, hashes.SHA256()))
    ca_path, cert_path, key_path = (tmp_path / name for name in ("ca.pem", "server.pem", "server.key"))
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    key_path.chmod(0o600)
    return ca_path, cert_path, key_path


@contextmanager
def listening(application, *, cert=None, key=None, sni=None):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(application, log_level="critical", access_log=False,
                                lifespan="on" if cert else "off", timeout_graceful_shutdown=2,
                                ssl_certfile=str(cert) if cert else None,
                                ssl_keyfile=str(key) if key else None)
        config.load()
        if sni is not None:
            config.ssl.set_servername_callback(lambda _, name, __: sni.append(name))
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline, "Disposable server failed to start"
                time.sleep(0.01)
            yield port
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive(), "Disposable server did not stop"


@pytest.mark.parametrize('ending', ['revoke', 'logout', 'expiry'])
def test_real_sdk_to_tls_service_across_mobile_followups_then_end_grant(monkeypatch, tmp_path, ending):
    from test_vault_remote_unlock import mobile
    ca, cert, key = certificates(tmp_path)
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    token = "synthetic-bearer-" + uuid4().hex
    calls, headers, sni = [], [], []
    counter = 0

    async def list_tools(context, params):
        return types.ListToolsResult(tools=[types.Tool(name="increment", description="Increment a disposable counter",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False})])

    async def call_tool(context, params):
        nonlocal counter
        assert params.name == "increment" and params.arguments == {}
        counter += 1
        calls.append(params.name)
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps({"value": counter}))])

    server = Server("Lumen disposable TLS fixture", on_list_tools=list_tools, on_call_tool=call_tool)
    transport = server.streamable_http_app(streamable_http_path=PRIVATE_PATH, stateless_http=False,
                                            json_response=True, host=HOST)

    async def upstream(scope, receive, send):
        if scope["type"] == "http":
            incoming = dict(scope["headers"])
            headers.append(incoming)
            if incoming.get(b"authorization") != ("Bearer " + token).encode():
                await Response(status_code=401)(scope, receive, send)
                return
        await transport(scope, receive, send)

    with listening(upstream, cert=cert, key=key, sni=sni) as upstream_port, listening(app) as api_port:
        origin = f"https://{HOST}:{upstream_port}"
        monkeypatch.setattr(vault_fixture, "ORIGIN", origin)
        real_resolve = service_access.resolve

        def resolve(parsed):
            if parsed.scheme == "https" and parsed.hostname == HOST and parsed.port == upstream_port:
                return "127.0.0.1"
            return real_resolve(parsed)

        monkeypatch.setattr(service_access, "resolve", resolve)
        monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", f"http://127.0.0.1:{api_port}")
        client, user, _, entry = vault_fixture.setup(monkeypatch)
        proposal = vault_mcp.propose(user, uuid4(), entry["id"], "Lumen runtime MCP", "", "Use saved fixture")
        approved = client.post(f"/api/vault/assistant/requests/{proposal['id']}/approve",
            json={"origin": origin, "url": origin + PRIVATE_PATH, "token_secret": token})
        assert approved.status_code == 200, approved.text
        task = running(client, user)
        with connection(user["id"]) as db:
            task = db.execute("UPDATE tasks SET lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
                              (task["id"],)).fetchone()
        identity = str(proposal["action"]["connection_id"])
        grant = vault_mcp._grants[identity]
        lease = (grant['nonce'], grant['deadline'], grant['expires'])

        with native_tools.binding(task, lambda: None) as native:
            assert native["remote_ports"] == []
            assert native["port"] != api_port and native["port"] != upstream_port
            descriptor = {k: v for k, v in native.items() if k != "check"}
            serialized = json.dumps(descriptor, default=str)
            assert token not in serialized and origin not in serialized and PRIVATE_PATH not in serialized
            assert "vault-mcp:" not in serialized
            remote = native["remote_mcp"][remote_mcp.alias(UUID(identity))]
            assert remote["url"] == f"http://127.0.0.1:{native['port']}/remote/{identity}"
            assert remote["headers"] == {"Authorization": "Bearer " + native["token"]}
            wire = []

            async def received(response):
                wire.append((response.status_code, response.headers.get("content-type", "").split(";", 1)[0]))

            async def exercise(expected=1):
                async with httpx2.AsyncClient(headers=remote["headers"], trust_env=False, timeout=20,
                                             event_hooks={"response": [received]}) as http:
                    async with streamable_http_client(remote["url"], http_client=http, terminate_on_close=False) as streams:
                        async with ClientSession(streams[0], streams[1], read_timeout_seconds=20) as session:
                            assert (await session.initialize()).server_info.name == "Lumen disposable TLS fixture"
                            listed = await session.list_tools()
                            assert [item.name for item in listed.tools] == ["increment"]
                            result = await session.call_tool("increment", {})
                            assert not result.is_error and json.loads(result.content[0].text) == {"value": expected}

            try:
                asyncio.run(exercise())
            except Exception as error:
                raise AssertionError(f"SDK path failed: statuses={wire}; reached_upstream={len(headers)}; TLS_SNI_seen={bool(sni)}") from error
            assert counter == 1 and calls == ["increment"]
            assert sni and set(sni) == {HOST}
            assert headers and all(h[b"host"] == f"{HOST}:{upstream_port}".encode() for h in headers)
            assert all(h[b"authorization"] == ("Bearer " + token).encode() for h in headers)
            assert all(b"cookie" not in h and b"x-lumen-csrf" not in h for h in headers)
            # Release acceptance opts in to the qualified stock binary; no provider or inference is needed.
            binary = os.environ.get("LUMEN_TEST_OPENCODE_BIN")
            if binary:
                assert Path(binary).is_file()
                with Path(binary).open("rb") as executable:
                    digest = hashlib.file_digest(executable, "sha256").hexdigest()
                # Qualified permission build: release/engine-permissions/engine-output/receipt.json.
                assert digest == (
                    "f623adf34f0d6f3d288ca279e6d9ad5a8366e9a1008ef2a1661a940a25ece20d")
                monkeypatch.setenv("LUMEN_OPENCODE_BIN", binary)
                monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "engine-data"))
                try:
                    engine_url, password = engine.engine(user["id"], native=native)
                    discovered = httpx.get(engine_url + "/mcp", auth=("opencode", password),
                                           trust_env=False, timeout=30)
                    discovered.raise_for_status()
                    assert discovered.json()["lumen"]["status"] == "connected"
                    assert discovered.json()[remote_mcp.alias(UUID(identity))]["status"] == "connected"
                    child = next(proc for cache_key, (proc, _, _, _) in engine._processes.items()
                                 if cache_key[2].startswith("native:" + native["id"] + ":"))
                    environment = Path(f"/proc/{child.pid}/environ").read_bytes()
                    assert token.encode() not in environment and PRIVATE_PATH.encode() not in environment
                    assert origin.encode() not in environment
                    assert counter == 1
                finally:
                    engine.finish_native(task, native["id"])
        phone = mobile(user)
        for index, requester in enumerate((phone, client), start=2):
            with connection() as db:
                db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task['id'],))
            response = requester.post('/api/tasks', json=dict(prompt='Again', parent_id=str(task['id']),
                                                              idempotency_key=str(uuid4())))
            response.raise_for_status()
            with connection() as db:
                task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '5 minutes' WHERE id=%s RETURNING *",
                                  (response.json()['id'],)).fetchone()
            with native_tools.binding(task, lambda: None) as native:
                remote = native['remote_mcp'][remote_mcp.alias(UUID(identity))]
                asyncio.run(exercise(index))
                assert (grant['nonce'], grant['deadline'], grant['expires']) == lease
                assert len(client.get('/api/services/mcp').json()) == 1
                if index == 3:
                    if ending == 'revoke':
                        client.delete(f'/api/services/mcp/{identity}/grant').raise_for_status()
                    elif ending == 'logout':
                        client.post('/api/auth/logout', json={}).raise_for_status()
                    else:
                        grant['deadline'] = 0
                    blocked = httpx.post(remote['url'], headers={**remote['headers'], 'Accept': 'application/json, text/event-stream'},
                        json={'jsonrpc': '2.0', 'id': 99, 'method': 'tools/call', 'params': {'name': 'increment', 'arguments': {}}},
                        trust_env=False, timeout=10)
                    assert blocked.status_code in (403, 409)
                    assert counter == 3 and calls == ['increment'] * 3
