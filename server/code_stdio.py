"""MCP subprocesses live only on the explicitly selected SSH target."""
from contextlib import ExitStack
import hashlib
import json
import os
import shlex
import threading
import time
from uuid import UUID

from anyio.from_thread import start_blocking_portal
from anyio import fail_after
from mcp import ClientSession, types
from mcp.client.stdio import StdioServerParameters, stdio_client

try:
    from . import code_ssh
except ImportError:
    import code_ssh


METHODS = {
    'tools/list': (types.ListToolsRequest, types.ListToolsResult),
    'tools/call': (types.CallToolRequest, types.CallToolResult),
    'resources/list': (types.ListResourcesRequest, types.ListResourcesResult),
    'resources/templates/list': (types.ListResourceTemplatesRequest, types.ListResourceTemplatesResult),
    'resources/read': (types.ReadResourceRequest, types.ReadResourceResult),
    'prompts/list': (types.ListPromptsRequest, types.ListPromptsResult),
    'prompts/get': (types.GetPromptRequest, types.GetPromptResult),
}


def connect(parameters):
    """One owned MCP process; callers supply its authorization and lifetime."""
    stack = ExitStack()
    try:
        portal = stack.enter_context(start_blocking_portal())
        stderr = stack.enter_context(open(os.devnull, 'w'))
        streams = stack.enter_context(portal.wrap_async_context_manager(stdio_client(parameters, errlog=stderr)))
        session = stack.enter_context(portal.wrap_async_context_manager(ClientSession(*streams)))
        async def initialize():
            with fail_after(30):return await session.initialize()
        portal.call(initialize)
        return dict(stack=stack, portal=portal, session=session, lock=threading.Lock())
    except BaseException:
        stack.close()
        raise


def send(item, method, params):
    request_type, result_type = METHODS[method]
    request = request_type.model_validate(dict(method=method, params=params))
    result = item['portal'].call(item['session'].send_request, request, result_type, 60)
    value = result.model_dump(mode='json', by_alias=True, exclude_none=True)
    if len(json.dumps(value).encode()) > 4 * 1024 * 1024:
        raise ValueError('MCP result exceeds the response budget')
    return value


def configuration(repo):
    target_id, target = code_ssh.selected(repo)
    selected = json.loads((repo.root / '.execution.json').read_text()).get('mcp', []) if target else []
    available = target.get('mcp', {}) if target else {}
    if len(selected) != len(set(selected)) or any(name not in available for name in selected):
        raise ValueError('Selected MCP command is no longer available')
    settings = {name: available[name] for name in selected}
    fingerprint = hashlib.sha256(json.dumps([target_id, target, settings], sort_keys=True).encode()).hexdigest()
    return dict(fingerprint=fingerprint, names=list(settings)), target, settings


class Sessions:
    def __init__(self):
        self.items = {}
        self.lock = threading.RLock()
        self.watching = False

    def current(self, repo, fingerprint):
        config, target, commands = configuration(repo)
        if config['fingerprint'] != fingerprint or not target or (repo.root / '.mode').read_text() != 'build':
            raise ValueError('MCP execution target changed or is not in build mode')
        return target, commands

    def call(self, repo, binding, name, fingerprint, method, params):
        binding = str(UUID(binding))
        request_type, _ = METHODS[method]
        request_type.model_validate(dict(method=method, params=params))
        key = (str(repo.root), binding, name)
        with self.lock:
            if not self.watching:
                self.watching = True
                threading.Thread(target=self.watch, daemon=True).start()
            target, commands = self.current(repo, fingerprint)
            if name not in commands:
                raise ValueError('MCP command not granted')
            item = self.items.get(key)
            if item is None:
                if len(self.items) >= 64:
                    raise ValueError('MCP connection capacity reached')
                parameters = StdioServerParameters(command='ssh', args=code_ssh.arguments(target) + [
                    shlex.join(commands[name]['command'])], env=dict(PATH='/usr/bin:/bin', HOME='/nonexistent', LANG='C.UTF-8'))
                item = dict(connect(parameters), repo=repo, fingerprint=fingerprint, touched=time.monotonic())
                self.items[key] = item
            item['touched'] = time.monotonic()
        with item['lock']:
            self.current(repo, fingerprint)
            value = send(item, method, params)
            self.current(repo, fingerprint)
            return value

    def close(self, root, binding=None):
        with self.lock:
            removed = [self.items.pop(key) for key in list(self.items)
                       if key[0] == str(root) and (binding is None or key[1] == binding)]
        for item in removed:
            item['stack'].close()

    def watch(self):
        while True:
            time.sleep(1)
            with self.lock:
                items = list(self.items.items())
            for key, item in items:
                try:
                    self.current(item['repo'], item['fingerprint'])
                    if time.monotonic() - item['touched'] > 120:
                        raise ValueError('MCP task lease expired')
                except (ValueError, OSError, KeyError, TypeError, AttributeError):
                    self.close(key[0], key[1])
