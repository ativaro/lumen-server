"""Anonymous OpenCode cannot become an inference default; configured adapters remain usable."""

from uuid import uuid4
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import HTTPException

from server import engine, vision
from test_auth import account


@pytest.mark.parametrize('cfg,model,disabled', [
    ({}, 'opencode/free', True),
    (dict(provider='opencode', model='opencode/free'), None, True),
    (dict(provider='opencode', api_key='public'), 'opencode/free', True),
    (dict(provider='opencode', api_key='synthetic-paid-key'), 'opencode/free', False),
    (dict(provider='opencode', base_url='https://local.example/v1'), 'opencode/local', False),
    (dict(provider='opencode', api_key='public', base_url='https://local.example/v1'), 'opencode/local', False),
    (dict(provider='local', base_url='https://local.example/v1'), 'local/model', False),
    (dict(provider='ollama', api_key='synthetic-key', base_url='https://ollama.com/v1'), 'opencode/free', True),
    (dict(provider='other', api_key='synthetic-key'), 'opencode/paid', True),
])
def test_only_the_matching_connection_can_enable_opencode(cfg, model, disabled):
    assert engine.anonymous_opencode(cfg, model) is disabled


@pytest.mark.parametrize('cfg,model', [
    ({}, None),
    (dict(provider='opencode', model='opencode/free'), None),
    (dict(provider='opencode', api_key='public', model='opencode/free'), None),
    (dict(provider='opencode', api_key='synthetic-key'), None),
    (dict(provider='ollama', model='ollama/model', api_key='synthetic-key', base_url='https://ollama.com/v1'), 'opencode/free'),
])
def test_no_default_or_override_can_start_an_anonymous_inference(monkeypatch, cfg, model):
    monkeypatch.setattr(engine, 'load_config', lambda _: cfg)
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: pytest.fail('No engine/session/provider call is permitted'))
    with pytest.raises(RuntimeError, match='Anbindung|deaktiviert'):
        engine.respond(dict(actor_id='synthetic', model=model), 'Private context', lambda: None)


def test_paid_opencode_can_still_infer_with_a_zero_cost_model(monkeypatch):
    cfg = dict(provider='opencode', api_key='synthetic-paid-key', model='opencode/free')
    monkeypatch.setattr(engine, 'load_config', lambda _: cfg)
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: ('http://engine', 'synthetic'))
    monkeypatch.setattr(engine, 'connection', MagicMock())
    client = httpx.Client
    models = []
    def answer(request):
        if request.url.path.endswith('/prompt_async'):
            import json
            models.append(json.loads(request.content)['model'])
        if request.url.path.endswith('/message'):
            return httpx.Response(200, json=[dict(info=dict(role='assistant', time=dict(completed=1)),
                                                parts=[dict(type='text', text='Configured response')])])
        return httpx.Response(200, json=dict(id='synthetic'))
    monkeypatch.setattr(engine.httpx, 'Client', lambda **kwargs: client(transport=httpx.MockTransport(answer), **kwargs))
    result = engine.respond(dict(actor_id='synthetic', id='synthetic', title='Test', prompt='Q'), '', lambda: None)
    assert result == 'Configured response' and models == [dict(providerID='opencode', modelID='free')]


@pytest.mark.parametrize('path', ['/api/provider', '/api/provider/models', '/api/provider/setup'])
@pytest.mark.parametrize('api_key', ['', 'public'])
def test_anonymous_setup_is_rejected_without_touching_the_existing_connection(isolated_database, monkeypatch, path, api_key):
    client, user = account()
    original = dict(provider='opencode', api_key='synthetic-paid-key', model='opencode/paid')
    engine.store_provider(user['id'], original)
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: pytest.fail('Anonymous setup cannot contact the engine'))
    response = client.post(path, json=dict(provider='opencode', model='opencode/free', api_key=api_key, clear_key=True))
    assert response.status_code == 400 and 'deaktiviert' in response.text
    assert engine.load_config(user['id']) == original


@pytest.mark.parametrize('api_key', ['', 'public'])
def test_legacy_anonymous_settings_are_retained_but_not_reported_ready(isolated_database, monkeypatch, api_key):
    from fastapi.testclient import TestClient
    from gateway_app import app
    client, user = account()
    legacy = dict(provider='opencode', api_key=api_key, model='opencode/free', model_name='Old free model', verified_at='old-check')
    engine.store_provider(user['id'], legacy)
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: pytest.fail('No model catalogue for an inactive default'))
    public = client.get('/api/provider').json()
    assert public['configured'] is False and public['verified_at'] == 'old-check'
    assert public['model'] == 'opencode/free' and engine.load_config(user['id']) == legacy
    assert client.get('/api/provider/models').json() == []
    device = client.post('/api/devices', json=dict(name='Existing paired device', capabilities=['tasks'])).json()
    native = TestClient(app, headers={'Authorization': 'Bearer '+device['token']})
    assert native.get('/bridge/me').status_code == 200
    models = native.get('/bridge/models')
    assert models.status_code == 200 and models.json() == dict(selected='', items=[])
    assert client.get('/api/me').status_code == 200
    from native_worker import running_task, tool
    diagnostics = tool(running_task(user), 'lumen_app_diagnose', dict(app='lumen'))
    text = next(row for row in diagnostics['checks'] if row['component'] == 'text_engine')
    assert text['state'] == 'not_configured'


@pytest.mark.parametrize('api_key', ['', 'public'])
def test_no_anonymous_probe_or_image_inference_can_start(monkeypatch, api_key):
    cfg = dict(provider='opencode', api_key=api_key, model='opencode/free')
    monkeypatch.setattr(engine, 'engine', lambda *args, **kwargs: pytest.fail('No anonymous inference engine'))
    with pytest.raises(RuntimeError, match='deaktiviert'):
        engine.probe_model(cfg, 'synthetic')
    with pytest.raises(RuntimeError, match='deaktiviert'):
        engine.setup_models(cfg, 'synthetic')
    with pytest.raises(HTTPException) as denied:
        vision.infer(cfg, {}, 'Q', user_id='synthetic')
    assert denied.value.status_code == 400
    assert vision.public_config(cfg)['configured'] is False


@pytest.mark.parametrize('provider', ['local', 'opencode'])
def test_explicit_compatible_endpoint_without_a_key_remains_usable(isolated_database, monkeypatch, provider):
    client, user = account()
    monkeypatch.setattr(engine, 'provider_origin_allowed', lambda _: True)
    attempted = []
    monkeypatch.setattr(engine, 'probe_model', lambda cfg, *_: attempted.append(dict(cfg)))
    response = client.post('/api/provider/setup', json=dict(provider=provider,
        base_url='https://local.example/v1', model='small'))
    assert response.status_code == 200, response.text
    assert attempted[0]['api_key'] == '' and attempted[0]['base_url'] == 'https://local.example/v1'
    assert engine.load_config(user['id'])['model'] == provider+'/small'
    assert client.get('/api/provider').json()['configured'] is True


def test_legacy_anonymous_code_turn_is_not_queued(isolated_database, monkeypatch):
    from test_code_followups import prepared
    client, _, _, base = prepared(monkeypatch)
    monkeypatch.setattr(engine, 'load_config', lambda _: dict(provider='opencode', model='opencode/free'))
    response = client.post(base+'/turns', json=dict(entry_revision=1, prompt='Do not use a free fallback',
        mode='build', session_id='ses_test', idempotency_key=str(uuid4())))
    assert response.status_code == 409 and 'deaktiviert' in response.text
