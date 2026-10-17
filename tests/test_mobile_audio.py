"""Mobile Audio uses explicit current grants and the existing bounded media jobs."""
from uuid import UUID, uuid4
import pytest
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_speech import wav
from server import speech, voice, worker
from server.db import connection

pytestmark = pytest.mark.usefixtures('isolated_database')


def scopes(owner, identity, areas):
    path = '/api/devices/' + identity + '/data-access'
    response = owner.put(path, json=dict(areas=areas, revision=owner.get(path).json()['revision']))
    assert response.status_code == 200, response.text


def test_audio_catalog_distinguishes_support_from_grants():
    owner, _, mobile, identity = paired_mobile()
    assert 'media' not in mobile.get('/api/mobile/catalog').json()['apps']
    assert 'media' in mobile.get('/api/mobile/catalog?client=2').json()['apps']
    scopes(owner, identity, ['tasks'])
    catalog = mobile.get('/api/mobile/catalog').json()
    assert 'media' in catalog['supported_apps'] and 'media' not in catalog['apps']
    assert mobile.get('/api/media/library').status_code == 403
    assert mobile.get('/api/media/tasks').status_code == 403
    assert mobile.post('/api/media/script', json=dict(mode='radio',text='Text',idempotency_key='absent')).status_code == 403


def test_mobile_audio_sources_jobs_idempotency_and_revocation(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr(speech, 'ready', lambda: True)
    monkeypatch.setattr(voice, 'ready', lambda: True)
    owner, user, mobile, identity = paired_mobile()
    other, _ = account()
    file = owner.post('/api/files', files={'file':('Meeting.wav',wav(),'audio/wav')}).json()
    foreign = other.post('/api/files', files={'file':('Foreign.wav',wav(),'audio/wav')}).json()
    scopes(owner, identity, ['media','tasks','drive','artifacts'])
    listing = mobile.get('/api/media/library')
    assert listing.status_code == 200 and [r['id'] for r in listing.json()] == [file['id']]
    from test_native_tools import running, rpc
    from server import assistant_tools, native_tools
    probe = running(owner, user)
    probe['tool_device_id'] = identity
    with native_tools.binding(probe, lambda: None) as native:
        assert 'lumen_media_list' in {x['name'] for x in rpc(native, 'tools/list').json()['result']['tools']}
        response = rpc(native, 'tools/call', dict(name='lumen_media_list', arguments={}), 2).json()['result']
        assert not response.get('isError')
    result = assistant_tools.invoke(probe, 'lumen_media_list', {}, uuid4())
    assert [r['id'] for r in result] == [file['id']]
    assert mobile.get('/api/files/'+file['id']).status_code == 200
    assert mobile.get('/api/files/'+foreign['id']).status_code == 404
    assert mobile.get('/api/files/'+file['id']+'/content').content == wav()
    payload = dict(file_id=file['id'],language='auto',idempotency_key=str(uuid4()))
    task = mobile.post('/api/media/transcribe',json=payload)
    assert task.status_code == 200,task.text
    assert mobile.post('/api/media/transcribe',json=payload).json()['id'] == task.json()['id']
    assert other.get('/api/tasks/'+task.json()['id']).status_code == 404
    assert mobile.post('/api/media/transcribe',json=dict(payload,file_id=foreign['id'],idempotency_key=str(uuid4()))).status_code == 404
    with connection() as db:
        db.execute("UPDATE tasks SET result=repeat('x',3000000) WHERE id=%s",(task.json()['id'],))
    rows = mobile.get('/api/media/tasks')
    assert rows.status_code == 200 and len(rows.content)<4000
    assert 'result' not in rows.json()[0] and 'prompt' not in rows.json()[0]
    for mode in ('meeting','radio'):
        made = mobile.post('/api/media/script',json=dict(mode=mode,text='Explicit selected text',idempotency_key=str(uuid4())))
        assert made.status_code == 200, made.text
    spoken = mobile.post('/api/media/speak',json=dict(text='Read this',language='de',idempotency_key=str(uuid4())))
    assert spoken.status_code == 200,spoken.text
    assert mobile.post('/api/voice/setup',json={}).status_code == 403
    from test_voice import sample
    monkeypatch.setattr(voice, 'render', lambda *args: sample())
    monkeypatch.setattr(worker, 'respond', lambda *args: pytest.fail('TTS invoked a model'))
    worker.execute(UUID(spoken.json()['id']))
    completed = mobile.get('/api/tasks/'+spoken.json()['id']).json()
    assert completed['state'] == 'completed'
    artifact = completed['artifact_id']
    assert mobile.get('/api/files/'+artifact+'/content').content == sample()
    scopes(owner, identity, ['media','tasks','drive'])
    assert mobile.get('/api/files/'+artifact).status_code == 403
    scopes(owner, identity, ['media','tasks','artifacts'])
    assert mobile.get('/api/tasks/'+task.json()['id']).status_code == 403
    scopes(owner, identity, ['tasks','drive','artifacts'])
    assert mobile.get('/api/tasks/'+task.json()['id']).status_code == 403
    assert mobile.get('/api/media/library').status_code == 403
    assert all(r['kind'] not in ('transcription','speech','radio_script','meeting_summary') for r in mobile.get('/api/tasks').json())
    assert mobile.post('/api/tasks',json=dict(kind='radio_script',prompt='Bypass',idempotency_key=str(uuid4()))).status_code == 403
    monkeypatch.setattr(speech,'transcribe',lambda *args: pytest.fail('Revoked job reached transcription'))
    worker.execute(UUID(task.json()['id']))
    with connection() as db:
        assert db.execute('SELECT state FROM tasks WHERE id=%s',(task.json()['id'],)).fetchone()['state']=='failed'


def test_audio_area_does_not_grant_other_file_areas(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, _, mobile, identity = paired_mobile()
    file=owner.post('/api/files',files={'file':('Private.wav',wav(),'audio/wav')}).json()
    scopes(owner, identity, ['media','tasks'])
    assert mobile.get('/api/media/library').json() == []
    assert mobile.get('/api/files/'+file['id']).status_code == 403
    assert mobile.get('/api/files/'+file['id']+'/content').status_code == 403
    scopes(owner, identity, ['media','drive'])
    assert mobile.post('/api/media/script',json=dict(mode='radio',text='No tasks grant',idempotency_key=str(uuid4()))).status_code == 403
