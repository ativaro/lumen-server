"""Compose's only trusted forwarding peer is Caddy on its own internal network."""
import asyncio
from pathlib import Path
import yaml
from uvicorn import Config
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware


def test_compose_forwarding_separates_visitors_and_rejects_spoofing(monkeypatch):
    config = yaml.safe_load((Path(__file__).parents[1] / 'compose.yaml').read_text())
    api = config['services']['api']
    web = config['services']['web']
    monkeypatch.delenv('FORWARDED_ALLOW_IPS', raising=False)
    trusted = api['environment'].get('FORWARDED_ALLOW_IPS', Config('server.app:app').forwarded_allow_ips)
    proxy = web['networks']['proxy']['ipv4_address'] if isinstance(web['networks'], dict) else '172.30.94.2'
    seen = []
    async def app(scope, receive, send): seen.append(scope['client'][0])
    middleware = ProxyHeadersMiddleware(app, trusted_hosts=trusted)
    async def request(peer, forwarded):
        scope = dict(type='http', client=(peer, 12000), scheme='http', headers=[(b'x-forwarded-for', forwarded.encode())])
        await middleware(scope, None, None)
    asyncio.run(request(proxy, '192.0.2.10'))
    asyncio.run(request(proxy, '192.0.2.11'))
    asyncio.run(request('198.51.100.9', '192.0.2.10'))
    assert seen == ['192.0.2.10', '192.0.2.11', '198.51.100.9']
    assert not api.get('ports')
    assert config['networks']['proxy']['internal'] is True
    assert 'private' not in web['networks']

    proxy_api = api['networks']['proxy']
    assert proxy_api['aliases'] == ['lumen-proxy-api']
    caddy = (Path(__file__).parents[1] / 'deploy/Caddyfile').read_text()
    assert 'reverse_proxy lumen-proxy-api:8000' in caddy
    assert 'lumen-proxy-api' not in str(api['networks']['outside'])
