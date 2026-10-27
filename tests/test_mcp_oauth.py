"""Real SDK OAuth negotiation with a synthetic provider and protected transport."""
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs,urlsplit
from uuid import uuid4
from contextlib import contextmanager
from anyio.from_thread import start_blocking_portal

import httpx2
import pytest
from fastapi import HTTPException
from server import mcp_oauth as oauth, remote_mcp, service_access as broker
from server.db import connection
from test_auth import account
from test_native_tools import running


@pytest.fixture(autouse=True)
def isolated(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS','https://remote.test')
    monkeypatch.setattr(broker,'resolve',lambda origin:'192.168.120.30')
    oauth.flows.clear();oauth.locks.clear()



@contextmanager
def active(client):
    with start_blocking_portal() as portal:
        client.portal=portal
        try:yield
        finally:client.portal=None


class Provider:
    def __init__(self,monkeypatch=None):
        self.requests=[];self.challenge='';self.tokens=0
        if monkeypatch:monkeypatch.setattr(oauth.httpx2,'AsyncHTTPTransport',lambda **kwargs:httpx2.MockTransport(self.send))
    async def send(self,request):
        self.requests.append(request)
        assert request.url.host=='192.168.120.30'
        assert request.headers['host']=='remote.test'
        assert request.extensions['sni_hostname']=='remote.test'
        assert 'cookie' not in request.headers
        path=request.url.path
        if path=='/.well-known/oauth-protected-resource':
            return httpx2.Response(200,json=dict(resource='https://remote.test/mcp',authorization_servers=['https://remote.test']))
        if path=='/.well-known/oauth-authorization-server':
            return httpx2.Response(200,json=dict(issuer='https://remote.test',authorization_endpoint='https://remote.test/authorize',
                token_endpoint='https://remote.test/token',registration_endpoint='https://remote.test/register',
                response_types_supported=['code'],grant_types_supported=['authorization_code','refresh_token'],
                token_endpoint_auth_methods_supported=['none'],code_challenge_methods_supported=['S256']))
        if path=='/register':
            value=json.loads(request.content)
            assert value['redirect_uris']==[oauth.callback_url()]
            return httpx2.Response(201,json={**value,'client_id':'synthetic-client'})
        if path=='/token':
            values=parse_qs(request.content.decode())
            if values['grant_type']==['authorization_code']:
                challenge=base64.urlsafe_b64encode(hashlib.sha256(values['code_verifier'][0].encode()).digest()).decode().rstrip('=')
                assert challenge==self.challenge and values['code']==['synthetic-code']
            else:assert values['grant_type']==['refresh_token'] and values['refresh_token']==['synthetic-refresh']
            self.tokens+=1
            return httpx2.Response(200,json=dict(access_token='synthetic-access-'+str(self.tokens),token_type='Bearer',
                                                refresh_token='synthetic-refresh',expires_in=3600))
        assert path=='/mcp'
        if request.headers.get('authorization')!='Bearer synthetic-access-'+str(self.tokens) or not self.tokens:
            return httpx2.Response(401,headers={'WWW-Authenticate':'Bearer resource_metadata="https://remote.test/.well-known/oauth-protected-resource"'})
        if request.method=='GET':return httpx2.Response(405)
        value=json.loads(request.content)
        if value['method']=='notifications/initialized':return httpx2.Response(202)
        assert value['method']=='initialize'
        return httpx2.Response(200,json=dict(jsonrpc='2.0',id=value['id'],result=dict(protocolVersion='2025-11-25',
            capabilities={},serverInfo=dict(name='Synthetic OAuth MCP',version='1'))))


def setup(url='https://remote.test/mcp'):
    client,user=account();identity=str(uuid4())
    response=client.post('/api/services/mcp',json=dict(id=identity,title='Synthetic OAuth',url=url,
        oauth=True,allow_tools=True))
    response.raise_for_status()
    return client,user,identity


def wait(client,identity,status):
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        value=client.get('/api/services/mcp/'+identity+'/oauth').json()
        if value.get('status')==status:return value
        if value.get('status')=='failed':pytest.fail('Synthetic OAuth failed')
        time.sleep(.02)
    pytest.fail('Timed out waiting for '+status)


def test_oauth_pkce_callback_storage_refresh_and_task_configuration(monkeypatch):
    provider=Provider(monkeypatch);client,user,identity=setup()
    with active(client):
        task=running(client,user)
        assert not remote_mcp.configuration(task)['entries']
        client.post('/api/services/mcp/'+identity+'/oauth').raise_for_status()
        flow=wait(client,identity,'waiting')
        params=parse_qs(urlsplit(flow['url']).query)
        provider.challenge=params['code_challenge'][0]
        assert params['code_challenge_method']==['S256']
        assert client.get('/api/services/mcp/oauth/callback',params=dict(code='synthetic-code',state='wrong')).status_code==410
        other,_=account()
        assert other.get('/api/services/mcp/oauth/callback',params=dict(code='synthetic-code',state=params['state'][0])).status_code==403
        callback=dict(code='synthetic-code',state=params['state'][0],iss='https://remote.test')
        client.get('/api/services/mcp/oauth/callback',params=callback).raise_for_status()
        wait(client,identity,'ready')
        assert client.get('/api/services/mcp/oauth/callback',params=callback).status_code==410
        visible=client.get('/api/services/mcp').json()
        assert visible[0]['oauth_ready']
        assert 'synthetic-access' not in json.dumps(visible)
        config=remote_mcp.configuration(task)
        assert next(iter(config['entries'].values()))['url']=='remote-mcp:'+identity
        with connection(user['id']) as db:
            row=db.execute('SELECT * FROM service_access WHERE id=%s',(identity,)).fetchone()
        assert 'synthetic-access' not in row['config_cipher']
        store=oauth.Storage(identity,user,1)
        store.write(dict(expires_at=time.time()-1))
        import asyncio
        assert asyncio.run(oauth.headers(identity,user,1))=={'Authorization':'Bearer synthetic-access-2'}
        client.delete('/api/services/'+identity).raise_for_status()
        with pytest.raises(HTTPException):store.read()


@pytest.mark.parametrize('change',['logout','expiry','revision'])
def test_oauth_callback_cannot_survive_session_or_consent_change(monkeypatch,change):
    Provider(monkeypatch);client,user,identity=setup()
    with active(client):
        client.post('/api/services/mcp/'+identity+'/oauth').raise_for_status()
        flow=wait(client,identity,'waiting');state=parse_qs(urlsplit(flow['url']).query)['state'][0]
        if change=='logout':client.post('/api/auth/logout').raise_for_status()
        elif change=='expiry':oauth.flows[identity]['deadline']=time.monotonic()-1
        else:client.post('/api/services/mcp',json=dict(id=identity,revision=1,title='Changed',allow_tools=True,enabled=False)).raise_for_status()
        assert client.get('/api/services/mcp/oauth/callback',params=dict(code='synthetic-code',state=state)).status_code in (401,409,410)
        assert 'oauth_data' not in client.get('/api/services/mcp').text


def test_real_tls_discovery_and_code_exchange(monkeypatch,tmp_path):
    from test_vault_mcp_runtime import certificates,listening,HOST
    ca,cert,key=certificates(tmp_path)
    provider=Provider();sni=[];address=''
    async def app(scope,receive,send):
        if scope['type']=='lifespan':
            while True:
                event=await receive()
                await send({'type':event['type']+'.complete'})
                if event['type']=='lifespan.shutdown':return
        body=b''
        while True:
            event=await receive();body+=event.get('body',b'')
            if not event.get('more_body'):break
        headers=dict(scope['headers']);headers[b'host']=b'remote.test'
        request=httpx2.Request(scope['method'],'https://192.168.120.30'+scope['path'],headers=headers,content=body,
                               extensions={'sni_hostname':'remote.test'})
        response=await provider.send(request)
        raw=(await response.aread()).replace(b'https://remote.test',address.encode())
        output=[(name,value.replace(b'https://remote.test',address.encode())) for name,value in response.headers.raw
                if name.lower()!=b'content-length']
        output.append((b'content-length',str(len(raw)).encode()))
        await send({'type':'http.response.start','status':response.status_code,'headers':output})
        await send({'type':'http.response.body','body':raw})
    with listening(app,cert=cert,key=key,sni=sni) as port:
        address=f'https://{HOST}:{port}'
        monkeypatch.setenv('SSL_CERT_FILE',str(ca));monkeypatch.setenv('LUMEN_SERVICE_ORIGINS',address)
        monkeypatch.setattr(broker,'resolve',lambda origin:'127.0.0.1')
        client,user,identity=setup(address+'/mcp')
        with active(client):
            client.post('/api/services/mcp/'+identity+'/oauth').raise_for_status()
            flow=wait(client,identity,'waiting');params=parse_qs(urlsplit(flow['url']).query)
            provider.challenge=params['code_challenge'][0]
            client.get('/api/services/mcp/oauth/callback',params=dict(code='synthetic-code',state=params['state'][0],iss=address)).raise_for_status()
            wait(client,identity,'ready')
        assert sni and set(sni)=={HOST}
        assert provider.tokens==1
