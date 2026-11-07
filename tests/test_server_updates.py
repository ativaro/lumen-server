import asyncio
import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from server import server_updates as updates
from server.auth import admin_user


@pytest.fixture
def client(monkeypatch, tmp_path):
    app = FastAPI()
    app.include_router(updates.router)
    app.dependency_overrides[admin_user] = lambda: {"id": "admin", "admin": True}
    monkeypatch.setattr(updates, "socket_path", lambda: tmp_path / "control.sock")
    with TestClient(app) as client:
        yield client


def test_unconfigured_manager_is_visible_without_fake_update(client, monkeypatch):
    monkeypatch.setenv("LUMEN_DEPLOYMENT_MANAGER", "helm")
    assert client.get("/api/server-updates").json() == {"available": False, "manager": "helm"}


def test_every_route_requires_server_administration(client):
    def denied():
        raise HTTPException(403, "administrator required")

    client.app.dependency_overrides[admin_user] = denied
    for method, url, body in [
        ("GET", "/api/server-updates", None),
        ("POST", "/api/server-updates", {"action": "check"}),
        ("PUT", "/api/server-updates/policy", {"mode": "automatic", "hour": 3}),
    ]:
        assert client.request(method, url, json=body).status_code == 403


@pytest.mark.parametrize("body", [
    {"action": "shell", "command": "id"},
    {"action": "install"},
    {"action": "check", "sequence": 2},
    {"action": "install", "sequence": -1},
    {"action": "rollback"},
    {"action": "install", "sequence": True},
    {"action": "install", "sequence": 1, "url": "https://other.test"},
])
def test_protocol_rejects_unbound_operations(client, body):
    assert client.post("/api/server-updates", json=body).status_code == 422


def test_action_and_policy_have_exact_socket_contract(client, monkeypatch):
    seen = []

    async def exchange(body):
        seen.append(body)
        return {"accepted": True}

    monkeypatch.setattr(updates, "exchange", exchange)
    assert client.post("/api/server-updates", json={"action": "install", "sequence": 42}).status_code == 200
    assert client.put("/api/server-updates/policy", json={"mode": "automatic", "hour": 3}).status_code == 200
    assert seen == [{"action": "install", "sequence": 42}, {"action": "policy", "mode": "automatic", "hour": 3}]
    assert client.put("/api/server-updates/policy", json={"mode": "automatic", "hour": 24}).status_code == 422


def test_unix_transport_serializes_once_and_handles_conflicts(monkeypatch, tmp_path):
    path = tmp_path / "update.sock"
    monkeypatch.setattr(updates, "socket_path", lambda: path)

    async def run():
        async def respond(reader, writer):
            assert json.loads(await reader.readline()) == {"action": "check"}
            writer.write(b'{"ok":false,"error":"Already busy"}\n')
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_unix_server(respond, path=path):
            with pytest.raises(HTTPException) as error:
                await updates.exchange({"action": "check"})
            assert error.value.status_code == 409
            assert error.value.detail == "Already busy"

    asyncio.run(run())


def test_maintenance_marker_is_shared_with_the_worker(monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "socket_path", lambda: tmp_path / "control.sock")
    assert not updates.maintenance()
    (tmp_path / "maintenance").write_text("update")
    assert updates.maintenance()


def test_no_docker_access_is_added_to_the_app():
    root = Path(__file__).parents[1]
    compose = (root / "deploy/container/compose.yaml").read_text()
    assert "/var/run/docker.sock" not in compose
    assert "target: /run/lumen-updater, read_only: true" in compose
    assert "while maintenance():" in (root / "server/worker.py").read_text()


def test_update_notifications_use_only_active_administrators(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from server import content, db, notifications

    (tmp_path / "control.sock").touch()
    monkeypatch.setattr(updates, "socket_path", lambda: tmp_path / "control.sock")
    queries, emitted = [], []

    class Database:
        def execute(self, query, params=()):
            queries.append((query, params))
            return self

        def fetchall(self):
            return [{"id": "admin-fixture"}]

    async def status(_):
        return {"candidate": {"sequence": 9, "version": "1.2"}, "current": None, "held_sequence": 9}

    monkeypatch.setattr(db, "connection", lambda: nullcontext(Database()))
    monkeypatch.setattr(updates, "exchange", status)
    monkeypatch.setattr(content, "personal_owner", lambda user: user["id"])
    monkeypatch.setattr(notifications, "publish", lambda *args, **kwargs: emitted.append((args, kwargs)))
    asyncio.run(updates.notify_administrators())
    assert "WHERE admin AND active" in queries[0][0]
    assert emitted[0][0][1] == "admin-fixture"
    assert emitted[0][1]["key"] == "server-update:9"
    assert emitted[0][1]["kind"] == "problem"
    assert emitted[0][1]["attention"] is True
