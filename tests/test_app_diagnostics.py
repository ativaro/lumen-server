from uuid import uuid4
import json
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from test_auth import account
from server import assistant_tools as tools, engine, speech, voice
from server.db import connection


def task(user, device=None):
    return dict(actor_id=user['id'], data_owner=user['data_owner'], attachments=[], tool_device_id=device)


def read(user, app, device=None):
    return tools.invoke(task(user, device), 'lumen_app_diagnose', dict(app=app), uuid4())


def checks(result):
    return {r['component']: r for r in result['checks']}


def test_audio_missing_and_ready_are_facts_not_inference(monkeypatch, isolated_database):
    _, user = account()
    with connection() as db:
        db.execute('DELETE FROM storage_classes')
    monkeypatch.setattr(speech, 'ready', lambda: False)
    monkeypatch.setattr(voice, 'ready', lambda: True)
    monkeypatch.setattr(engine, 'load_config', lambda identity: dict(model='secret-model', api_key='must-not-leak', base_url='https://private.example'))
    before = read(user, 'audio')
    rows = checks(before)
    assert rows['database']['state'] == 'ready'
    assert rows['worker']['state'] == 'unavailable'
    assert rows['speech_recognition']['state'] == 'unavailable'
    assert rows['speech_output']['state'] == 'ready'
    assert rows['text_engine']['state'] == 'configured'
    assert rows['text_engine']['inference'] == 'not_tested'
    assert rows['worker']['setup_url'] == 'http://testserver/?app=settings&section=administration'
    assert rows['speech_recognition']['setup_url'] == 'http://testserver/?app=audio'
    assert rows['speech_recognition']['message']
    assert 'setup_url' not in rows['speech_output']
    assert all(r['state'] == 'not_configured' for r in before['checks'] if r['component'] == 'storage')
    assert not any(secret in json.dumps(before, default=str) for secret in ('must-not-leak', 'private.example', 'secret-model'))
    with connection() as db:
        db.execute("INSERT INTO service_health VALUES('worker',now()) ON CONFLICT(name) DO UPDATE SET seen=now()")
    assert checks(read(user, 'audio'))['worker']['state'] == 'ready'
    with connection() as db:
        db.execute("UPDATE service_health SET seen=now()-interval '2 minutes' WHERE name='worker'")
    assert checks(read(user, 'audio'))['worker']['state'] == 'unavailable'
    monkeypatch.setattr(speech, 'ready', lambda: True)
    assert checks(read(user, 'audio'))['speech_recognition']['state'] == 'ready'


def test_permission_scope_exact_schema_and_revocation():
    client, user = account()
    device = client.post('/api/devices', json=dict(name='Diagnostic test', capabilities=['tasks', 'notes'])).json()
    assert read(user, 'notes', device['id'])['app'] == 'notes'
    with pytest.raises(HTTPException): read(user, 'audio', device['id'])
    for args in (dict(app='arbitrary'), dict(app='notes', user_id=str(uuid4())), dict(app='notes', repair=True)):
        with pytest.raises(ValidationError): tools.invoke(task(user), 'lumen_app_diagnose', args, uuid4())
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    with pytest.raises(HTTPException): read(user, 'notes', device['id'])
    assert not tools.TOOLS['lumen_app_diagnose']['writes']


def test_storage_assignment_never_claims_connectivity_or_reads_secrets(isolated_database):
    _, user = account()
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at) VALUES('diag','Private target','s3','not-even-decrypted',now())")
        db.execute("INSERT INTO storage_classes VALUES('data','diag') ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id")
    storage = checks(read(user, 'drive'))['storage']
    assert storage['state'] == 'not_checked' and storage['last_checked_at']
    assert 'Private target' not in json.dumps(storage, default=str)
    with connection() as db:
        db.execute("INSERT INTO storage_objects(target_id,key,size,sha256) VALUES('diag','private-name',107374182400,'x')")
    assert checks(read(user, 'drive'))['storage']['state'] == 'unavailable'


def test_mcp_discovery_uses_same_scoped_tool_and_own_provider_only():
    from server import mcp
    from server.devices import token_user
    client, user = account()
    _, other = account()
    with connection() as db:
        db.execute('INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)',
                   (other['id'], engine.cipher().encrypt(json.dumps(dict(model='foreign-model', api_key='foreign-secret')).encode()).decode()))
    device = client.post('/api/devices', json=dict(name='MCP diagnostic', capabilities=['tasks', 'notes'])).json()
    mark = mcp.caller.set(token_user(device['token']))
    try:
        spec = next(t for t in mcp.lumen_server_tools() if t['name'] == 'lumen_app_diagnose')
        assert not spec['writes']
        result = mcp.lumen_server_read('lumen_app_diagnose', dict(app='notes'))['result']
        assert checks(result)['text_engine']['state'] == 'not_configured'
        assert checks(result)['text_engine']['setup_url'] == 'http://testserver/?app=settings&section=provider'
        assert checks(result)['text_engine']['message']
        assert 'foreign-' not in json.dumps(result, default=str)
        with pytest.raises(HTTPException): mcp.lumen_server_read('lumen_app_diagnose', dict(app='audio'))
    finally:
        mcp.caller.reset(mark)
    with pytest.raises(HTTPException): read(other, 'notes', device['id'])
    from server.mobile_devices import tool_areas
    assert tool_areas('lumen_app_diagnose') == ('tasks',)
