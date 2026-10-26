"""Whole applications are served exclusively to the separately authenticated native preview."""
from .code_runtime_auth import token as runtime_token
import asyncio
from urllib.parse import quote
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from websockets.asyncio.client import connect
from .devices import device_user, token_user
from .code_project_access import authorized
from .code_runtime_api import project_proxy
from .code_runtime_client import endpoint

router = APIRouter(prefix='/bridge/code-library')


@router.api_route('/{identity}/preview/{path:path}', methods=['GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'])
async def preview(identity: UUID, path: str, request: Request, user=Depends(device_user)):
    if 'lumen_session' in request.cookies:
        raise HTTPException(403, 'Die Vorschau benötigt einen eigenen Browserbereich.')
    return await project_proxy(identity, 'preview/' + quote(path, safe='/'), request, user)


@router.websocket('/{identity}/preview/{path:path}')
async def live_preview(socket: WebSocket, identity: UUID, path: str):
    scheme, _, token = socket.headers.get('authorization', '').partition(' ')
    if scheme.lower() != 'bearer' or socket.cookies.get('lumen_session'):
        await socket.close(code=1008)
        return
    protocols = [p.strip() for p in socket.headers.get('sec-websocket-protocol', '').split(',') if p.strip()]

    def check():
        user = token_user(token)
        with authorized(identity, user, kinds=('code','app')):
            pass
        return user

    try:
        user = await asyncio.to_thread(check)
        target = 'ws://127.0.0.1:8033' + endpoint(user['id'], identity, 'preview/' + quote(path, safe='/'))
        if socket.url.query:
            target += '?' + socket.url.query
        headers = {'Authorization': 'Bearer ' + runtime_token(),
                   'X-Lumen-Preview-Host': socket.headers.get('x-lumen-preview-host', '')}
        if socket.headers.get('x-lumen-app-cookie'):
            headers['Cookie'] = socket.headers['x-lumen-app-cookie']
        async with connect(target, additional_headers=headers, subprotocols=protocols or None,
                           origin=socket.headers.get('origin'), max_size=None, proxy=None) as upstream:
            await socket.accept(subprotocol=upstream.subprotocol)
            async def incoming():
                while True:
                    message = await socket.receive()
                    if message['type'] == 'websocket.disconnect':
                        return
                    await upstream.send(message.get('text') if message.get('text') is not None else message['bytes'])
            async def outgoing():
                async for message in upstream:
                    await (socket.send_text(message) if isinstance(message, str) else socket.send_bytes(message))
            async def authority():
                while True:
                    await asyncio.sleep(1)
                    await asyncio.to_thread(check)
            tasks = [asyncio.create_task(fn()) for fn in (incoming, outgoing, authority)]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (HTTPException, WebSocketDisconnect, OSError):
        pass
    finally:
        if socket.client_state.name != 'DISCONNECTED':
            await socket.close(code=1000)
