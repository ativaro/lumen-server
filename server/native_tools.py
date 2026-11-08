"""Native MCP transport bound to one server-owned task, never model-supplied identity."""

from contextlib import contextmanager
from copy import deepcopy
import json
import secrets
import time
from uuid import uuid4, uuid5

from mcp import types
from fastapi import HTTPException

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
    host_check = None
    if task.get('_code_project') and task.get('_code_mode') == 'build':
        from .code_native_tools import runtime
        stdio = runtime(task, 'GET', 'stdio')
    stdio_checked = 0
    relay_routes = {"/remote/"+entry["url"].split(':',1)[1]:entry["url"].split(':',1)[0]
                    for entry in remote["entries"].values() if entry["url"].startswith(("vault-mcp:","remote-mcp:"))}
    failure = []
    active = True

    def validate():
        nonlocal stdio_checked
        if not active or failure:
            raise RuntimeError("Native Werkzeugverbindung ist beendet oder fehlgeschlagen.")
        check()
        if host_check:
            host_check()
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

    def dispatch(operation, data):
        if operation == "check":
            try:
                validate()
                return True
            except HTTPException as error:
                return {"status": error.status_code}
            except Exception:
                return False
        if operation == "list":
            validate()
            if learning is not None:
                from .memory_agent import TOOLS
                rows = TOOLS
            else:
                rows = assistant_tools.catalogue(task)
            tools = [dict(name=row["name"], description=row["description"],
                          inputSchema=_tool_schema(row["inputSchema"])) for row in rows]
            validate()
            return {"tools": tools}
        if operation == "stdio":
            from .code_stdio import METHODS
            validate()
            if not stdio or data["name"] not in stdio["names"] or data["method"] not in METHODS:
                raise RuntimeError("MCP-Ziel nicht freigegeben.")
            result = runtime(task, 'POST', 'stdio/'+str(identity)+'/'+data['name'],
                             dict(fingerprint=stdio['fingerprint'], method=data['method'], params=data['params']))
            validate()
            return METHODS[data["method"]][1].model_validate(result).model_dump(
                mode="json", by_alias=True, exclude_none=True)
        try:
            result = call(data["id"], data["name"], data["arguments"])
            return dict(content=[item.model_dump(mode="json", exclude_none=True)
                                 for item in source_content(data["name"], result)],
                        isError=isinstance(result, dict) and ("error" in result or result.get("isError") is True))
        except ValueError as error:
            if learning is not None and learning.calls <= 6:
                return dict(content=[dict(type="text", text=str(error))], isError=True)
        except Exception as error:
            if learning is not None:
                import logging
                import traceback
                frame = traceback.extract_tb(error.__traceback__)[-1]
                logging.getLogger(__name__).warning("memory.tool.failed: %s %s:%d", type(error).__name__, frame.name, frame.lineno)
        failure.append(True)
        return dict(content=[dict(type="text", text="Lumen stopped this tool connection. Check the task before retrying.")], isError=True)

    from . import native_tool_host, mcp_gateway
    relays = {}
    for ref in remote["refs"]:
        path = "/remote/" + ref["id"]
        if path in relay_routes:
            kind = relay_routes[path]
            relays[ref["id"]] = dict(url=mcp_gateway.connector_url(ref["id"], kind),
                                    token=mcp_gateway.ticket(task, ref, kind))
    config = dict(token=token, remotes=relays, stdio=stdio['names'] if stdio else [],
                  provider=dict(base_url=provider['base_url'], api_key=provider.get('api_key','')) if provider else None)
    try:
        with native_tool_host.start(config, dispatch) as (port, host_check):
            for entry in remote["entries"].values():
                if entry["url"].startswith(("vault-mcp:", "remote-mcp:")):
                    entry["url"] = f"http://127.0.0.1:{port}/remote/" + entry["url"].split(':', 1)[1]
                    entry["headers"] = {"Authorization": "Bearer " + token}
            if stdio:
                for name in stdio['names']:
                    remote['entries']['s_'+name] = dict(type='remote', url=f'http://127.0.0.1:{port}/stdio/'+name,
                        headers={'Authorization': 'Bearer '+token}, enabled=True, oauth=False)
            yield dict(id=str(identity), url=f"http://127.0.0.1:{port}/mcp", token=token, port=port,
                       check=validate, learning=learning is not None, remote_mcp=remote["entries"], remote_ports=remote["ports"])
    finally:
        active = False
        if stdio and stdio['names']:
            try:
                runtime(task, 'DELETE', 'stdio/'+str(identity))
            except Exception:
                import logging
                logging.getLogger(__name__).warning('MCP cleanup unavailable; the short task lease will expire.')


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
