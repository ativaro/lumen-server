"""Interactive MCP OAuth through the installed SDK; no credentials reach the model."""
import asyncio
import json
import logging
import os
import secrets
import ssl
import time
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken, OAuthMetadata, ProtectedResourceMetadata

from .auth import current_user
from .db import connection
from . import remote_mcp, service_access as broker
from .vault_mcp_transport import _quiet, _PrivateLogs, _target

router = APIRouter(prefix='/api/services/mcp')
flows = {}
locks = {}
for name in ('httpx2', 'httpcore2', 'mcp.client.auth.oauth2'):
    logging.getLogger(name).addFilter(_PrivateLogs())


def record(identity, user, revision=None, session=None):
    remote_mcp.device_access(user)
    with connection() as db:
        if session and not db.execute('''SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id
            LEFT JOIN devices d ON d.id=s.device_id WHERE s.user_id=%s AND s.csrf=%s
            AND s.expires>now() AND u.active AND (s.device_id IS NULL OR NOT d.revoked)''',
            (user['id'],session)).fetchone():
            raise HTTPException(401,'Die Anmeldungssitzung ist beendet.')
        row = db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked',
                         (identity,user['id'])).fetchone()
    if not row or row['data_owner'] != remote_mcp.personal_owner(user):
        raise HTTPException(404,'MCP-Verbindung nicht gefunden.')
    cfg = broker.config(row)
    remote_mcp.checked(row,cfg)
    if not cfg.get('oauth') or cfg.get('vault_ref') or revision is not None and row['revision'] != revision:
        raise HTTPException(409,'Die MCP-Anmeldung wurde geändert.')
    return row,cfg


class Storage:
    def __init__(self, identity, user, revision, session=None):
        self.identity,self.user,self.revision,self.session = identity,user,revision,session

    def read(self):
        return record(self.identity,self.user,self.revision,self.session)[1].get('oauth_data',{})

    def write(self, values):
        with connection() as db:
            if self.session and not db.execute('''SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.user_id=%s AND s.csrf=%s AND s.expires>now() AND u.active FOR SHARE OF s,u''',
                (self.user['id'],self.session)).fetchone():
                raise HTTPException(401,'Die Anmeldungssitzung ist beendet.')
            row=db.execute('SELECT * FROM service_access WHERE id=%s AND user_id=%s AND NOT revoked FOR UPDATE',
                           (self.identity,self.user['id'])).fetchone()
            if not row or row['revision']!=self.revision:
                raise HTTPException(409,'Die MCP-Anmeldung wurde geändert.')
            cfg=broker.config(row)
            cfg.setdefault('oauth_data',{}).update(values)
            db.execute('UPDATE service_access SET config_cipher=%s WHERE id=%s',
                       (broker.service_cipher().encrypt(json.dumps(cfg).encode()).decode(),self.identity))

    async def get_tokens(self):
        data=await asyncio.to_thread(self.read)
        if not data.get('tokens'):return None
        value={**data['tokens']}
        if data.get('expires_at') is not None:value['expires_in']=max(0,int(data['expires_at']-time.time()))
        return OAuthToken.model_validate(value)

    async def set_tokens(self, value):
        await asyncio.to_thread(self.write,dict(tokens=value.model_dump(mode='json'),
            expires_at=time.time()+value.expires_in if value.expires_in is not None else None))

    async def get_client_info(self):
        data=await asyncio.to_thread(self.read)
        return OAuthClientInformationFull.model_validate(data['client']) if data.get('client') else None

    async def set_client_info(self, value):
        await asyncio.to_thread(self.write,dict(client=value.model_dump(mode='json')))


class SavedOAuth(OAuthClientProvider):
    async def _initialize(self):
        await super()._initialize()
        # SDK 2.3 loads tokens without restoring expiry or discovered refresh endpoints.
        data=await asyncio.to_thread(self.context.storage.read)
        if self.context.current_tokens:self.context.update_token_expiry(self.context.current_tokens)
        if data.get('metadata'):self.context.oauth_metadata=OAuthMetadata.model_validate(data['metadata'])
        if data.get('resource'):self.context.protected_resource_metadata=ProtectedResourceMetadata.model_validate(data['resource'])
        self.context.auth_server_url=data.get('auth_server_url')


class LimitedStream(httpx2.AsyncByteStream):
    def __init__(self, stream):self.stream=stream
    async def __aiter__(self):
        size=0
        async for chunk in self.stream:
            size+=len(chunk)
            if size>1024*1024:raise ValueError('OAuth response budget exceeded')
            yield chunk
    async def aclose(self):await self.stream.aclose()


class Transport(httpx2.AsyncBaseTransport):
    def __init__(self, check):
        self.check=check
        self.http=httpx2.AsyncHTTPTransport(verify=ssl.create_default_context(),retries=0,trust_env=False)
    async def handle_async_request(self, request):
        await asyncio.to_thread(self.check)
        url,host,hostname,_=await asyncio.to_thread(_target,dict(url=str(request.url),allow_plaintext=False))
        headers={**dict(request.headers),'host':host,'accept-encoding':'identity'}
        async def body():
            async for chunk in request.stream:yield chunk
        pinned=httpx2.Request(request.method,str(url),headers=headers,content=body(),
                              extensions={**request.extensions,'sni_hostname':hostname})
        response=await self.http.handle_async_request(pinned)
        try:
            if response.headers.get('content-encoding','identity')!='identity':
                raise ValueError('Compressed OAuth response refused')
            await asyncio.to_thread(self.check)
        except BaseException:
            await response.aclose()
            raise
        return httpx2.Response(response.status_code,headers=response.headers,stream=LimitedStream(response.stream),
                               extensions=response.extensions,request=request)
    async def aclose(self):await self.http.aclose()


def callback_url():
    return os.environ.get('LUMEN_ORIGIN','https://localhost:18443').rstrip('/')+'/api/services/mcp/oauth/callback'


async def probe(identity,user,revision,session=None,flow=None):
    def check():return record(identity,user,revision,session)
    _,cfg=await asyncio.to_thread(check)
    store=Storage(identity,user,revision,session)
    async def redirect(url):
        # Discovered authorization endpoints have the same operator-controlled network boundary.
        await asyncio.to_thread(_target,dict(url=url,allow_plaintext=False))
        if flow is None:raise HTTPException(409,'Bitte diese MCP-Verbindung erneut anmelden.')
        flow.update(url=url,state=parse_qs(urlsplit(url).query)['state'][0],status='waiting')
    async def callback():
        while time.monotonic()<flow['deadline']:
            await asyncio.to_thread(check)
            if flow.get('reply'):return AuthorizationCodeResult(**flow['reply'])
            await asyncio.sleep(.25)
        raise HTTPException(410,'Die MCP-Anmeldung ist abgelaufen.')
    auth=SavedOAuth(cfg['url'],OAuthClientMetadata(client_name='Lumen',
        redirect_uris=[callback_url()],token_endpoint_auth_method='none'),store,
        redirect_handler=redirect,callback_handler=callback if flow is not None else None)
    async with httpx2.AsyncClient(auth=auth,transport=Transport(check),trust_env=False,
                                  follow_redirects=False,timeout=20) as client:
        async with streamable_http_client(cfg['url'],http_client=client) as streams:
            async with ClientSession(*streams) as client_session:
                await client_session.initialize()
        if not (await store.get_tokens()):raise ValueError('No OAuth token issued')
        await asyncio.to_thread(store.write,dict(
            metadata=auth.context.oauth_metadata.model_dump(mode='json') if auth.context.oauth_metadata else None,
            resource=auth.context.protected_resource_metadata.model_dump(mode='json') if auth.context.protected_resource_metadata else None,
            auth_server_url=auth.context.auth_server_url))
    await asyncio.to_thread(check)


async def headers(identity,user,revision):
    async with locks.setdefault(str(identity),asyncio.Lock()):
        store=Storage(identity,user,revision)
        data=await asyncio.to_thread(store.read)
        if not data.get('tokens'):raise HTTPException(409,'Bitte die MCP-Verbindung unter Dienstverbindungen anmelden.')
        if data.get('expires_at') is not None and data['expires_at']<=time.time()+30:
            await _quiet(probe(identity,user,revision))
            data=await asyncio.to_thread(store.read)
        return {'Authorization':'Bearer '+data['tokens']['access_token']}


async def run(identity,user,revision,flow):
    try:
        async with locks.setdefault(str(identity),asyncio.Lock()):
            await asyncio.wait_for(_quiet(probe(identity,user,revision,user['csrf'],flow)),600)
        flow.update(status='ready',url=None)
    except asyncio.CancelledError:
        flow.update(status='cancelled',url=None)
    except Exception as error:
        import traceback
        while isinstance(error,BaseExceptionGroup):
            error=error.exceptions[0]
        frame=traceback.extract_tb(error.__traceback__)[-1]
        logging.getLogger(__name__).warning('mcp.oauth.failed: %s %s:%d',type(error).__name__,frame.name,frame.lineno)
        flow.update(status='failed',url=None)


@router.post('/{identity}/oauth')
async def start(identity:UUID,user=Depends(current_user)):
    row,_=record(identity,user,session=user['csrf'])
    if user.get('device_id'):
        raise HTTPException(403,'Diese Anmeldung bitte in den Servereinstellungen im Browser starten.')
    key=str(identity)
    for old in list(flows):
        if flows[old]['deadline']<time.monotonic():
            flows.pop(old)['task'].cancel()
    previous=flows.get(key)
    if previous and not previous['task'].done():previous['task'].cancel()
    if len(flows)>=20 and key not in flows:raise HTTPException(429,'Zu viele laufende Anmeldungen.')
    flow=dict(user=user['id'],session=user['csrf'],revision=row['revision'],deadline=time.monotonic()+600,status='starting',url=None)
    flows[key]=flow
    flow['task']=asyncio.create_task(run(identity,dict(user),row['revision'],flow))
    return {'status':'starting'}


@router.get('/{identity}/oauth')
def status(identity:UUID,user=Depends(current_user)):
    record(identity,user,session=user['csrf'])
    flow=flows.get(str(identity))
    if not flow or flow['user']!=user['id'] or flow['session']!=user['csrf']:
        return dict(status='idle',url=None)
    return dict(status=flow['status'] if flow['deadline']>time.monotonic() else 'expired',url=flow['url'])


@router.get('/oauth/callback')
def callback(request:Request):
    values=request.query_params
    request.scope['query_string']=b''
    if any(len(values.getlist(name))!=1 for name in ('state','code')):
        raise HTTPException(400,'Ungültige MCP-Anmeldeantwort.')
    flow=next((f for f in flows.values() if f.get('state') and secrets.compare_digest(f['state'],values['state'])),None)
    if not flow or flow.get('reply') or flow['deadline']<=time.monotonic() or flow['status']!='waiting':
        raise HTTPException(410,'Diese MCP-Anmeldung ist nicht mehr verfügbar.')
    if request.cookies.get('lumen_session'):
        user=current_user(request)
        if user['id']!=flow['user'] or user['csrf']!=flow['session']:
            raise HTTPException(403,'Diese Anmeldung gehört zu einer anderen Sitzung.')
    identity=next(key for key,value in flows.items() if value is flow)
    record(identity,{'id':flow['user']},revision=flow['revision'],session=flow['session'])
    if len(values['code'])>4096:raise HTTPException(400,'Ungültige MCP-Anmeldeantwort.')
    flow['reply']=dict(code=values['code'],state=values['state'],iss=values.get('iss'))
    return HTMLResponse('<!doctype html><html lang="de"><title>Lumen Anmeldung</title>'
        '<p>Die Anmeldung wird geprüft. Du kannst dieses Fenster schließen.</p>'
        '<a href="/?app=settings&amp;section=connections">Zurück zu Lumen</a></html>',
        headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
                 'Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'"})
