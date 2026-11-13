"""`lumen_app_diagnose` in the native tool executor (`rust/src/ops_tools.rs`): facts, not inference."""
from uuid import uuid4
import json

from test_auth import account
from test_native_tools import running
from server import assistant_tools as tools, engine
from server.db import connection


def read(task, app):
    """A task-bound call through its receipt; a refusal comes back as the tool error."""
    return tools.execute(task, 'lumen_app_diagnose', dict(app=app), uuid4(), lambda: None)


def paired(user, device, app, **extra):
    """A paired reader without a server task (the MCP read path)."""
    return tools.invoke(dict(actor_id=user['id'], data_owner=user['data_owner'], attachments=[], tool_device_id=device),
                        'lumen_app_diagnose', dict(app=app, **extra), uuid4())


def checks(result):
    return {r['component']: r for r in result['checks']}


def test_audio_missing_worker_and_engine_are_facts_not_inference(isolated_database, tmp_path, monkeypatch):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    task = running(client, user)
    with connection() as db:
        db.execute('DELETE FROM storage_classes')
        db.execute("DELETE FROM service_health WHERE name='worker'")
    engine.store_provider(user['id'], dict(provider='fixture', model='fixture/secret-model', api_key='must-not-leak',
                                           base_url='https://private.example'))
    before = read(task, 'audio')
    rows = checks(before)
    assert rows['session'] == dict(component='session', state='ready', evidence='authenticated_current_caller')
    assert rows['database']['state'] == 'ready'
    assert rows['worker']['state'] == 'unavailable' and rows['worker']['age_seconds'] is None
    assert rows['speech_recognition']['state'] == 'unavailable' and rows['speech_output']['state'] == 'unavailable'
    assert rows['speech_recognition']['evidence'] == 'binary_or_model_missing'
    assert rows['text_engine']['state'] == 'configured' and rows['text_engine']['inference'] == 'not_tested'
    assert rows['worker']['setup_url'] == 'http://testserver/?app=settings&section=administration'
    assert rows['speech_recognition']['setup_url'] == 'http://testserver/?app=audio'
    assert rows['speech_recognition']['message'] and 'setup_url' not in rows['text_engine']
    assert [r['category'] for r in before['checks'] if r['component'] == 'storage'] == ['data', 'app_data']
    assert all(r['state'] == 'not_configured' for r in before['checks'] if r['component'] == 'storage')
    assert not any(secret in json.dumps(before) for secret in ('must-not-leak', 'private.example', 'secret-model'))
    with connection() as db:
        db.execute("INSERT INTO service_health VALUES('worker',now()) ON CONFLICT(name) DO UPDATE SET seen=now()")
    assert checks(read(task, 'audio'))['worker']['state'] == 'ready'
    with connection() as db:
        db.execute("UPDATE service_health SET seen=now()-interval '2 minutes' WHERE name='worker'")
    assert checks(read(task, 'audio'))['worker']['state'] == 'unavailable'
    assert set(checks(read(task, 'drive'))) == {'session', 'database', 'storage'}


def test_permission_scope_exact_schema_and_revocation(isolated_database):
    import pytest
    from fastapi import HTTPException
    from pydantic import ValidationError
    client, user = account()
    device = client.post('/api/devices', json=dict(name='Diagnostic test', capabilities=['tasks', 'notes'])).json()
    assert paired(user, device['id'], 'notes')['app'] == 'notes'
    with pytest.raises(HTTPException):
        paired(user, device['id'], 'audio')
    for extra in (dict(user_id=str(uuid4())), dict(repair=True)):
        with pytest.raises(ValidationError):
            paired(user, device['id'], 'notes', **extra)
    with pytest.raises(ValidationError):
        paired(user, device['id'], 'arbitrary')
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    with pytest.raises(HTTPException):
        paired(user, device['id'], 'notes')
    assert not tools.TOOLS['lumen_app_diagnose']['writes'] and tools.TOOLS['lumen_app_diagnose']['native']


def test_storage_assignment_never_claims_connectivity_or_reads_secrets(isolated_database):
    client, user = account()
    task = running(client, user)
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at) VALUES('diag','Private target','s3','not-even-decrypted',now())")
        db.execute("INSERT INTO storage_classes VALUES('data','diag') ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id")
    storage = checks(read(task, 'drive'))['storage']
    assert storage['state'] == 'not_checked' and storage['last_checked_at']
    assert 'Private target' not in json.dumps(storage)
    with connection() as db:
        db.execute("INSERT INTO storage_objects(target_id,key,size,sha256) VALUES('diag','private-name',107374182400,'x')")
    storage = checks(read(task, 'drive'))['storage']
    assert storage['state'] == 'unavailable' and storage['setup_url'] == 'http://testserver/?app=settings&section=storage'


def test_mcp_discovery_uses_same_scoped_tool_and_own_provider_only(isolated_database):
    import pytest
    from fastapi import HTTPException
    from server import mcp
    from server.devices import token_user
    client, user = account()
    _, other = account()
    engine.store_provider(other['id'], dict(provider='fixture', model='fixture/foreign-model', api_key='foreign-secret'))
    device = client.post('/api/devices', json=dict(name='MCP diagnostic', capabilities=['tasks', 'notes'])).json()
    mark = mcp.caller.set(token_user(device['token']))
    try:
        spec = next(t for t in mcp.lumen_server_tools() if t['name'] == 'lumen_app_diagnose')
        assert not spec['writes']
        result = mcp.lumen_server_read('lumen_app_diagnose', dict(app='notes'))['result']
        assert checks(result)['text_engine']['state'] == 'not_configured'
        assert checks(result)['text_engine']['setup_url'] == 'http://testserver/?app=settings&section=provider'
        assert checks(result)['text_engine']['message']
        assert 'foreign-' not in json.dumps(result)
        with pytest.raises(HTTPException):
            mcp.lumen_server_read('lumen_app_diagnose', dict(app='audio'))
    finally:
        mcp.caller.reset(mark)
    with pytest.raises(HTTPException):
        paired(other, device['id'], 'notes')
    from server.mobile_devices import tool_areas
    assert tool_areas('lumen_app_diagnose') == ('tasks',)
