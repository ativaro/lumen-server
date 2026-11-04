"""Inventory uses existing account configuration and never grants a service or sends a prompt."""
import httpx
import pytest
from test_auth import account
from test_remote_mcp import setup, save, isolated
from server import engine, remote_mcp
from server.app import app
from fastapi.testclient import TestClient


def probe(monkeypatch, *, unavailable=False):
    def start(_):
        if unavailable: raise RuntimeError('private-token-in-failure')
        return 'http://engine.test', 'private-engine-password'
    monkeypatch.setattr(engine, 'engine', start)
    original = httpx.Client
    def response(request):
        assert request.method=='GET' and request.url.path in ('/config','/skill')
        data = {'plugin':['@example/plugin@1.2.3',['https://user:private-password@plugin.test/path?token=private-query', {'secret':'private-options'}]], 'provider':{'secret':'private-config'}} if request.url.path=='/config' else [dict(name='builtin-fixture', description='Engine instruction', content='Synthetic instruction', location='/private/location')]
        return httpx.Response(200, json=data)
    monkeypatch.setattr('server.engine_extensions.httpx.Client', lambda **kw:original(**kw, transport=httpx.MockTransport(response)))


def test_inventory_keeps_secrets_private_and_lists_declared_skills(monkeypatch, isolated_database):
    owner, user, body = setup(); stored = save(owner,body); probe(monkeypatch)
    monkeypatch.setattr(remote_mcp, 'configuration', lambda *a:pytest.fail('No task or delegation may be created'))
    response=owner.get('/api/engine/extensions'); assert response.status_code==200,response.text
    result=response.json()
    assert {row['name'] for row in result['skills']}==set(engine.NATIVE_SKILLS)|{'builtin-fixture'}
    assert next(row for row in result['skills'] if row['name']=='builtin-fixture')['status']=='not_granted'
    assert {row['name'] for row in result['mcp']}=={'Lumen',stored['title']}
    assert result['plugins'][0]['name']=='@example/plugin@1.2.3'
    assert not any(secret in response.text for secret in ('private-password','private-query','private-options','private-config','private-location','private/location','synthetic-url-secret','synthetic-mcp-header-secret','private-engine-password'))
    stranger,_=account(); assert len(stranger.get('/api/engine/extensions').json()['mcp'])==1


def test_engine_failure_preserves_configuration_and_does_not_claim_zero_plugins(monkeypatch, isolated_database):
    owner,_=account(); probe(monkeypatch,unavailable=True)
    response=owner.get('/api/engine/extensions'); assert response.status_code==200
    result=response.json(); assert result['plugins'] is None and result['skills'] and result['mcp']
    assert result['issues'] and 'private-token' not in response.text


def test_inventory_requires_authentication_and_has_no_write_route(isolated_database):
    owner,_=account(); assert TestClient(app).get('/api/engine/extensions').status_code==401
    assert owner.post('/api/engine/extensions',json={}).status_code==405
