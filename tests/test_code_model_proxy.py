import asyncio
import httpx
import pytest
from starlette.requests import Request
from starlette.responses import Response
from server import code_model_proxy


def incoming(path, method='POST'):
    async def receive():
        return dict(type='http.request', body=b'{"model":"synthetic"}', more_body=False)
    return Request(dict(type='http', scheme='http', server=('127.0.0.1', 1), path=path,
        method=method, query_string=b'api-version=test&key=runtime-capability',
        headers=[(b'authorization', b'Bearer runtime-capability'), (b'cookie', b'account-cookie'),
                 (b'content-type', b'application/json')]), receive)


def test_provider_key_stays_in_trusted_proxy_and_cookie_is_not_forwarded(monkeypatch):
    observed = []
    real_client = httpx.AsyncClient

    async def upstream(request):
        observed.append(request)
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=b'data: model-result\n\n')

    monkeypatch.setattr(code_model_proxy.httpx, 'AsyncClient', lambda **kwargs:
        real_client(**kwargs, transport=httpx.MockTransport(upstream)))

    async def run():
        result = await code_model_proxy.forward(incoming('/model/chat/completions'),
            dict(base_url='https://ollama.com/v1', api_key='server-only-synthetic-key'), lambda: None)
        return b''.join([chunk async for chunk in result.body_iterator])
    assert asyncio.run(run()) == b'data: model-result\n\n'
    assert str(observed[0].url) == 'https://ollama.com/v1/chat/completions?api-version=test'
    assert observed[0].headers['authorization'] == 'Bearer server-only-synthetic-key'
    assert 'cookie' not in observed[0].headers
    assert b'runtime-capability' not in observed[0].content


def test_unresponsive_provider_is_bounded_and_connection_is_closed(monkeypatch):
    real_client = httpx.AsyncClient
    clients = []

    async def upstream(request):
        assert request.extensions['timeout'] == {'connect': 10, 'read': 180, 'write': 30, 'pool': 10}
        raise httpx.ReadTimeout('synthetic private provider failure', request=request)

    def client(**kwargs):
        value = real_client(**kwargs, transport=httpx.MockTransport(upstream))
        clients.append(value)
        return value
    monkeypatch.setattr(code_model_proxy.httpx, 'AsyncClient', client)
    result = asyncio.run(code_model_proxy.forward(incoming('/model/responses'),
        dict(base_url='https://provider.invalid/v1'), lambda: None))
    assert result.status_code == 502 and clients[0].is_closed
    assert b'private' not in result.body


@pytest.mark.parametrize('path,method', [('/model/files', 'POST'), ('/model/responses', 'DELETE'),
                                        ('/model/../keys', 'POST')])
def test_inference_capability_cannot_manage_provider_account(path, method):
    result = asyncio.run(code_model_proxy.forward(incoming(path, method), {}, lambda: None))
    assert result.status_code == 403


def test_native_provider_capability_authenticates_sdk_header_variants(monkeypatch):
    from server import native_tools, remote_mcp
    monkeypatch.setattr(remote_mcp, 'configuration', lambda task: {'entries':{},'refs':[],'ports':[]})
    called = []

    async def forward(request, provider, check):
        check()
        called.append(request.url.path)
        return Response('synthetic-model-response')
    monkeypatch.setattr(code_model_proxy, 'forward', forward)
    with native_tools.binding({'_code_project': True}, lambda: None, provider={'test': True}) as native:
        url = native['url'].removesuffix('/mcp') + '/model/messages'
        with httpx.Client(timeout=5) as client:
            for name in ('Authorization', 'x-api-key', 'api-key', 'x-goog-api-key'):
                header = 'Bearer ' + native['token'] if name == 'Authorization' else native['token']
                assert client.post(url, headers={name: header}, json={}).status_code == 200
            assert client.post(url, headers={'x-api-key': 'wrong'}, json={}).status_code == 401
    assert len(called) == 4
