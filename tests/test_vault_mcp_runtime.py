"""Real SDK → worker → native API → TLS peer, including Mobile follow-ups."""
import asyncio
import os

import httpx
import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from server import native_tools
from test_native_tools import running
from test_rust_mcp_watch import peer as peer, vault_connection
from test_rust_api import rust_server as rust_server, auth
from test_vault_remote_unlock import mobile

pytestmark=pytest.mark.usefixtures('vault_storage')

@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.mark.parametrize('ending',['revoke','logout','scope'])
def test_real_sdk_to_tls_service_across_mobile_followups_then_end_grant(monkeypatch,peer,rust_server,ending):
    # This SDK uses negotiated sessions; stateless protocol has its own native client checks.
    peer['mode']='handshake'
    owner,user,identity=vault_connection(peer,rust_server,monkeypatch)
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL',str(rust_server.base_url).rstrip('/'))
    phone=mobile(user)
    initial=rust_server.get('/api/services/mcp',headers=auth(owner)).json()[0]
    for _ in range(2):
        task=running(phone,user)
        with native_tools.binding(task,lambda:None) as native:
            remote=next(iter(native['remote_mcp'].values()))
            assert 'synthetic-mcp-secret' not in str(native['remote_mcp']) and peer['origin'] not in str(native['remote_mcp'])
            async def exercise():
                async with httpx2.AsyncClient(headers=remote['headers'],trust_env=False,timeout=20) as client:
                    async with streamable_http_client(remote['url'],http_client=client) as streams:
                        async with ClientSession(streams[0],streams[1]) as session:
                            await session.initialize()
                            assert (await session.list_tools()).tools[0].name=='read_state'
                            assert (await session.call_tool('read_state',{'limit':2})).structured_content=={'count':2}
            asyncio.run(exercise())
    current=rust_server.get('/api/services/mcp',headers=auth(owner)).json()[0]
    assert (current['revision'],current['grant_expires'])==(initial['revision'],initial['grant_expires'])
    task=running(phone,user)
    with native_tools.binding(task,lambda:None) as native:
        remote=next(iter(native['remote_mcp'].values()))
        if ending=='revoke':
            rust_server.delete('/api/services/mcp/'+identity+'/grant',headers=auth(owner)).raise_for_status()
        elif ending=='logout':
            owner.post('/api/auth/logout',json={}).raise_for_status()
        else:
            device=phone.get('/api/me').json()['user']['device_id']
            path='/api/devices/'+device+'/data-access'
            rights=owner.get(path).json()
            owner.put(path,json=dict(areas=[a for a in rights['areas'] if a!='services'],revision=rights['revision'])).raise_for_status()
        before=len(peer['methods'])
        reply=httpx.post(remote['url'],headers=remote['headers'],json=dict(jsonrpc='2.0',id=9,method='tools/list'),trust_env=False,timeout=10)
        assert reply.status_code in (403,409) and len(peer['methods'])==before
    assert peer['methods'].count('tools/call')==2


@pytest.mark.skipif(not os.environ.get('LUMEN_TEST_OPENCODE_BIN'), reason='Requires the qualified stock OpenCode artifact')
def test_stock_opencode_discovers_native_vault_connection(monkeypatch,tmp_path,peer,rust_server):
    import hashlib
    from pathlib import Path
    from server import engine
    peer['mode']='handshake'
    binary=Path(os.environ['LUMEN_TEST_OPENCODE_BIN'])
    with binary.open('rb') as stream:
        assert hashlib.file_digest(stream,'sha256').hexdigest()=='f623adf34f0d6f3d288ca279e6d9ad5a8366e9a1008ef2a1661a940a25ece20d'
    if not Path(os.getenv('LUMEN_ENGINE_SDK','/usr/local/lib/lumen-engine-sdk')).is_dir():
        monkeypatch.setenv('LUMEN_ENGINE_SDK',str(Path(__file__).parents[1]/'deploy/engine-sdk'))
    monkeypatch.setenv('LUMEN_OPENCODE_BIN',str(binary))
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path/'engine-data'))
    monkeypatch.setenv('LUMEN_VAULT_CONNECTOR_URL',str(rust_server.base_url).rstrip('/'))
    owner,user,identity=vault_connection(peer,rust_server,monkeypatch)
    task=running(owner,user)
    try:
        with native_tools.binding(task,lambda:None) as native:
            url,password=engine.engine(user['id'],native=native)
            response=httpx.get(url+'/mcp',auth=('opencode',password),trust_env=False,timeout=30)
            response.raise_for_status()
            alias='m_'+identity.replace('-','')[:12]
            assert response.json()[alias]['status']=='connected',response.json()
            assert peer['methods'].count('tools/list')>=1
    finally:
        engine._retire(lambda key:key[0]==str(user['id']))
