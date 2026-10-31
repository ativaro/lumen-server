"""Selected read-only MCP observations through the existing credential relay."""

import asyncio
import json
import os
from typing import Literal
from uuid import UUID

import httpx
import httpx2
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Request
from jsonschema import Draft202012Validator
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field, field_validator
from referencing import Registry
from starlette.requests import Request as RelayRequest

from .auth import current_user
from .db import connection
from .project_collections import project
from . import remote_mcp, service_access as broker, vault_mcp
from .vault_mcp_transport import relay, _quiet

router = APIRouter(prefix='/api')


class MCPSource(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['mcp']
    connection_id: UUID
    tool: str = Field(min_length=1, max_length=200)
    arguments: dict = Field(default_factory=dict)

    @field_validator('arguments')
    @classmethod
    def bounded_arguments(cls, value):
        if len(json.dumps(value, allow_nan=False)) > 8000:
            raise ValueError('Die Werkzeugparameter sind zu groß.')
        return value


def authorize(db, user, project_id, identity, expected=None, lock=False):
    remote_mcp.device_access(user)
    selected = project(db, project_id)
    if selected['archived'] or selected['role'] not in ('manager','editor'):
        raise HTTPException(409, 'Das beobachtete Projekt ist archiviert.')
    with connection() as lookup:
        if not lookup.execute('SELECT 1 FROM users WHERE id=%s AND active', (user['id'],)).fetchone():
            raise HTTPException(403, 'Die Anmeldung ist nicht mehr verfügbar.')
    row = db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked' + (' FOR SHARE' if lock else ''),
                     (identity, user['id'])).fetchone()
    if not row or row['data_owner'] != remote_mcp.personal_owner(user):
        raise HTTPException(404, 'Die MCP-Verbindung ist nicht verfügbar.')
    cfg = broker.config(row)
    remote_mcp.checked(row, cfg)
    if str(project_id) not in cfg.get('project_ids', []):
        raise HTTPException(403, 'Diesen Dienst zuerst ausdrücklich für das Projekt freigeben.')
    if expected is not None and row['revision'] != expected:
        raise HTTPException(409, 'Die MCP-Freigabe wurde geändert.')
    return row, cfg


class RelayStream(httpx2.AsyncByteStream):
    def __init__(self, response):
        self.response = response

    async def __aiter__(self):
        if hasattr(self.response, 'body_iterator'):
            async for chunk in self.response.body_iterator:
                yield chunk
        else:
            yield self.response.body

    async def aclose(self):
        try:
            if hasattr(self.response, 'body_iterator'):
                await self.response.body_iterator.aclose()
        finally:
            if hasattr(self.response, 'resources'):
                await self.response.resources.close()


class RelayTransport(httpx2.AsyncBaseTransport):
    def __init__(self, credential):
        self.credential = credential

    async def handle_async_request(self, request):
        body = await request.aread()
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return dict(type='http.request', body=body, more_body=False)
            await asyncio.Event().wait()

        incoming = RelayRequest(dict(type='http', method=request.method, path='/mcp',
                                     query_string=b'', headers=list(request.headers.raw)), receive)
        response = await relay(incoming, self.credential)
        return httpx2.Response(response.status_code, headers=dict(response.headers),
                               stream=RelayStream(response), request=request)


async def observe(user, project_id, identity, selection=None, expected=None, check_only=False):
    def current():
        with connection(user['id']) as db:
            return authorize(db, user, project_id, identity, expected)

    row, cfg = await asyncio.to_thread(current)
    revision = row['revision']
    grant = await asyncio.to_thread(vault_mcp.live, row, cfg) if cfg.get('vault_ref') else None
    if check_only:
        return dict(revision=revision)

    async def check():
        fresh, config = await asyncio.to_thread(current)
        if fresh['revision'] != revision:
            raise HTTPException(409, 'Die MCP-Freigabe wurde geändert.')
        if grant and (await asyncio.to_thread(vault_mcp.live, fresh, config))['nonce'] != grant['nonce']:
            raise HTTPException(409, 'Die Vault-Sitzung wurde ersetzt.')

    if grant:
        credential = dict(url=grant['url'], headers={'Authorization':'Bearer '+grant['token_secret']},
                          secrets=[grant['url'], grant['token_secret']], allow_plaintext=False, grant_id=grant['nonce'])
    else:
        from .mcp_oauth import headers as oauth_headers
        headers = await oauth_headers(identity, user, revision) if cfg.get('oauth') else cfg['headers']
        credential = dict(url=cfg['url'], headers=headers, secrets=[], allow_plaintext=cfg['allow_plaintext'],
                          grant_id='stored:'+str(identity)+':'+str(revision))
    credential.update(task_key='watch:'+str(project_id), check=check)

    async def run():
        async with httpx2.AsyncClient(transport=RelayTransport(credential), trust_env=False, follow_redirects=False, timeout=20) as http:
            async with streamable_http_client('https://lumen-connector.invalid/mcp', http_client=http) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    tools, cursor = [], None
                    for _ in range(4):
                        page = await session.list_tools(params=types.PaginatedRequestParams(cursor=cursor) if cursor else None)
                        tools.extend(t for t in page.tools if t.annotations and t.annotations.read_only_hint is True
                                     and t.annotations.destructive_hint is not True)
                        cursor = page.next_cursor
                        if not cursor:
                            break
                    if cursor or len(tools)>200:
                        raise HTTPException(422, 'Der MCP-Werkzeugkatalog überschreitet das Lesebudget.')
                    if selection is None:
                        return [dict(name=t.name, description=t.description, inputSchema=t.input_schema) for t in tools]
                    tool = next((t for t in tools if t.name == selection.tool), None)
                    if not tool:
                        raise HTTPException(403, 'Nur ausdrücklich lesende MCP-Werkzeuge können beobachtet werden.')
                    try:
                        Draft202012Validator(tool.input_schema, registry=Registry()).validate(selection.arguments)
                    except Exception:
                        raise HTTPException(422, 'Die Parameter passen nicht zum gewählten MCP-Werkzeug.') from None
                    result = await session.call_tool(tool.name, selection.arguments)
                    if not isinstance(result, types.CallToolResult) or result.is_error:
                        raise HTTPException(502, 'Der Dienst konnte den beobachteten Zustand nicht lesen.')
                    parts = [c.text for c in result.content if isinstance(c, types.TextContent)]
                    if result.structured_content is not None:
                        parts.append(json.dumps(result.structured_content, ensure_ascii=False, sort_keys=True))
                    text = '\n\n'.join(parts)
                    if not text.strip():
                        raise HTTPException(422, 'Das MCP-Werkzeug lieferte keinen lesbaren Inhalt.')
                    if len(text)>30000:
                        raise HTTPException(422, 'Das MCP-Ergebnis überschreitet das Lesebudget.')
                    await check()
                    return dict(revision=revision, text=text, title=row['title']+' · '+tool.name)
    try:
        async with asyncio.timeout(30):
            return await _quiet(run())
    except HTTPException:
        raise
    except Exception as error:
        pending = [error]
        while pending:
            cause = pending.pop()
            if isinstance(cause, HTTPException):
                raise cause from None
            pending.extend(getattr(cause, 'exceptions', ()))
        raise HTTPException(502, 'Die ausgewählte MCP-Quelle konnte nicht vollständig gelesen werden.') from None


@router.get('/projects/{project_id}/watch/mcp/{identity}/tools')
async def tools(project_id: UUID, identity: UUID, user=Depends(current_user)):
    remote_mcp.device_access(user)
    if user.get('device_id'):
        from .devices import require
        require(user, 'projects')
    return await observe(user, project_id, identity)


@router.post('/internal/project-watch-mcp')
async def internal(request: Request):
    try:
        auth = request.headers.get('authorization', '')
        if not auth.startswith('Bearer ') or len(auth)>24000:
            raise ValueError()
        value = json.loads(broker.service_cipher().decrypt(auth[7:].encode(), ttl=60))
        if set(value) != {'purpose','user_id','project_id','selection','revision'} or value['purpose'] not in ('project-watch-mcp','project-watch-mcp-check'):
            raise ValueError()
        user = dict(id=UUID(value['user_id']))
        selection = MCPSource.model_validate(value['selection'])
        project_id = UUID(value['project_id'])
        revision = int(value['revision'])
    except (ValueError, TypeError, InvalidToken):
        raise HTTPException(403, 'Ungültiger Beobachtungsauftrag.') from None
    return await observe(user, project_id, selection.connection_id, selection, revision,
                         value['purpose']=='project-watch-mcp-check')


def read(user, project_id, selection, revision, check_only=False):
    value = dict(purpose='project-watch-mcp-check' if check_only else 'project-watch-mcp', user_id=str(user['id']), project_id=str(project_id),
                 selection=selection.model_dump(mode='json'), revision=revision)
    token = broker.service_cipher().encrypt(json.dumps(value).encode()).decode()
    base = vault_mcp.connector_url(selection.connection_id).split('/api/internal/vault-mcp/', 1)[0]
    try:
        response = httpx.post(base+'/api/internal/project-watch-mcp', headers={
            'Authorization':'Bearer '+token, 'Origin':os.environ.get('LUMEN_ORIGIN','https://localhost:18443')},
                              timeout=35, trust_env=False, follow_redirects=False)
        if response.status_code>=400:
            status = response.status_code if response.status_code in (400,403,404,409,413,422) else 503
            raise HTTPException(status, 'Die ausgewählte MCP-Quelle ist nicht verfügbar oder nicht mehr freigegeben.')
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, 'Die ausgewählte MCP-Quelle ist vorübergehend nicht erreichbar.') from None
