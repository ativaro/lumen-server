"""Native MCP transport bound to one server-owned task, never model-supplied identity."""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json
import secrets
import socket
import threading
import time
from uuid import uuid4, uuid5

import anyio
from mcp import types
from mcp.server.lowlevel.server import Server
from starlette.responses import Response
import uvicorn

from . import assistant_tools

# First qualified slice. Add other app tools only with their native execution proof.
NAMES = {
    "lumen_notes_search",
    "lumen_notes_read",
    "lumen_memory_list",
    "lumen_memory_read",
    "lumen_memory_propose",
    "lumen_memory_forget",
}


@contextmanager
def binding(task, check):
    task = deepcopy(task)
    identity, token = uuid4(), secrets.token_urlsafe(32)
    failure = []
    lock = asyncio.Lock()
    active = True

    def validate():
        if not active or failure:
            raise RuntimeError("Native Werkzeugverbindung ist beendet oder fehlgeschlagen.")
        check()

    def call(request_id, name, arguments):
        validate()
        if name not in NAMES:
            raise RuntimeError("Werkzeug ist für diesen nativen Ablauf nicht freigegeben.")
        call_id = uuid5(identity, json.dumps(request_id))
        rows = assistant_tools.history(task)
        for row in rows:
            if row["id"] == call_id:
                if row["name"] != name or row["arguments"] != arguments:
                    raise RuntimeError("Wiederholter Aufruf mit abweichenden Parametern.")
                return row["result"]
            if (
                assistant_tools.TOOLS[name]["writes"]
                and row["name"] == name
                and row["arguments"] == arguments
            ):
                raise RuntimeError("Eine schreibende Werkzeugausführung wird nicht automatisch wiederholt.")
        if len(rows) >= 12:
            raise RuntimeError("Maximal zwölf Werkzeugaufrufe pro Auftrag.")
        result = assistant_tools.execute(task, name, arguments, call_id, validate)
        if isinstance(result, dict) and result.get("uncertain"):
            raise RuntimeError("Unklarer Schreibausgang; Ergebnis zuerst prüfen.")
        return result

    async def list_tools(ctx, params):
        await anyio.to_thread.run_sync(validate)
        rows = await anyio.to_thread.run_sync(assistant_tools.catalogue, task)
        return types.ListToolsResult(
            tools=[
                types.Tool(name=row["name"], description=row["description"], inputSchema=row["inputSchema"])
                for row in rows
                if row["name"] in NAMES
            ]
        )

    async def call_tool(ctx, params):
        async with lock:
            try:
                result = await anyio.to_thread.run_sync(
                    call, ctx.request_id, params.name, params.arguments or {}
                )
                return types.CallToolResult(
                    content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
                    isError=isinstance(result, dict) and "error" in result,
                )
            except Exception:
                failure.append(True)
                return types.CallToolResult(
                    content=[
                        types.TextContent(
                            type="text",
                            text="Lumen stopped this tool connection. Check the task before retrying.",
                        )
                    ],
                    isError=True,
                )

    server = Server("Lumen task tools", on_list_tools=list_tools, on_call_tool=call_tool)
    transport = server.streamable_http_app(
        stateless_http=True, json_response=True, max_request_body_size=65536
    )

    async def app(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if not active or not secrets.compare_digest(
                headers.get(b"authorization", b""), ("Bearer " + token).encode()
            ):
                await Response(status_code=401)(scope, receive, send)
                return
        await transport(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        listener = uvicorn.Server(
            uvicorn.Config(app, log_level="critical", access_log=False, timeout_graceful_shutdown=5)
        )
        thread = threading.Thread(target=listener.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not listener.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Native Werkzeugverbindung konnte nicht starten.")
                time.sleep(0.01)
            yield dict(
                id=str(identity), url=f"http://127.0.0.1:{port}/mcp", token=token, port=port, check=validate
            )
        finally:
            active = False
            listener.should_exit = True
            thread.join(timeout=10)


def enabled(task):
    import os

    return (
        os.getenv("LUMEN_NATIVE_MEMORY_TOOLS") == "true"
        and task.get("tools_enabled")
        and task["kind"] == "assistant"
        and not task.get("routine_id")
        and not task.get("service_refs")
    )


def run(task, context, check, progress):
    from . import engine

    with binding(task, check) as native:
        try:
            return engine.respond({**task, "_native": native}, context, native["check"], progress)
        finally:
            engine.finish_native(task, native["id"])
