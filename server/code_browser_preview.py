"""Short-lived private browser previews on a separate, operator-configured origin."""
import asyncio
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from urllib.parse import quote,urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter,Depends,HTTPException,Request
from fastapi.responses import JSONResponse,RedirectResponse,StreamingResponse
from pydantic import BaseModel,ConfigDict

from .auth import current_user
from .code_project_access import authorized
from .code_runtime_client import endpoint
from .code_runtime_auth import token as runtime_token
from .service_access import service_cipher

router=APIRouter(prefix='/api/code-library')
COOKIE='__Host-lumen_preview'
tickets={}
ticket_lock=threading.Lock()


def origin():
    value=os.environ.get('LUMEN_CODE_PREVIEW_ORIGIN','').rstrip('/')
    parsed=urlsplit(value)
    main=urlsplit(os.environ.get('LUMEN_ORIGIN',''))
    if (parsed.scheme!='https' or not parsed.hostname or parsed.hostname==main.hostname
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise HTTPException(409,'Für die Browser-Vorschau muss die Serververwaltung eine eigene HTTPS-Adresse einrichten.')
    return value


def matches(request):
    try:
        base=urlsplit(origin())
        host=request.url.hostname or ''
        prefix=host.removesuffix('.'+base.hostname)
        return (host==prefix+'.'+base.hostname and len(prefix)==32 and all(c in '0123456789abcdef' for c in prefix)
                and request.url.port==base.port)
    except HTTPException:return False


class Preview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    server:bool=False


@router.post('/{identity}/runtime/preview')
def issue(identity:UUID,body:Preview,user=Depends(current_user)):
    address=origin()
    with authorized(identity,user,kinds=('code','app')):
        if not user.get('csrf'):raise HTTPException(403,'Die Vorschau benötigt eine aktuelle App-Sitzung.')
        actor={key:user[key] for key in ('id','csrf','device_id','device_kind','capabilities','desktop_app') if key in user}
        parsed=urlsplit(address)
        address='https://'+secrets.token_hex(16)+'.'+parsed.netloc
        value=dict(user=actor,entry=str(identity),server=body.server,expires=time.time()+900,origin=address,base=origin())
        token=service_cipher().encrypt(json.dumps(value,default=str).encode()).decode()
    with ticket_lock:
        for key in list(tickets):
            if tickets[key][1]<time.monotonic():tickets.pop(key)
        if len(tickets)>=128:raise HTTPException(429,'Zu viele offene Vorschau-Anfragen.')
        ticket=secrets.token_urlsafe(32)
        tickets[ticket]=(token,time.monotonic()+60)
    return dict(url=address+'/_lumen/open/'+ticket,expires=value['expires'])


def grant(token,expected):
    try:
        value=json.loads(service_cipher().decrypt(token.encode(),ttl=900))
        if value['expires']<=time.time() or value['base']!=origin() or value['origin']!=expected:raise ValueError()
        with authorized(UUID(value['entry']),value['user'],kinds=('code','app'),lock=False):pass
        return value
    except Exception:
        raise HTTPException(403,'Diese Vorschau ist abgelaufen oder nicht mehr freigegeben. Öffne sie erneut in Lumen Code.') from None


def cookies(raw):
    values=SimpleCookie()
    try:values.load(raw)
    except Exception:return ''
    return '; '.join(part.OutputString() for key,part in values.items() if key not in (COOKIE,'lumen_session'))


async def handle(request:Request):
    try:
        expected='https://'+request.url.netloc
        if request.url.path.startswith('/_lumen/open/'):
            ticket=request.url.path.removeprefix('/_lumen/open/')
            request.scope['path']='/'  # Do not retain the one-time launch URL in access logs.
            with ticket_lock:
                candidate=tickets.pop(ticket,None)
            if candidate is None or candidate[1]<time.monotonic():
                raise HTTPException(410,'Diese Vorschau-Anfrage ist abgelaufen. Öffne sie erneut in Lumen Code.')
            token=candidate[0]
            value=await asyncio.to_thread(grant,token,expected)
            response=RedirectResponse('/',status_code=303)
            response.set_cookie(COOKIE,token,max_age=max(1,int(value['expires']-time.time())),
                                httponly=True,secure=True,samesite='strict',path='/')
            response.headers.update({'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
            return response
        value=await asyncio.to_thread(grant,request.cookies.get(COOKIE,''),expected)
        if request.method not in ('GET','HEAD','OPTIONS') and request.headers.get('origin')!=expected:
            raise HTTPException(403,'Ungültiger Vorschau-Ursprung.')
        prefix='preview-live/' if value['server'] else 'preview/'
        path=endpoint(value['user']['id'],value['entry'],prefix+quote(request.url.path.lstrip('/'),safe='/'))
        if request.url.query:path+='?'+request.url.query
        headers={'Authorization':'Bearer '+runtime_token(),'X-Lumen-Preview-Host':request.url.netloc}
        for key in ('accept','accept-language','content-type','range','if-none-match','if-modified-since','origin'):
            if key in request.headers:headers[key]=request.headers[key]
        if request.headers.get('cookie'):headers['Cookie']=cookies(request.headers['cookie'])
        async def incoming():
            size=0
            async for chunk in request.stream():
                size+=len(chunk)
                if size>32*1024*1024:raise HTTPException(413,'Vorschau-Anfrage zu groß.')
                await asyncio.to_thread(grant,request.cookies.get(COOKIE,''),expected)
                yield chunk
        client=httpx.AsyncClient(base_url='http://127.0.0.1:8033',timeout=30,trust_env=False)
        try:
            upstream=await client.send(client.build_request(request.method,path,headers=headers,
                content=incoming() if request.method not in ('GET','HEAD') else None),stream=True)
            await asyncio.to_thread(grant,request.cookies.get(COOKIE,''),expected)
        except BaseException:
            await client.aclose();raise
        response_headers={key:upstream.headers[key] for key in
            ('content-type','content-length','content-range','accept-ranges','etag','location') if key in upstream.headers}
        if response_headers.get('location','').startswith(('http:','https:','//')):
            if not response_headers['location'].startswith(expected+'/'):response_headers.pop('location')
        response_headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer',
            'Content-Security-Policy':"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; frame-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"})
        async def outgoing():
            checked=0
            try:
                async for chunk in upstream.aiter_raw():
                    if time.monotonic()-checked>=1:
                        await asyncio.to_thread(grant,request.cookies.get(COOKIE,''),expected);checked=time.monotonic()
                    yield chunk
            finally:
                await upstream.aclose();await client.aclose()
        response=StreamingResponse(outgoing(),status_code=upstream.status_code,headers=response_headers)
        for raw in upstream.headers.get_list('set-cookie'):
            jar=SimpleCookie()
            try:jar.load(raw)
            except Exception:continue
            for key,part in jar.items():
                if key in (COOKIE,'lumen_session'):continue
                part['domain']='';part['secure']=True;part['samesite']='Strict'
                response.headers.append('set-cookie',part.OutputString())
        return response
    except HTTPException as error:
        return JSONResponse({'detail':error.detail},status_code=error.status_code)
    except httpx.HTTPError:
        return JSONResponse({'detail':'Die Vorschau ist nicht erreichbar. Prüfe den gestarteten Projektserver.'},status_code=503)
