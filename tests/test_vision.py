from engine_transport_fixture import engine_wire as engine_wire
import base64
import json
from uuid import uuid4
from unittest.mock import Mock
import httpx
import pytest
from fastapi import HTTPException
from server import vision, engine, assistant_tools

EXPERT = dict(provider='google', base_url='', api_key='synthetic-image-secret', model='google/gemini-test')
CFG = dict(provider='text-provider', base_url='https://chat.example.invalid/v1', api_key='synthetic-chat-secret', model='text-provider/text', vision=EXPERT)
IMAGE = dict(mime_type='image/jpeg', data=base64.b64encode(b'\xff\xd8synthetic').decode())


def test_expert_uses_selected_sdk_provider_and_never_the_chat_key(monkeypatch):
    launches = []
    monkeypatch.setattr(engine, 'engine', lambda user, **kw: (launches.append((user, kw)) or ('http://engine', 'local-secret')))
    monkeypatch.setattr(engine, 'provider_origin_allowed', lambda value: False)
    client_type, async_type = httpx.Client, httpx.AsyncClient
    calls = []
    def handle(request):
        calls.append(request)
        if request.url.path == '/session':
            assert json.loads(request.content)['permission'] == [{'permission': '*', 'pattern': '*', 'action': 'deny'}]
            return httpx.Response(200, json={'id': 'synthetic'})
        if request.url.path.endswith('/prompt_async'):
            body = json.loads(request.content)
            assert body['agent'] == 'lumen-image' and body['model'] == {'providerID': 'google', 'modelID': 'gemini-test'}
            assert body['parts'][1] == {'type': 'file', 'mime': 'image/jpeg', 'url': 'data:image/jpeg;base64,' + IMAGE['data']}
            assert CFG['api_key'] not in request.content.decode() and EXPERT['api_key'] not in request.content.decode()
            return httpx.Response(204)
        if request.url.path.endswith('/message'):
            return httpx.Response(200, json=[{'info': {'role': 'assistant', 'time': {'completed': 1}, 'finish': 'stop'}, 'parts': [{'type': 'text', 'text': 'Visible red shape'}]}])
        assert request.url.path in ('/session/synthetic/abort', '/session/synthetic')
        return httpx.Response(200, json=True)
    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(engine.httpx, 'Client', lambda **kw: client_type(transport=transport, **kw))
    monkeypatch.setattr(engine.httpx, 'AsyncClient', lambda **kw: async_type(transport=transport, **kw))
    assert vision.infer(EXPERT, IMAGE, 'Describe the shape', user_id='synthetic-user') == 'Visible red shape'
    assert launches == [('synthetic-user', dict(candidate=EXPERT, profile='vision'))]
    assert calls[-1].method == 'DELETE'
    for cfg in ({}, {**EXPERT, 'model': 'other/model'}, {**EXPERT, 'base_url': 'https://unapproved.invalid'}):
        with pytest.raises(HTTPException):
            vision.infer(cfg, IMAGE, 'Question', user_id='synthetic-user')
    assert len(launches) == 1


@pytest.mark.parametrize('failure', ['source_denied', 'source_changed', 'model_changed', 'source_revoked'])
def test_no_derived_result_survives_source_or_model_revocation(monkeypatch, failure):
    changed = [False]
    monkeypatch.setattr(engine, 'load_config', lambda user: {**CFG, 'vision': {**EXPERT, 'model': 'google/other'}} if changed[0] else CFG)
    infer = Mock(return_value='Derived description')
    monkeypatch.setattr(vision, 'infer', infer)
    reads = 0
    def reader():
        nonlocal reads
        reads += 1
        if failure == 'source_denied' or failure == 'source_revoked' and reads > 1:
            raise HTTPException(403, 'Revoked')
        if failure == 'model_changed' and reads > 1:
            changed[0] = True
        return dict(_image=IMAGE, evidence=dict(version=2 if failure == 'source_changed' and reads > 1 else 1), text='View', source={'id': 'source'})
    with pytest.raises(HTTPException):
        vision.describe(dict(id=uuid4()), reader, 'Question')
    assert infer.call_count == (0 if failure == 'source_denied' else 1)


def test_derived_result_keeps_evidence_and_chat_changes_do_not_retarget_image(monkeypatch):
    configs = [CFG]
    monkeypatch.setattr(engine, 'load_config', lambda user: configs[0])
    def infer(cfg, *args, **kw):
        assert cfg == EXPERT
        configs[0] = {**CFG, 'provider': 'other', 'api_key': 'new-chat-key', 'model': 'other/text'}
        kw['check']()
        return 'A red shape'
    monkeypatch.setattr(vision, 'infer', infer)
    result = vision.describe(dict(id=uuid4()), lambda: dict(_image=IMAGE, evidence={'sha256': 'source-hash'}, text='View', source={'kind': 'file', 'id': 'source', 'revision': 1}), 'Describe')
    assert result['text'] == 'A red shape' and result['analysis_model'] == EXPERT['model'] and result['derived_analysis']
    assert result['evidence'] == {'sha256': 'source-hash'} and '_image' not in result and 'secret' not in json.dumps(result)


def test_project_expert_cannot_use_global_drive_reader(monkeypatch):
    from server import rust_tools
    monkeypatch.setattr(engine, 'load_config', lambda user: CFG)
    monkeypatch.setattr(vision, 'infer', lambda *args, **kw: 'Source detail')
    scoped = Mock(return_value=dict(_image=IMAGE, evidence={'revision': 1}, source={'kind': 'file', 'revision': 1}))
    monkeypatch.setattr(rust_tools, 'execute', scoped)
    monkeypatch.setattr(assistant_tools, 'lumen_files_read', Mock(side_effect=AssertionError('Global source used')))
    identity = uuid4()
    assistant_tools.lumen_project_source_describe({}, dict(id=uuid4()), uuid4(), identity, 1, 'Question')
    assert scoped.call_count == 2
    assert scoped.call_args.args[1] == 'lumen_project_source_describe'
    assert scoped.call_args.args[2] == dict(id=str(identity), revision=1, question='Question', page=1, user_request=None)
    schema = assistant_tools.TOOLS['lumen_project_source_describe']['model']
    with pytest.raises(ValueError):
        schema(id=identity, revision=1, question='Q', actor_id=str(uuid4()))
