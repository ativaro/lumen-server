import pytest

from uuid import uuid4
from fastapi.testclient import TestClient
from gateway_app import app
from server.db import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures("vault_storage")


def test_ciphertext_versions_cas_replay_scope_and_revocation():
    owner, user = account()
    other, _ = account()

    def device(client, caps):
        d = client.post("/api/devices", json=dict(name="Synthetic vault", capabilities=caps)).json()
        c = TestClient(app)
        c.headers["Authorization"] = "Bearer " + d["token"]
        return c, d

    native, d = device(owner, ["vault_sync"])
    stranger, _ = device(other, ["vault_sync"])
    ordinary, _ = device(owner, ["backup"])
    assert ordinary.get("/bridge/vault").status_code == 403
    # Opaque transport fixture, deliberately not decryptable; native tests validate real KDBX.
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"ciphertext-fixture"
    first = str(uuid4())
    second = str(uuid4())
    branch = str(uuid4())
    route = "/bridge/vault/"
    a = native.post(route + first, content=blob).json()
    assert a["applied"]
    assert native.post(route + first, content=blob).json()["version"]["id"] == first
    assert native.post(route + first, content=blob + b"x").status_code == 409
    assert native.post(route + second + "?expected=" + first, content=blob + b"2").json()["applied"]
    conflict = native.post(route + branch + "?expected=" + first, content=blob + b"offline").json()
    assert not conflict["applied"] and conflict["head"]["id"] == second
    assert len(native.get("/bridge/vault").json()) == 3
    assert native.get(route + branch + "/content").content == blob + b"offline"
    assert stranger.get("/bridge/vault").json() == []
    assert stranger.get(route + branch + "/content").status_code == 404
    assert stranger.post(route + first, content=blob).status_code == 409
    assert stranger.delete(route + branch).status_code == 404
    assert native.post(route + str(uuid4()), content=b"plain password").status_code == 422
    assert native.delete(route + second).status_code == 409
    assert native.delete(route + first).status_code == 200
    assert native.get(route + first + "/content").status_code == 404
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s", (d["id"],))
    assert native.get("/bridge/vault").status_code == 403
    assert native.post(route + str(uuid4()), content=blob).status_code == 403
    assert native.delete(route + branch).status_code == 403
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s", (d["id"],))
    assert native.get("/bridge/vault").status_code == 401


def test_partial_upload_and_size_limit_leave_no_version(rust_server):
    import socket

    owner, _ = account()
    device = owner.post(
        "/api/devices", json=dict(name="Interrupted upload", capabilities=["vault_sync"])
    ).json()
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + device["token"]
    with connection() as db:
        markers = db.execute("SELECT count(*) n FROM storage_gc").fetchone()["n"]
    # A connection lost mid-body never publishes a version.
    with socket.create_connection((rust_server.base_url.host, rust_server.base_url.port)) as raw:
        raw.sendall(("POST /bridge/vault/" + str(uuid4()) + " HTTP/1.1\r\nHost: testserver\r\nAuthorization: Bearer "
                     + device["token"] + "\r\nContent-Length: 4096\r\n\r\n").encode() + b"partial ciphertext")
    assert client.get("/bridge/vault").json() == []
    oversized = bytes.fromhex("03d9a29a67fb4bb501000400") + b"X" * (64 * 1024**2 - 11)
    response = client.post("/bridge/vault/" + str(uuid4()), content=oversized)
    assert response.status_code == 413 and response.json()["detail"] == "Maximal 64 MiB pro Tresorfassung."
    assert client.get("/bridge/vault").json() == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM storage_gc").fetchone()["n"] == markers


def test_browser_personal_versions_share_native_cas_and_require_session_csrf():
    owner, _ = account()
    other, _ = account()
    public = TestClient(app)
    route = "/api/vault/personal/versions"
    assert public.get(route).status_code == 401
    blob = bytes.fromhex("03d9a29a67fb4bb501000400") + b"synthetic-browser-ciphertext"
    identity = str(uuid4())
    first = owner.post(route + "/" + identity, content=blob)
    assert first.status_code == 200 and first.json()["applied"]
    assert other.get(route).json() == []
    assert other.get(route + "/" + identity + "/content").status_code == 404
    assert other.delete(route + "/" + identity).status_code == 404
    assert (
        owner.post(route + "/" + str(uuid4()), content=blob, headers={"X-Lumen-CSRF": "wrong"}).status_code
        == 403
    )
    device = owner.post(
        "/api/devices", json=dict(name="Web interoperability", capabilities=["vault_sync"])
    ).json()
    native = TestClient(app)
    native.headers["Authorization"] = "Bearer " + device["token"]
    assert native.get("/bridge/vault").json()[0]["id"] == identity
    assert native.get("/bridge/vault/" + identity + "/content").content == blob
    assert owner.get(route + "/" + identity + "/content").headers["cache-control"] == "no-store"
    assert native.get(route).status_code == 401


def test_device_revoked_during_upload_cannot_commit():
    owner, _ = account()
    device = owner.post(
        "/api/devices", json={"name": "Revoked during upload", "capabilities": ["vault_sync"]}
    ).json()
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + device["token"]

    def interrupted_rights():
        yield bytes.fromhex("03d9a29a67fb4bb501000400")
        with connection() as db:
            db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
        yield b"synthetic ciphertext"

    # Revocation before the native owner authenticates (401) or during the transfer (403) both fail closed.
    response = client.post("/bridge/vault/" + str(uuid4()), content=interrupted_rights())
    assert response.status_code in (401, 403)
    assert owner.get("/api/vault/personal/versions").json() == []
