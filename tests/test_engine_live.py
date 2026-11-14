"""Opt-in real model/worker qualification; endpoint and public CA must be explicit."""

import json
import os
import shlex
import shutil
import subprocess
import socket
import sys
import ssl
import time
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone
import pytest
import httpx
from server import engine  # MANUAL
import native_worker as task_execution
from database import connection
from native_worker import routine_tick as tick
from test_auth import account

pytestmark = pytest.mark.skipif(
    not os.getenv("LUMEN_LIVE_MODEL_ORIGIN"), reason="Explicit isolated live-model fixture required"
)




@pytest.fixture
def live_engine(isolated_database, monkeypatch, tmp_path):
    owner, user = account()
    origin = os.environ["LUMEN_LIVE_MODEL_ORIGIN"]
    cfg = dict(
        provider="qualification",
        model="qualification/" + os.environ["LUMEN_LIVE_MODEL_ID"],
        base_url=origin + "/v1",
        api_key="",
    )
    root = tmp_path / "engines" / str(user["id"]) / "account"
    root.mkdir(parents=True)
    shutil.copy2(os.environ["LUMEN_LIVE_ENGINE_BIN"], root / "engine-real")
    shutil.copy2(os.environ["LUMEN_LIVE_MODEL_CA"], root / "ca.pem")
    wrapper = root / "engine"
    wrapper.write_text(
        "#!/bin/sh\nexport NODE_EXTRA_CA_CERTS="
        + shlex.quote(str(root / "ca.pem"))
        + "\nexec "
        + shlex.quote(str(root / "engine-real"))
        + ' "$@"\n'
    )
    wrapper.chmod(0o700)
    (root / "path").mkdir()
    monkeypatch.setenv("PATH", str(root / "path"))
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_PROVIDER_ORIGINS", origin)
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(wrapper))
    with connection() as db:
        db.execute(
            "INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)",
            (user["id"], engine.cipher().encrypt(json.dumps(cfg).encode()).decode()),
        )
    try:
        yield owner, user, cfg
    finally:
        for process, *_ in engine._processes.values():
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        engine._processes.clear()




def native_handoff(owner, identity, result, root, cfg):
    """Real TLS API and native Qt dialog, isolated HOME and real engine on both sides."""
    device = owner.post("/api/devices", json={"name": "Live native qualification"}).json()
    path = "/api/tasks/" + identity
    owner.post(
        path + "/handoff",
        json=dict(
            revision=result["revision"],
            target=device["id"],
            checkpoint=result["result"],
            idempotency_key=str(uuid4()),
        ),
    ).raise_for_status()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    def start_api():
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "server.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "error",
                "--ssl-certfile",
                os.environ["LUMEN_LIVE_MODEL_CA"],
                "--ssl-keyfile",
                os.environ["LUMEN_LIVE_TEST_TLS_KEY"],
            ],
            cwd=Path(__file__).resolve().parents[1],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        context = ssl.create_default_context(cafile=os.environ["LUMEN_LIVE_MODEL_CA"])
        for _ in range(100):
            try:
                if httpx.get(f"https://127.0.0.1:{port}/api/status", verify=context, timeout=1).is_success:
                    return process
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        process.terminate()
        process.wait(timeout=10)
        raise AssertionError("Isolated API did not start")

    server = start_api()
    home = root / "desktop-home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_STATE_HOME": str(home / "state"),
        "QT_QPA_PLATFORM": "offscreen",
        "PATH": "/usr/bin:/bin",
        "NODE_EXTRA_CA_CERTS": os.environ["LUMEN_LIVE_MODEL_CA"],
        "LUMEN_OPENCODE_BIN": os.environ["LUMEN_LIVE_ENGINE_BIN"],
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true",
        "LUMEN_LANGUAGE": "en",
    }
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(
        {
            "model": cfg["model"],
            "small_model": cfg["model"],
            "permission": {"*": "deny"},
            "provider": {
                cfg["provider"]: {
                    "npm": "@ai-sdk/openai-compatible",
                    "models": {"lumen-test": {"name": "lumen-test"}},
                    "options": {"baseURL": cfg["base_url"], "apiKey": ""},
                }
            },
        }
    )
    connector = home / "config" / "lumen-server" / "connection.json"
    connector.parent.mkdir(parents=True)
    connector.write_text(
        json.dumps(
            {
                "server": f"https://127.0.0.1:{port}",
                "token": device["token"],
                "ca_file": os.environ["LUMEN_LIVE_MODEL_CA"],
            }
        )
    )
    connector.chmod(0o600)
    try:
        native = subprocess.run(
            [
                os.environ["LUMEN_LIVE_DESKTOP_PYTHON"],
                str(Path(__file__).with_name("live_native_handoff.py")),
                os.environ["LUMEN_LIVE_DESKTOP_FILES"],
                str(Path(__file__).resolve().parents[1] / "desktop"),
                identity,
            ],
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            timeout=100,
        )
        assert native.returncode == 0, (native.stdout, native.stderr)
        finished = owner.get(path).json()
        assert finished["state"] == "completed", finished.get("error")
        assert "120" in finished["result"] and "R-42" in finished["result"]
        assert finished["artifact_id"] != result["artifact_id"]
        owner.post(
            path + "/handoff",
            json=dict(
                revision=finished["revision"],
                target="server",
                checkpoint=finished["result"],
                idempotency_key=str(uuid4()),
            ),
        ).raise_for_status()
        task_execution.execute(identity, generation=3)
        resumed = owner.get(path).json()
        assert resumed["state"] == "completed", resumed.get("error")
        assert "120" in resumed["result"] and "R-42" in resumed["result"]
        assert len(owner.get(path + "/handoffs").json()) == 2
        # Desktop is fully stopped while the server adds explicitly approved memory.
        proposed = owner.post(
            path + "/proposals",
            json={
                "title": "Offline test preference",
                "body": "Only synthetic offline memory.",
            },
        ).json()
        owner.post("/api/proposals/" + proposed["id"] + "/approve", json={}).raise_for_status()
        # Restart the API against the same durable database before reconnecting.
        server.terminate()
        server.wait(timeout=10)
        server = start_api()
        reconnected = subprocess.run(
            [
                os.environ["LUMEN_LIVE_DESKTOP_PYTHON"],
                str(Path(__file__).with_name("live_native_handoff.py")),
                os.environ["LUMEN_LIVE_DESKTOP_FILES"],
                str(Path(__file__).resolve().parents[1] / "desktop"),
                "--connection",
            ],
            cwd=home,
            env=env,
            capture_output=True,
            text=True,
            timeout=40,
        )
        assert reconnected.returncode == 0, (reconnected.stdout, reconnected.stderr)
        print(
            "PASS: real server -> native Qt consent -> desktop inference -> server inference and separate artifacts."
        )
        print("PASS: offline memory, API restart and native connection view after reconnect.")
    finally:
        server.terminate()
        server.wait(timeout=10)


def service_tool_loop(owner, user, root, monkeypatch):
    """Real TLS broker + real model, synthetic service on an explicitly chosen private interface."""
    import ipaddress
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    address = os.environ["LUMEN_LIVE_SERVICE_BIND"]
    ip = ipaddress.ip_address(address)
    assert ip.is_private and not ip.is_loopback and not ip.is_link_local
    secret = "synthetic-service-" + uuid4().hex
    observed = []
    item = {"title": "Before", "reference": "R-42", "amount": 120}

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self):
            if self.headers.get("Authorization") != "Bearer " + secret:
                self.send_error(401)
                return
            if self.path != "/api/item/1":
                self.send_error(404)
                return
            body = None
            if self.command == "PATCH":
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert body == {"title": "Reviewed"}, body
                item.update(body)
            observed.append((self.command, body))
            data = json.dumps({**item, "echo": secret}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PATCH = respond

    fixture = root / "service-fixture"
    fixture.mkdir()
    certificate, key = fixture / "cert.pem", fixture / "key.pem"
    subprocess.run(
        [
            "/usr/bin/openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
            "-subj",
            "/CN=Lumen synthetic service",
            "-addext",
            "subjectAltName=IP:" + address,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    key.chmod(0o600)
    service = ThreadingHTTPServer((address, 0), Service)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certificate, key)
    service.socket = tls.wrap_socket(service.socket, server_side=True)
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    try:
        with monkeypatch.context() as scoped:
            origin = f"https://{address}:{service.server_port}"
            scoped.setenv("SSL_CERT_FILE", str(certificate))
            scoped.setenv("LUMEN_SERVICE_KEY_FILE", str(fixture / "service-key"))
            scoped.setenv("LUMEN_SERVICE_ORIGINS", origin)
            actual_respond = task_execution.respond
            decisions = []

            def observed_respond(*args, **kwargs):
                value = actual_respond(*args, **kwargs)
                decisions.append(value)
                return value

            scoped.setattr(task_execution, "respond", observed_respond)
            identity = str(uuid4())
            saved = owner.post(
                "/api/services",
                json={
                    "id": identity,
                    "title": "Isolated invoice service",
                    "origin": origin,
                    "token_secret": secret,
                    "always_on": True,
                    "operations": [
                        {"id": "read", "title": "Read invoice item", "path": "/api/item/1"},
                        {
                            "id": "change",
                            "title": "Change invoice title",
                            "path": "/api/item/1",
                            "method": "PATCH",
                        },
                    ],
                },
            )
            saved.raise_for_status()
            read = owner.post(
                "/api/tasks",
                json={
                    "service_ids": [identity],
                    "prompt": "Read the selected invoice item and report its reference and amount.",
                    "idempotency_key": str(uuid4()),
                },
            )
            read.raise_for_status()
            task_execution.execute(read.json()["id"])
            read_result = owner.get("/api/tasks/" + read.json()["id"]).json()
            assert (
                read_result["state"] == "completed"
                and "R-42" in read_result["result"]
                and "120" in read_result["result"]
            ), (read_result, decisions)
            assert observed == [("GET", None)]
            task = owner.post(
                "/api/tasks",
                json={
                    "service_ids": [identity],
                    "prompt": "Change the invoice title to Reviewed using the change operation. Request the real change, not an explanation. After the change has been approved and completed, report the invoice reference and amount. Never repeat a completed operation.",
                    "idempotency_key": str(uuid4()),
                },
            )
            task.raise_for_status()
            task_id = task.json()["id"]
            task_execution.execute(task_id)
            result = owner.get("/api/tasks/" + task_id).json()
            assert result["state"] == "waiting_approval", (
                result.get("error"),
                result.get("result"),
                decisions,
            )
            assert observed == [("GET", None)] and item["title"] == "Before", observed
            calls = owner.get("/api/services/calls").json()
            pending = next(c for c in calls if c.get("task_id") == task_id and c["state"] == "pending")
            assert pending["body"] == {"title": "Reviewed"}
            assert secret not in json.dumps(calls)
            owner.post("/api/services/calls/" + pending["id"] + "/approve").raise_for_status()
            resumed = owner.get("/api/tasks/" + task_id).json()
            assert resumed["state"] == "queued"
            task_execution.execute(task_id, generation=resumed["generation"])
            result = owner.get("/api/tasks/" + task_id).json()
            assert result["state"] == "completed", (result.get("error"), result.get("result"))
            assert "120" in result["result"] and "R-42" in result["result"] and secret not in result["result"]
            assert observed == [("GET", None), ("PATCH", {"title": "Reviewed"})]
            assert item["title"] == "Reviewed"
            # Test secret must not enter any engine prompt, profile or persisted response.
            for path in (root / "engines").rglob("*"):
                if path.is_file() and path.stat().st_size < 16 * 1024 * 1024:
                    assert secret.encode() not in path.read_bytes(), path.name
            print(
                "PASS: real model -> TLS broker read -> exact human write approval -> real model resume; test secret redacted."
            )
    finally:
        service.shutdown()
        service.server_close()
        thread.join(timeout=5)
