from uuid import uuid4
import base64
import httpx
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from test_auth import account


def paired(client, name):
    data = client.post("/api/devices", json={"name": name}).json()
    return data, TestClient(app, headers={"Authorization": "Bearer " + data["token"]})


def test_recovery_is_owner_scoped_read_only_expiring_and_revocable(monkeypatch):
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
    original = httpx.AsyncClient

    async def backend(request):
        assert str(user["id"]) in request.url.path
        assert old["id"] in request.url.path

        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"synthetic encrypted content"

        return httpx.Response(200, stream=Stream())

    monkeypatch.setattr(
        "server.backups.httpx.AsyncClient",
        lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(backend)),
    )
    auth = "Basic " + base64.b64encode((old["id"] + ":" + target["backup_token"]).encode()).decode()
    url = "/backup/" + old["id"] + "/"
    client = TestClient(app, headers={"Authorization": auth})
    assert client.get(url + "config").status_code == 200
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


def test_transport_quota_and_outage_are_visible_without_raw_errors(monkeypatch):
    from server.backup_status import transfer_status

    a, _ = account()
    device, bridge = paired(a, "Errors")
    run = dict(run=str(uuid4()), operation="backup", state="running")
    bridge.post("/bridge/backup-status", json=run)
    transfer_status(device["id"], "quota")
    bridge.post("/bridge/backup-status", json=dict(run, state="failed", error="client"))
    assert a.get("/api/devices").json()[0]["backup_error"] == "quota"
    assert bridge.post("/bridge/backup-status", json=dict(run, state="completed")).status_code == 409
    assert bridge.post("/bridge/backup-status", json=run).status_code == 409
    new = dict(run, run=str(uuid4()))
    bridge.post("/bridge/backup-status", json=new)
    original = httpx.AsyncClient

    async def unavailable(request):
        raise httpx.ConnectError("internal secret never displayed")

    monkeypatch.setattr(
        "server.backups.httpx.AsyncClient",
        lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(unavailable)),
    )
    auth = "Basic " + base64.b64encode((device["id"] + ":" + device["backup_token"]).encode()).decode()
    response = TestClient(app, headers={"Authorization": auth}).get("/backup/" + device["id"] + "/config")
    assert response.status_code == 502 and "secret" not in response.text
    assert a.get("/api/devices").json()[0]["backup_error"] == "unavailable"
