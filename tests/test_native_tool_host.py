"""Actual local HTTP and the installed MCP SDK against the native listener."""

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import pytest

from native_tool_host import start

TOKEN = "synthetic-tool-host-capability-0123456789"


def configuration():
    return dict(token=TOKEN, remotes={}, stdio=[], provider=None)


def test_current_mcp_sdk_negotiates_lists_and_calls_native_transport():
    seen = []

    def dispatch(operation, data):
        seen.append(operation)
        if operation == "check":
            return True
        if operation == "list":
            return {"tools": [{"name": "fixture", "description": "Test", "inputSchema": {"type": "object"}}]}
        assert operation == "call" and data["name"] == "fixture"
        return {"content": [{"type": "text", "text": "Verified"}]}

    async def client(port):
        async with httpx.AsyncClient(headers={"Authorization": "Bearer " + TOKEN}) as http:
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    assert (await session.list_tools()).tools[0].name == "fixture"
                    assert (await session.call_tool("fixture", {})).content[0].text == "Verified"

    with start(configuration(), dispatch) as (port, check):
        anyio.run(client, port)
        check()
    assert seen.count("call") == 1


@pytest.mark.parametrize("case", ["token", "origin", "batch", "oversized", "version"])
def test_native_mcp_rejects_unauthorized_or_invalid_request_before_dispatch(case):
    seen = []
    with start(configuration(), lambda op, data: seen.append(op) or True) as (port, _):
        headers = {"Authorization": "Bearer " + TOKEN, "accept": "application/json, text/event-stream"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        if case == "token":
            headers["Authorization"] = "Bearer wrong"
        if case == "origin":
            headers["Origin"] = "https://untrusted.invalid"
        if case == "batch":
            body = [body]
        if case == "oversized":
            body["params"] = {"text": "x" * (9 * 1024 * 1024)}
        if case == "version":
            headers["MCP-Protocol-Version"] = "invalid"
        reply = httpx.post(f"http://127.0.0.1:{port}/mcp", headers=headers, json=body)
        assert reply.status_code in (400, 401, 403, 413)
    assert seen == []


def test_disconnected_call_finishes_once_and_does_not_corrupt_next_reply():
    from threading import Event

    began, release = Event(), Event()
    calls = []

    def dispatch(operation, data):
        if operation == "call":
            calls.append(data)
            began.set()
            assert release.wait(2)
            return {"content": [{"type": "text", "text": "done"}]}
        if operation == "list":
            return {"tools": []}
        return True

    with start(configuration(), dispatch) as (port, check):
        headers = {"Authorization": "Bearer " + TOKEN, "accept": "application/json, text/event-stream"}
        url = f"http://127.0.0.1:{port}/mcp"
        try:
            with pytest.raises(httpx.ReadTimeout):
                httpx.post(
                    url,
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "fixture"}},
                    timeout=0.1,
                )
            assert began.is_set()
        finally:
            release.set()
        reply = httpx.post(
            url, headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, timeout=2
        )
        assert reply.json()["id"] == 2 and reply.json()["result"] == {"tools": []}
        check()
    assert len(calls) == 1
