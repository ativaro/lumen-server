from uuid import uuid4
import base64
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import pytest
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def rest(monkeypatch):
    """A disposable stand-in for the internal rest-server, reached through LUMEN_REST_URL."""
    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            self.server.calls.append((self.command, self.path, body))
            status, headers, content = self.server.answer(self.command, self.path, body)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("content-length", str(len(content)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

        do_GET = do_HEAD = do_POST = do_DELETE = respond

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.calls = []
    server.answer = lambda method, path, body: (404, {}, b"")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LUMEN_REST_URL", f"http://127.0.0.1:{server.server_port}")
    yield server
    server.shutdown()
    server.server_close()


def paired(client, name):
    data = client.post("/api/devices", json={"name": name}).json()
    return data, TestClient(app, headers={"Authorization": "Bearer " + data["token"]})


def test_recovery_is_owner_scoped_read_only_expiring_and_revocable(rest):
    a, user = account()
    b, _ = account()
    old, _ = paired(a, "Lost desktop")
    new, bridge = paired(a, "New desktop")
    outsider, _ = paired(b, "Other user")
    a.delete("/api/devices/" + old["id"] + "?remove=true")
    assert (
        b.post("/api/backups/" + old["id"] + "/recovery", json={"target_device": outsider["id"]}).status_code
        == 404
    )
    grant = a.post("/api/backups/" + old["id"] + "/recovery", json={"target_device": new["id"]})
    assert grant.status_code == 200
    assert "token" not in grant.text and "cipher" not in a.get("/api/backups/recovery").text
    target = bridge.get("/bridge/backup-targets").json()[0]
    rest.answer = lambda method, path, body: (200, {}, b"synthetic encrypted content")
    auth = "Basic " + base64.b64encode((old["id"] + ":" + target["backup_token"]).encode()).decode()
    url = "/backup/" + old["id"] + "/"
    client = TestClient(app, headers={"Authorization": auth})
    assert client.get(url + "config").content == b"synthetic encrypted content"
    assert all(path.startswith(f"/{user['id']}/{old['id']}/") for _, path, _ in rest.calls)
    assert client.get("/bridge/me").status_code == 401
    assert client.post(url + "data/" + "a" * 64, content=b"bad").status_code == 403
    assert client.post(url + "locks/" + "a" * 64, content=b"lock").status_code == 200
    assert client.delete(url + "snapshots/" + "a" * 64).status_code == 403
    assert client.get("/backup/" + new["id"] + "/config").status_code == 401
    with connection() as db:
        db.execute(
            "UPDATE backup_recovery SET expires=now()-interval '1 second' WHERE id=%s", (target["id"],)
        )
    assert client.get(url + "config").status_code == 401
    grant = a.post("/api/backups/" + old["id"] + "/recovery", json={"target_device": new["id"]}).json()
    assert len(bridge.get("/bridge/backup-targets").json()) == 1
    a.delete("/api/backups/recovery/" + grant["id"])
    assert bridge.get("/bridge/backup-targets").json() == []
    a.post("/api/backups/" + old["id"] + "/recovery", json={"target_device": new["id"]})
    a.delete("/api/devices/" + new["id"])
    assert bridge.get("/bridge/backup-targets").status_code == 401


def test_backup_status_tracks_checks_and_rejects_stale_reports():
    a, _ = account()
    device, bridge = paired(a, "Status")
    run = dict(run=str(uuid4()), operation="backup", state="running")
    assert bridge.post("/bridge/backup-status", json=run).status_code == 200
    assert bridge.post("/bridge/backup-status", json=dict(run, run=str(uuid4()))).status_code == 409
    assert bridge.post("/bridge/backup-status", json=dict(run, state="completed")).status_code == 200
    row = a.get("/api/devices").json()[0]
    assert row["last_backup"] and not row["last_check"]
    check = dict(run=str(uuid4()), operation="check", state="running")
    assert bridge.post("/bridge/backup-status", json=check).status_code == 200
    assert bridge.post("/bridge/backup-status", json=dict(run, state="failed")).status_code == 409
    assert (
        bridge.post("/bridge/backup-status", json=dict(check, state="completed", full_check=True)).status_code
        == 200
    )
    assert a.get("/api/devices").json()[0]["last_check"]
    interrupted = dict(run=str(uuid4()), operation="restore", state="running")
    bridge.post("/bridge/backup-status", json=interrupted)
    with connection() as db:
        db.execute("UPDATE devices SET backup_seen=now()-interval '16 minutes' WHERE id=%s", (device["id"],))
    assert a.get("/api/devices").json()[0]["backup_state"] == "interrupted"


def test_transport_quota_and_outage_are_visible_without_raw_errors(rest):
    a, _ = account()
    device, bridge = paired(a, "Errors")
    run = dict(run=str(uuid4()), operation="backup", state="running")
    bridge.post("/bridge/backup-status", json=run)
    auth = "Basic " + base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    repository = TestClient(app, headers={"Authorization": auth})
    rest.answer = lambda method, path, body: (507, {}, b"internal secret never displayed")
    assert repository.post("/backup/" + device["id"] + "/locks/" + "a" * 64, content=b"lock").status_code == 507
    bridge.post("/bridge/backup-status", json=dict(run, state="failed", error="client"))
    assert a.get("/api/devices").json()[0]["backup_error"] == "quota"
    assert bridge.post("/bridge/backup-status", json=dict(run, state="completed")).status_code == 409
    assert bridge.post("/bridge/backup-status", json=run).status_code == 409
    new = dict(run, run=str(uuid4()))
    bridge.post("/bridge/backup-status", json=new)
    rest.shutdown()
    rest.server_close()
    response = repository.get("/backup/" + device["id"] + "/config")
    assert response.status_code == 502 and "secret" not in response.text
    assert a.get("/api/devices").json()[0]["backup_error"] == "unavailable"
