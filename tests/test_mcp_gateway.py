"""The worker closes its local native connection even inside an ASGI cancellation scope."""
import asyncio
from types import SimpleNamespace

import anyio
import pytest

from server import mcp_gateway


@pytest.mark.parametrize('when',['headers','stream'])
def test_cancellation_closes_local_client(monkeypatch,when):
    closed=[]
    class Response:
        status_code=200
        headers={'content-type':'application/json'}
        async def aiter_bytes(self):
            yield b'{}'
            await anyio.sleep(10)
        async def aclose(self):
            await anyio.sleep(0)
            closed.append('response')
    class Client:
        def __init__(self,**kwargs):
            assert kwargs['trust_env'] is False and kwargs['follow_redirects'] is False
        def build_request(self,*args,**kwargs):
            return None
        async def send(self,*args,**kwargs):
            if when=='headers':
                cancel.cancel()
                await anyio.sleep(0)
            return Response()
        async def aclose(self):
            await anyio.sleep(0)
            closed.append('client')
    async def body():
        if False:
            yield b''
    monkeypatch.setattr(mcp_gateway.httpx,'AsyncClient',Client)
    monkeypatch.setattr(mcp_gateway,'ticket',lambda *args:'synthetic-ticket')
    request=SimpleNamespace(method='POST',headers={},stream=body)
    async def run():
        nonlocal cancel
        with anyio.CancelScope() as cancel:
            response=await mcp_gateway.forward(request,{}, {'id':'synthetic'}, lambda:None,'remote-mcp')
            async for _ in response.body_iterator:
                cancel.cancel()
        assert closed==(['client'] if when=='headers' else ['response','client'])
    cancel=None
    asyncio.run(run())
