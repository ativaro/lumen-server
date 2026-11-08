"""Opaque worker-to-native MCP forwarding; remote credentials and protocol state stay in Rust."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import httpx
from anyio import CancelScope
from fastapi import HTTPException
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response, StreamingResponse

from .service_access import service_cipher


def base_url():
    base = os.getenv('LUMEN_VAULT_CONNECTOR_URL', 'http://127.0.0.1:8090').rstrip('/')
    parsed = urlsplit(base)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password
            or parsed.path or parsed.query or parsed.fragment):
        raise RuntimeError('Ungültige interne Connector-Adresse.')
    return base


def connector_url(identity, kind='vault-mcp'):
    if kind not in ('vault-mcp', 'remote-mcp'):
        raise ValueError('Invalid MCP connector kind')
    return base_url()+'/api/internal/'+kind+'/'+str(identity)


def ticket(task, ref, kind='vault-mcp'):
    if kind not in ('vault-mcp', 'remote-mcp'):
        raise ValueError('Invalid MCP connector kind')
    value = dict(purpose=kind, user_id=str(task['actor_id']), task_id=str(task['id']),
                 generation=task['generation'], connection_id=str(ref['id']), revision=ref['revision'])
    return service_cipher().encrypt(json.dumps(value).encode()).decode()


def require(task, ref, kind):
    try:
        response = httpx.head(connector_url(ref['id'], kind),
                              headers={'Authorization': 'Bearer '+ticket(task, ref, kind)},
                              timeout=3, trust_env=False, follow_redirects=False)
    except httpx.HTTPError:
        raise HTTPException(503, 'Die MCP-Freigabe ist vorübergehend nicht prüfbar.') from None
    if response.status_code != 204:
        status = response.status_code if response.status_code in (403, 404, 409) else 503
        raise HTTPException(status, 'Die MCP-Freigabe ist nicht mehr gültig.')
    return response


def grant_status(task, ref):
    try:
        response = httpx.head(connector_url(ref['id']), headers={'Authorization': 'Bearer '+ticket(task, ref)},
                              timeout=3, trust_env=False, follow_redirects=False)
        return response.headers.get('X-Lumen-Grant-Expires') if response.status_code == 204 else None
    except httpx.HTTPError:
        return None


def ready(task, ref):
    return bool(grant_status(task, ref))


async def forward(request, task, ref, validate, kind):
    await run_in_threadpool(validate)
    raw = bytearray()
    try:
        async with asyncio.timeout(10):
            async for part in request.stream():
                raw.extend(part)
                if len(raw) > 1048576:
                    raise HTTPException(413, 'MCP-Anfrage zu groß.')
    except TimeoutError:
        raise HTTPException(408, 'MCP-Anfrage nicht rechtzeitig empfangen.') from None
    headers = {k: v for k, v in request.headers.items() if k.lower() in (
        'content-type', 'accept', 'mcp-session-id', 'mcp-protocol-version', 'last-event-id', 'mcp-method', 'mcp-name')}
    headers['Authorization'] = 'Bearer '+ticket(task, ref, kind)
    client = httpx.AsyncClient(timeout=httpx.Timeout(125, connect=3), trust_env=False, follow_redirects=False)
    try:
        response = await client.send(client.build_request(request.method, connector_url(ref['id'], kind),
                                                         headers=headers, content=bytes(raw)), stream=True)
    except BaseException as error:
        with CancelScope(shield=True):
            await client.aclose()
        if isinstance(error, httpx.HTTPError):
            return Response('Die MCP-Verbindung ist nicht erreichbar.', status_code=502)
        raise

    async def close():
        with CancelScope(shield=True):
            try:
                await response.aclose()
            finally:
                await client.aclose()

    async def stream():
        try:
            async for chunk in response.aiter_bytes():
                await run_in_threadpool(validate)
                yield chunk
        finally:
            await close()

    safe = {k: v for k, v in response.headers.items() if k.lower() in (
        'content-type', 'mcp-session-id', 'mcp-protocol-version')}
    return StreamingResponse(stream(), status_code=response.status_code, headers=safe, background=BackgroundTask(close))
