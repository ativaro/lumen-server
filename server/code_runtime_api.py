"""Authenticated project operations; the runtime never receives a user session."""
from typing import Literal
from uuid import UUID
from contextlib import ExitStack
import os
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict
from .auth import current_user
from .code_project_access import authorized, current_reader
from .code_runtime_client import endpoint, request as runtime

router = APIRouter(prefix='/api/code-library')


class Create(BaseModel):
    model_config = ConfigDict(extra='forbid')
    entry_revision: int
    remote: str | None = None


class Open(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['plan', 'build'] = 'build'


@router.post('/{identity}/runtime/create')
def create(identity: UUID, body: Create, user=Depends(current_user)):
    with authorized(identity, user, revision=body.entry_revision):
        return runtime(user['id'], identity, 'POST', 'create', {'remote': body.remote})


@router.post('/{identity}/runtime/open')
def open_project(identity: UUID, body: Open, user=Depends(current_user)):
    with authorized(identity, user):
        return runtime(user['id'], identity, 'POST', 'open', {'configuration': {
            'permission': {'*': 'allow', 'external_directory': 'deny', 'lumen_*': 'ask'}},
            'mode': body.mode, 'passive': True})


@router.api_route('/{identity}/runtime/{path:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
async def project_proxy(identity: UUID, path: str, request: Request, user=Depends(current_user)):
    root = path.split('/')[0]
    if root not in ('tree', 'file', 'status', 'diff', 'apply', 'engine', 'jobs'):
        raise HTTPException(404, 'Projektfunktion nicht gefunden.')
    # A model turn always comes from the durable producer and worker, never this proxy.
    if root == 'engine' and request.method != 'GET':
        pieces = path.split('/')
        permitted = path == 'engine/session' and request.method == 'POST'
        permitted |= len(pieces) == 4 and pieces[1] in ('permission', 'question') and pieces[-1] in ('reply', 'reject')
        permitted |= len(pieces) == 4 and pieces[1] == 'session' and pieces[-1] == 'abort'
        if not permitted:
            raise HTTPException(403, 'Diese Änderung gehört zum bestätigten Code-Auftrag.')
    token = os.environ.get('LUMEN_CODE_RUNTIME_TOKEN', '')
    if len(token) < 32:
        raise HTTPException(503, 'Die OpenCode-Projektlaufzeit ist noch nicht eingerichtet.')
    headers = {'Authorization': 'Bearer ' + token}
    for key in ('content-type', 'content-length', 'if-match', 'x-executable'):
        if key in request.headers:
            headers[key] = request.headers[key]
    http = httpx.AsyncClient(base_url='http://127.0.0.1:8033', timeout=None)
    authority = ExitStack()
    try:
        db, _ = authority.enter_context(authorized(identity, user))
        upstream = await http.send(http.build_request(request.method,
            endpoint(user['id'], identity, path) + ('?' + request.url.query if request.url.query else ''),
            headers=headers, content=request.stream()), stream=True)
        response_headers = {key: upstream.headers[key] for key in ('content-type', 'content-length', 'etag', 'link') if key in upstream.headers}
        response_headers['Cache-Control'] = 'no-store'
    except BaseException:
        authority.close()
        await http.aclose()
        raise

    async def output():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
            current_reader(db, user, result=True)
        finally:
            await upstream.aclose()
            await http.aclose()
            authority.close()
    return StreamingResponse(output(), status_code=upstream.status_code, headers=response_headers)
