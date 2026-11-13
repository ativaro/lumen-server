"""The Rust ownership inventory must see the same API that FastAPI exposes."""

import asyncio
import copy
import json
import socket
import subprocess

import pytest
import psycopg

from fastapi import APIRouter, Depends, FastAPI

from scripts.backend_inventory import ROOT, assign_ownership, client_references, dependencies, effective_routes, registered_entries


def test_lazy_nested_router_preserves_prefix_and_inherited_authority():
    def authenticated():
        raise AssertionError("Inventory must not execute authentication")

    def read():
        raise AssertionError("Inventory must not execute a handler")

    child = APIRouter(prefix="/files")
    child.add_api_route("/{id}", read, methods=["GET"], include_in_schema=False)
    parent = APIRouter(prefix="/api", dependencies=[Depends(authenticated)])
    parent.include_router(child, prefix="/drive")
    app = FastAPI(openapi_url=None)
    app.include_router(parent)
    route, = effective_routes(app.routes)
    assert route.path == "/api/drive/files/{id}"
    assert route.methods == {"GET"}
    assert dependencies(route.dependant) == [__name__ + ".test_lazy_nested_router_preserves_prefix_and_inherited_authority.<locals>.authenticated"]


def test_registered_inventory_is_offline_and_includes_hidden_routes_and_tools(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Inventory must not connect to a network or database")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(psycopg, "connect", forbidden)
    monkeypatch.setattr(psycopg.Connection, "connect", forbidden)
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", forbidden)
    entries = asyncio.run(registered_entries())
    from server.app import app
    from server.assistant_tools import TOOLS
    from server.mcp import server as mcp

    ids = {item["id"] for item in entries}
    assert len(ids) == len(entries)
    assert {"mount:/mcp", "framework:/openapi.json"} <= ids  # code-preview: preview sockets are native
    # worker: the native worker owns every queue and timer; no Python queue or schedule remains.
    assert not any(row["kind"] in ("queue", "queue-library", "scheduled") for row in entries)
    assert "lifecycle:server.worker.main" not in ids
    assert {"service:server.code_runner.Handler.route", "service:server.code_ssh.serve",
            "service:server.native_tools.binding", "service:server.task_execution.serve"} <= ids
    # encoder: the resident memory encoder is the native worker's, not a Python service.
    assert not any("memory_service" in item for item in ids)
    assert {"agent:" + name for name in TOOLS} <= ids
    assert {"mcp:" + tool.name for tool in asyncio.run(mcp.list_tools())} <= ids
    documented = {(method.upper(), path) for path, methods in app.openapi()["paths"].items()
                  for method in methods if method in {"get", "post", "put", "patch", "delete", "options", "head"}}
    inventoried = {(row["method"], row["schema_path"]) for row in entries if row["kind"] == "http"}
    assert documented <= inventoried
    assert any(row["dependencies"] for row in entries if row["kind"] == "http")
    assert all(row["file"].startswith("server/") and len(row["source_sha256"]) == 64
               for row in entries if "source_sha256" in row)
    policy = json.loads((ROOT / "tasks/backend-ownership.json").read_text())
    owned = {row["id"]: row for row in assign_ownership(entries, policy)}
    assert "POST:/bridge/drive/migrations/{identity}" not in owned  # no-workspaces: the Drive migration is removed
    assert "GET:/api/inbox/chat" not in owned  # inbox-calendar: the Inbox chat and task routes are native-only
    assert all(row["contract_tests"] for row in owned.values())
    with pytest.raises(KeyError):
        assign_ownership(entries + [{"id": "GET:/new", "kind": "http", "owner": "server.new.read"}], policy)
    with pytest.raises(ValueError, match="Tool ownership"):
        assign_ownership([row for row in entries if row["id"] != "agent:lumen_drive_search"], policy)
    broken = copy.deepcopy(policy)
    broken["groups"]["drive"]["contract_tests"] = ["tests/does_not_exist.py"]
    with pytest.raises(ValueError, match="Missing contract test"):
        assign_ownership(entries, broken)
    # A reintroduced Python clock or dispatcher would need its own inventory entry.
    assert not (ROOT / "server/worker.py").exists()

def test_client_evidence_is_bounded_and_absence_is_not_dead_code(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/client.ts").write_text('api("/files");\n')
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Test", "-c", "user.email=test@example.test",
                    "commit", "-qm", "Synthetic caller"], check=True)
    rows = [{"id": "GET:/api/files", "kind": "http", "path": "/api/files"},
            {"id": "GET:/api/dynamic", "kind": "http", "path": "/api/dynamic"}]
    clients = client_references(rows, {"web": (tmp_path, "src", {".ts"})})
    assert clients["web"]["files_read"] == 1
    assert rows[0]["client_literal_references"]["web"]["sample"] == [{"file": "src/client.ts", "line": 1}]
    missing = rows[1]["client_literal_references"]["web"]
    assert missing["count"] == 0 and "retain registered contract" in missing["interpretation"]
