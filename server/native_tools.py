"""Native MCP transport bound to one server-owned task, never model-supplied identity."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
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
from starlette.requests import Request
from fastapi import HTTPException
import uvicorn

from . import assistant_tools


def _tool_schema(value):
    """Omit display titles from MCP schemas, preserving literal argument data."""
    if isinstance(value, list):
        return [_tool_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: item if key in {"default", "const", "enum", "examples"} else _tool_schema(item)
        for key, item in value.items()
        if not (key == "title" and isinstance(item, str))
    }


def source_content(name, result):
    if name == 'lumen_browser_call' and isinstance(result,dict):
        visible={key:value for key,value in result.items() if key!='content'}
        return [types.TextContent(type='text',text=json.dumps(visible,ensure_ascii=False)),
                *[types.ImageContent.model_validate(item) if item.get('type')=='image'
                  else types.TextContent(type='text',text=item.get('text',''))
                  for item in result.get('content',[]) if item.get('type') in ('text','image')]]
    image = result.get('_image') if isinstance(result, dict) and name in ('lumen_files_read', 'lumen_project_source_read', 'lumen_code_material_read') else None
    visible = {key: value for key, value in result.items() if key != '_image'} if image else result
    content = [types.TextContent(type='text', text=json.dumps(visible, ensure_ascii=False))]
    if image:
        content.append(types.ImageContent(type='image', mimeType=image['mime_type'], data=image['data']))
    return content

@contextmanager
def binding(task, check, *, learning=None, provider=None):
    task = deepcopy(task)
    remote = dict(entries={}, refs=[], ports=[])
    if learning is None:
        from . import remote_mcp
        remote = deepcopy(remote_mcp.configuration(task))
    identity, token = uuid4(), secrets.token_urlsafe(32)
    stdio = None
    stdio_transports = {}
    if task.get('_code_project') and task.get('_code_mode') == 'build':
        from .code_native_tools import runtime
        stdio = runtime(task, 'GET', 'stdio')
    stdio_checked = 0
    relay_routes = {"/remote/"+entry["url"].split(':',1)[1]:entry["url"].split(':',1)[0]
                    for entry in remote["entries"].values() if entry["url"].startswith(("vault-mcp:","remote-mcp:"))}
    failure = []
    lock = asyncio.Lock()
    active = True

    def validate():
        nonlocal stdio_checked
        if not active or failure:
            raise RuntimeError("Native Werkzeugverbindung ist beendet oder fehlgeschlagen.")
        check()
        if learning is None:
            remote_mcp.check(task, remote["refs"])
        if stdio and stdio['names'] and time.monotonic() - stdio_checked > 5:
            current = runtime(task, 'POST', 'stdio/'+str(identity)+'/keepalive', {'fingerprint':stdio['fingerprint']})
            if current != stdio:
                raise RuntimeError('Das freigegebene MCP-Ausführungsziel wurde geändert.')
            stdio_checked = time.monotonic()

    validate()

    learning_calls = {}

    def call(request_id, name, arguments):
        validate()
        if learning is not None:
            key=json.dumps(request_id)
            if key in learning_calls:
                old_name, old_args, result = learning_calls[key]
                if old_name != name or old_args != arguments:
                    raise ValueError("Changed learning retry")
                return result
            result=learning.call(name, arguments)
            validate()
            learning_calls[key]=(name, deepcopy(arguments), result)
            return result
        spec = assistant_tools.TOOLS.get(name)
        if spec is None:
            raise RuntimeError("Werkzeug ist für diesen nativen Ablauf nicht freigegeben.")
        try:
            assistant_tools.permitted(task, spec, assistant_tools.principal(task))
        except HTTPException:
            raise RuntimeError("Werkzeug ist für diesen nativen Ablauf nicht freigegeben.") from None
        call_id = uuid5(identity, json.dumps(request_id))
        rows = assistant_tools.history(task)
        for row in rows:
            if row["id"] == call_id:
                if row["name"] != name or row["arguments"] != arguments:
                    raise RuntimeError("Wiederholter Aufruf mit abweichenden Parametern.")
                return row["result"]
            if (
                assistant_tools.TOOLS[name]["writes"] and task.get('_code_project') is not True
                and not assistant_tools.TOOLS[name].get('external')
                and row["name"] == name
                and row["arguments"] == arguments
            ):
                raise RuntimeError("Eine schreibende Werkzeugausführung wird nicht automatisch wiederholt.")
        if task.get('_code_project') is not True and assistant_tools.TOOLS[name]['writes'] and not assistant_tools.TOOLS[name].get('external') and sum(
            bool(assistant_tools.TOOLS.get(row['name'], {}).get('writes')) and not assistant_tools.TOOLS.get(row['name'],{}).get('external') for row in rows
        ) >= 12:
            raise RuntimeError("Maximal zwölf schreibende Werkzeugaufrufe pro Auftrag.")
        result = assistant_tools.execute(task, name, arguments, call_id, validate)
        if isinstance(result, dict) and result.get("uncertain"):
            raise RuntimeError("Unklarer Schreibausgang; Ergebnis zuerst prüfen.")
        return result

    async def list_tools(ctx, params):
        await anyio.to_thread.run_sync(validate)
        if learning is not None:
            from .memory_agent import TOOLS
            return types.ListToolsResult(tools=[types.Tool(**row) for row in TOOLS])
        rows = await anyio.to_thread.run_sync(assistant_tools.catalogue, task)
        await anyio.to_thread.run_sync(validate)
        return types.ListToolsResult(
            tools=[
                types.Tool(name=row["name"], description=row["description"], inputSchema=_tool_schema(row["inputSchema"]))
                for row in rows
            ]
        )

    async def call_tool(ctx, params):
        async with lock:
            try:
                result = await anyio.to_thread.run_sync(
                    call, ctx.request_id, params.name, params.arguments or {}
                )
                return types.CallToolResult(
                    content=source_content(params.name, result),
                    isError=isinstance(result, dict) and ("error" in result or result.get("isError") is True),
                )
            except ValueError as error:
                if learning is not None and learning.calls <= 6:
                    return types.CallToolResult(content=[types.TextContent(type="text",text=str(error))],isError=True)
                failure.append(True)
                return types.CallToolResult(content=[types.TextContent(type="text",text="Lumen stopped this tool connection.")],isError=True)
            except Exception as error:
                if learning is not None:
                    import logging
                    import traceback
                    frame=traceback.extract_tb(error.__traceback__)[-1]
                    logging.getLogger(__name__).warning("memory.tool.failed: %s %s:%d",type(error).__name__,frame.name,frame.lineno)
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
    if stdio:
        from .code_stdio import METHODS
        handlers = {'on_list_tools':'tools/list', 'on_call_tool':'tools/call',
                    'on_list_resources':'resources/list', 'on_list_resource_templates':'resources/templates/list',
                    'on_read_resource':'resources/read', 'on_list_prompts':'prompts/list', 'on_get_prompt':'prompts/get'}
        def callback(name, method):
            async def forward(ctx, params):
                await anyio.to_thread.run_sync(validate)
                payload = dict(fingerprint=stdio['fingerprint'], method=method,
                               params=params.model_dump(mode='json',by_alias=True,exclude_none=True) if params else {})
                result = await anyio.to_thread.run_sync(runtime,task,'POST','stdio/'+str(identity)+'/'+name,payload)
                await anyio.to_thread.run_sync(validate)
                return METHODS[method][1].model_validate(result)
            return forward
        for name in stdio['names']:
            relay = Server(name, **{key:callback(name,method) for key,method in handlers.items()})
            stdio_transports['/stdio/'+name] = relay.streamable_http_app(
                stateless_http=True,json_response=True,streamable_http_path='/stdio/'+name,max_request_body_size=65536)

    @asynccontextmanager
    async def lifespan(application):
        async with AsyncExitStack() as stack:
            for child in [transport, *stdio_transports.values()]:
                await stack.enter_async_context(child.router.lifespan_context(child))
            yield

    from starlette.applications import Starlette
    lifecycle = Starlette(lifespan=lifespan)

    async def app(scope, receive, send):
        if scope['type'] == 'lifespan':
            await lifecycle(scope,receive,send)
            return
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            authorized = secrets.compare_digest(headers.get(b"authorization", b""), ("Bearer " + token).encode())
            if scope['path'].startswith('/model/') and provider is not None:
                authorized |= any(secrets.compare_digest(headers.get(name, b''), token.encode())
                                  for name in (b'x-api-key', b'api-key', b'x-goog-api-key'))
            if not active or not authorized:
                await Response(status_code=401)(scope, receive, send)
                return
            if scope['path'] in stdio_transports:
                try:
                    await anyio.to_thread.run_sync(validate)
                    await stdio_transports[scope['path']](scope, receive, send)
                except Exception:
                    await Response(status_code=403)(scope,receive,send)
                return
            if scope['path'].startswith('/model/') and provider is not None:
                from .code_model_proxy import forward
                response = await forward(Request(scope, receive), provider, validate)
                await response(scope, receive, send)
                return
            if scope["path"].startswith("/remote/"):
                ref = next((r for r in remote["refs"] if scope["path"] == "/remote/"+r["id"]
                            and scope["path"] in relay_routes), None)
                if ref is None:
                    await Response(status_code=403)(scope, receive, send)
                    return
                from . import vault_mcp, remote_mcp
                forward = vault_mcp.forward if relay_routes[scope['path']] == 'vault-mcp' else remote_mcp.forward
                try:
                    response = await forward(Request(scope,receive), task, ref, validate)
                except HTTPException as exc:
                    response = Response(status_code=exc.status_code)
                await response(scope, receive, send)
                return
        await transport(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        for entry in remote["entries"].values():
            if entry["url"].startswith(("vault-mcp:","remote-mcp:")):
                entry["url"] = f"http://127.0.0.1:{port}/remote/"+entry["url"].split(':',1)[1]
                entry["headers"] = {"Authorization":"Bearer "+token}
        for path in stdio_transports:
            remote['entries']['s_'+path.rsplit('/',1)[1]] = dict(type='remote',url=f'http://127.0.0.1:{port}'+path,
                headers={'Authorization':'Bearer '+token},enabled=True,oauth=False)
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
                id=str(identity), url=f"http://127.0.0.1:{port}/mcp", token=token, port=port, check=validate, learning=learning is not None,
                remote_mcp=remote["entries"], remote_ports=remote["ports"],
            )
        finally:
            active = False
            if stdio and stdio['names']:
                try:
                    runtime(task,'DELETE','stdio/'+str(identity))
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning('MCP cleanup unavailable; the short task lease will expire.')
            listener.should_exit = True
            thread.join(timeout=10)
            from .vault_mcp_transport import forget_tasks
            for ref in remote['refs']:
                if relay_routes.get('/remote/'+ref['id']) == 'remote-mcp':
                    forget_tasks('stored:'+ref['id']+':'+str(ref['revision']), {str(task['id'])+':'+str(task['generation'])})


def enabled(task):
    import os

    if task.get('routine_id'):
        from .remote_mcp import routine_delegated
        return os.getenv('LUMEN_NATIVE_MEMORY_TOOLS','true') == 'true' and routine_delegated(task)
    return (
        os.getenv("LUMEN_NATIVE_MEMORY_TOOLS", "true") == "true"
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
