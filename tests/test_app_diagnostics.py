"""`lumen_app_diagnose` in the native tool executor (`rust/src/ops_tools.rs`): facts, not inference."""
from uuid import uuid4
import json

from test_auth import account
from test_native_tools import running
import service_keys as engine
import tool_dispatch as tools
from database import connection


def read(task, app):
    """A task-bound call through its receipt; a refusal comes back as the tool error."""
    return tools.execute(task, 'lumen_app_diagnose', dict(app=app), uuid4(), lambda: None)


def paired(user, device, app, **extra):
    """A paired reader without a server task: the device's MCP read path with its own key."""
    import paired_mcp as mcp
    marker = mcp.caller.set(mcp.token_user(device['token']))
    try:
        return mcp.lumen_server_read('lumen_app_diagnose', dict(app=app, **extra))['result']
    finally:
        mcp.caller.reset(marker)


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
    before = read(task, 'media')
    rows = checks(before)
    assert rows['session'] == dict(component='session', state='ready', evidence='authenticated_current_caller')
    assert rows['database']['state'] == 'ready'
    assert rows['worker']['state'] == 'unavailable' and rows['worker']['age_seconds'] is None
    assert rows['speech_recognition']['state'] == 'unavailable' and rows['speech_output']['state'] == 'unavailable'
    assert rows['speech_recognition']['evidence'] == 'binary_or_model_missing'
    assert rows['text_engine']['state'] == 'configured' and rows['text_engine']['inference'] == 'not_tested'
    assert rows['worker']['setup_url'] == 'http://testserver/?app=settings&section=administration'
    assert rows['speech_recognition']['setup_url'] == 'http://testserver/?app=media'
    assert rows['speech_recognition']['message'] and 'setup_url' not in rows['text_engine']
    assert [r['category'] for r in before['checks'] if r['component'] == 'storage'] == ['data', 'app_data']
    assert all(r['state'] == 'not_configured' for r in before['checks'] if r['component'] == 'storage')
    assert not any(secret in json.dumps(before) for secret in ('must-not-leak', 'private.example', 'secret-model'))
    with connection() as db:
        db.execute("INSERT INTO service_health VALUES('worker',now()) ON CONFLICT(name) DO UPDATE SET seen=now()")
        db.execute("INSERT INTO service_health VALUES('voice-memory-short',now()) ON CONFLICT(name) DO UPDATE SET seen=now()")
    current = checks(read(task, 'media'))
    assert current['worker']['state'] == 'ready'
    assert current['speech_output']['evidence'] == 'worker_memory'
    assert current['speech_output']['message'] == client.get('/api/voice/status').json()['lacks']
    with connection() as db:
        db.execute("UPDATE service_health SET seen=now()-interval '2 minutes' WHERE name='worker'")
    assert checks(read(task, 'media'))['worker']['state'] == 'unavailable'
    assert set(checks(read(task, 'files'))) == {'session', 'database', 'storage'}


def test_permission_scope_exact_schema_and_revocation(isolated_database):
    import pytest
    from fastapi import HTTPException
    client, user = account()
    device = client.post('/api/devices', json=dict(name='Diagnostic test', capabilities=['tasks', 'notes'])).json()
    assert paired(user, device, 'note')['app'] == 'note'
    with pytest.raises(HTTPException):
        paired(user, device, 'media')
    for extra in (dict(user_id=str(uuid4())), dict(repair=True)):
        with pytest.raises(HTTPException) as invalid:
            paired(user, device, 'note', **extra)
        assert invalid.value.status_code == 422
    with pytest.raises(HTTPException) as invalid:
        paired(user, device, 'arbitrary')
    assert invalid.value.status_code == 422
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    with pytest.raises(HTTPException):
        paired(user, device, 'note')
    assert not tools.TOOLS['lumen_app_diagnose']['writes'] and tools.TOOLS['lumen_app_diagnose']['native']


def test_storage_assignment_never_claims_connectivity_or_reads_secrets(isolated_database):
    client, user = account()
    task = running(client, user)
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at) VALUES('diag','Private target','s3','not-even-decrypted',now())")
        db.execute("INSERT INTO storage_classes VALUES('data','diag') ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id")
    storage = checks(read(task, 'files'))['storage']
    assert storage['state'] == 'not_checked' and storage['last_checked_at']
    assert 'Private target' not in json.dumps(storage)
    with connection() as db:
        db.execute("INSERT INTO storage_objects(target_id,key,size,sha256) VALUES('diag','private-name',107374182400,'x')")
    storage = checks(read(task, 'files'))['storage']
    assert storage['state'] == 'unavailable' and storage['setup_url'] == 'http://testserver/?app=settings&section=storage'


