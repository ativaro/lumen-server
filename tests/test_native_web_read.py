"""The real task-bound MCP transport shares the public, untrusted reader."""

import json
from uuid import uuid4

import pytest

from server import assistant_tools, native_tools, web_reader
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account
from test_native_tools import rpc, running

URL = "https://docs.example.test/api/protocol"


def test_native_public_read_is_listed_and_keeps_bound_identity_and_offset(isolated_database, monkeypatch):
    client, user = account()
    task = running(client, user)
    bound = dict(task)
    calls = []
    expected = dict(url=URL, title="Protocol", text="Untrusted protocol excerpt", next_offset=24000, untrusted=True)

    def read(url, offset=0):
        calls.append((url, offset))
        return expected

    monkeypatch.setattr(web_reader, "read", read)
    with native_tools.binding(task, lambda: None) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        item = next(row for row in listing if row["name"] == "lumen_web_read")
        assert set(item["inputSchema"]["properties"]) == {"url", "offset"}
        assert item["inputSchema"]["additionalProperties"] is False
        task.update(id=uuid4(), actor_id=uuid4(), data_owner=DataOwner(uuid4()))
        result = rpc(native, "tools/call", dict(name="lumen_web_read", arguments=dict(url=URL, offset=12000)), 2).json()["result"]
        assert not result.get("isError")
        assert json.loads(result["content"][0]["text"]) == expected
    assert calls == [(URL, 12000)]
    rows = assistant_tools.history(bound)
    assert len(rows) == 1 and rows[0]["name"] == "lumen_web_read"
    assert rows[0]["arguments"] == dict(url=URL, offset=12000) and rows[0]["result"]["untrusted"]


@pytest.mark.parametrize("injection", ["actor_id", "workspace_id", "task", "headers"])
def test_model_cannot_inject_identity_or_request_headers(isolated_database, monkeypatch, injection):
    client, user = account()
    task = running(client, user)
    monkeypatch.setattr(web_reader, "read", lambda *a, **kw: pytest.fail("Rejected inputs cannot fetch"))
    arguments = dict(url=URL, **{injection: {"Cookie": "synthetic"} if injection == "headers" else str(uuid4())})
    with native_tools.binding(task, lambda: None) as native:
        response = rpc(native, "tools/call", dict(name="lumen_web_read", arguments=arguments)).json()["result"]
        assert response["isError"]


@pytest.mark.parametrize("revocation", ["cancel", "device"])
def test_current_revocation_stops_native_public_reader(isolated_database, monkeypatch, revocation):
    from server.service_tasks import guard

    client, user = account()
    task = running(client, user)
    device = client.post("/api/devices", json=dict(name="Synthetic documentation client", capabilities=["tasks"])).json()
    task["tool_device_id"] = device["id"]
    calls = []

    def check():
        with connection(user["id"]) as db:
            guard(db, task["id"], {"id": user["id"]}, task["generation"], ("running",))

    def read(url, offset=0):
        calls.append((url, offset))
        return dict(url=url, text="Protocol", next_offset=None, untrusted=True)

    monkeypatch.setattr(web_reader, "read", read)
    with native_tools.binding(task, check) as native:
        first = rpc(native, "tools/call", dict(name="lumen_web_read", arguments=dict(url=URL)), 1).json()["result"]
        assert not first.get("isError"), first
        with connection() as db:
            if revocation == "cancel":
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
            else:
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
        rejected = rpc(native, "tools/call", dict(name="lumen_web_read", arguments=dict(url=URL, offset=12000)), 2).json()["result"]
        assert rejected["isError"]
    assert calls == [(URL, 0)]


def test_native_learning_keeps_its_separate_tool_inventory():
    from server.memory_agent import TOOLS

    with native_tools.binding({}, lambda: None, learning=object()) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        assert {row["name"] for row in listing} == {row["name"] for row in TOOLS}
        assert "lumen_web_read" not in {row["name"] for row in listing}


def test_native_public_search_has_no_model_dependency_and_rechecks_cancellation(isolated_database, monkeypatch):
    from server import engine, web_search
    from server.service_tasks import guard

    client, user = account()
    task = running(client, user)
    calls = []
    monkeypatch.setattr(engine, "load_config", lambda *a: pytest.fail("Search must not read model credentials"))

    def check():
        with connection(user["id"]) as db:
            guard(db, task["id"], {"id": user["id"]}, task["generation"], ("running",))

    def request(parsed, method, path, body, headers, **kw):
        query = json.loads(body)["params"]["arguments"]["query"]
        calls.append(query)
        if len(calls) == 2:
            with connection() as db:
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
        value = dict(jsonrpc="2.0", id=1, result=dict(content=[dict(type="text", text="Public evidence https://example.test/source")]))
        return 200, {"content-type": "application/json"}, json.dumps(value).encode()

    monkeypatch.setattr(web_search, "https_request", request)
    with native_tools.binding(task, check) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        item = next(row for row in listing if row["name"] == "lumen_web_search")
        assert set(item["inputSchema"]["properties"]) == {"query", "max_results"}
        assert "ollama" not in item["description"].lower()
        for identity in (1, 2, 3):
            result = rpc(native, "tools/call", dict(name="lumen_web_search", arguments=dict(query="public synthetic topic")), identity).json()["result"]
            assert bool(result.get("isError")) == (identity > 1)
    assert calls == ["public synthetic topic"] * 2
    history = assistant_tools.history(task)
    # Both attempted reads keep their audit receipts; the cancelled result was not returned to the model.
    assert len(history) == 2 and all(row["result"]["provider"] == "exa" for row in history)
