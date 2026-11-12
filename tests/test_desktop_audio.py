"""Real paired Audio sessions, file publication and server workers; synthetic input only."""
import json
import os
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from server import audio_app_access, speech, voice, worker
from server.db import connection
from server.engine import cipher
from test_auth import account
from test_desktop_app_scopes import app_ticket
from test_desktop_app_session import paired, web, EXCHANGE
from test_speech import wav
from test_rust_audio import native_data as native_data  # noqa: F401


def scopes(owner, device, areas):
    path = '/api/devices/' + device['id'] + '/data-access'
    result = owner.put(path, json={'areas': areas, 'revision': owner.get(path).json()['revision']})
    result.raise_for_status()


def connect(native, user, device):
    client = web()
    response = client.post(EXCHANGE, json=app_ticket(native, user, device, 'audio'))
    assert response.status_code == 200, response.text
    assert response.json()['app'] == 'audio' and response.json()['access'] == 'read_write'
    client.headers['X-Lumen-CSRF'] = response.json()['csrf']
    return client


@pytest.fixture
def audio(isolated_database, monkeypatch):
    owner, user, device, native = paired()
    scopes(owner, device, ['media', 'tasks', 'drive', 'artifacts', 'memory'])
    root = Path(tempfile.mkdtemp(dir=os.environ['LUMEN_TEST_SOURCE_OBJECTS']))
    try:
        (root / '.lumen-storage').write_text('audio-fixture')
        (root / 'scratch').mkdir()
        monkeypatch.setenv('LUMEN_COMPOSE_SCRATCH', str(root / 'scratch'))
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps({'audio-fixture': {'path': str(root), 'marker': 'audio-fixture'}}))
        target = str(uuid4())
        with connection() as db:
            db.execute("""INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent)
                VALUES(%s,'Audio synthetic store','filesystem',%s,clock_timestamp(),0,0)""",
                (target, cipher().encrypt(json.dumps({'root': 'audio-fixture'}).encode()).decode()))
            for category in ('data', 'app_data'):
                db.execute('INSERT INTO storage_classes VALUES(%s,%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id', (category, target))
        yield SimpleNamespace(owner=owner, user=user, device=device, native=native,
                              client=connect(native, user, device), root=root)
    finally:
        shutil.rmtree(root)


def upload(audio, name='Meeting.wav', data=None, key=None):
    return audio.client.post('/api/media/recordings', params={'name': name, 'request_id': str(key or uuid4())},
                             content=wav() if data is None else data, headers={'Content-Type': 'audio/wav'})


def script(audio, **extra):
    body = {'mode': 'meeting', 'text': 'A synthetic transcript.', 'idempotency_key': str(uuid4()), **extra}
    result = audio.client.post('/api/media/script', json=body)
    assert result.status_code == 200, result.text
    return result.json(), body


def test_audio_real_session_has_no_global_routes_and_normal_browser_remains_usable(audio):
    profile = audio.client.get('/api/me').json()['user']
    assert profile['capabilities'] == ['media'] and not profile['admin']
    for path in ('/api/tasks', '/api/files', '/api/documents', '/api/code-library', '/api/project-collections', '/api/devices'):
        assert audio.client.get(path).status_code == 403, path
    assert audio.client.post('/api/tasks', json={'prompt': 'Bypass', 'idempotency_key': str(uuid4())}).status_code == 403
    assert audio.client.post('/api/voice/setup', json={}).status_code == 403
    assert audio.client.post('/api/speech/setup', json={}).status_code == 403
    assert audio.client.get('/api/speech/status').status_code == 200
    assert audio.client.get('/api/voice/status').status_code == 200
    assert audio.owner.get('/api/media/library').status_code == 200
    assert audio.owner.post('/api/media/script', json={'mode': 'radio', 'text': 'Browser input', 'idempotency_key': str(uuid4())}).status_code == 200


def test_typed_recording_upload_replay_range_content_and_isolation(audio):
    key = uuid4()
    response = upload(audio, key=key)
    assert response.status_code == 200, response.text
    row = response.json()
    assert audio.client.get('/api/media/recordings/' + row['id']).json()['id'] == row['id']
    assert upload(audio, key=key).json()['id'] == row['id']
    path = '/api/media/recordings/' + row['id'] + '/content'
    assert audio.client.get(path).content == wav()
    part = audio.client.get(path, headers={'Range': 'bytes=0-15'})
    assert part.status_code == 206 and part.content == wav()[:16]
    assert audio.client.get('/api/files/' + row['id'] + '/content').status_code == 403
    assert [r['id'] for r in audio.client.get('/api/media/library').json()] == [row['id']]
    assert audio.client.get('/api/media/library', params={'name': 'absent.wav'}).json() == []
    other, _ = account()
    assert other.get(path).status_code == 404
    plain = audio.owner.post('/api/files', files={'file': ('Note.txt', b'not audio', 'text/plain')}).json()
    assert audio.client.get('/api/media/recordings/' + plain['id'] + '/content').status_code == 404
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files WHERE name=%s', ('Meeting.wav',)).fetchone()['n'] == 1
    assert not list((audio.root / 'scratch').iterdir())


def test_recording_bound_before_bytes_and_after_publication(audio, monkeypatch):
    from server import media, storage
    monkeypatch.setattr(media, 'MAX_RECORDING', 32)
    assert upload(audio).status_code == 413
    monkeypatch.setattr(media, 'MAX_RECORDING', 64 * 1024**2)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '2 seconds' WHERE csrf=%s",
                   (audio.client.headers['X-Lumen-CSRF'],))
    actual = storage.Objects.put
    def expire(store, key, source):
        result = actual(store, key, source)
        from threading import Event
        Event().wait(2.1)
        return result
    monkeypatch.setattr(storage.Objects, 'put', expire)
    assert upload(audio).status_code == 403
    with connection() as db:
        assert not db.execute('SELECT 1 FROM files').fetchone()
        assert db.execute('SELECT 1 FROM storage_gc').fetchone(), 'Uncommitted bytes need a GC marker'
    assert not list((audio.root / 'scratch').iterdir())


def test_media_task_immutable_replay_worker_and_cancel(audio, monkeypatch):
    from server.jobs import get_task
    from test_desktop_compose_pause import principal
    task, payload = script(audio)
    assert audio.client.post('/api/media/script', json=payload).json()['id'] == task['id']
    with connection() as db:
        proof = db.execute('SELECT * FROM audio_desktop_tasks').fetchone()
        assert str(proof['device_id']) == audio.device['id']
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
    assert audio.client.get('/api/tasks/' + task['id']).status_code == 200
    cancelled = audio.client.post('/api/tasks/' + task['id'] + '/cancel', json={})
    assert cancelled.status_code == 200 and cancelled.json()['state'] == 'cancelled'
    other, _ = account()
    assert other.get('/api/tasks/' + task['id']).status_code == 404
    normal = audio.owner.post('/api/tasks', json={'prompt': 'General', 'idempotency_key': str(uuid4())}).json()
    assert audio.client.get('/api/tasks/' + normal['id']).status_code == 404
    assert audio.client.get('/api/tasks/' + normal['id'] + '/history').status_code == 404
    actor = principal(audio.client)
    with connection(audio.user['id']) as db:
        assert get_task(UUID(task['id']), actor, transaction=db)['state'] == 'cancelled'


def test_transcription_and_speech_real_worker_results_survive_window_logout(audio, monkeypatch, native_data):
    from test_voice import sample
    monkeypatch.setattr(speech, 'ready', lambda: True)
    monkeypatch.setattr(speech, 'transcribe', lambda task, check, progress: (check(), 'Synthetic transcript')[1])
    monkeypatch.setattr(voice, 'ready', lambda: True)
    monkeypatch.setattr(voice, 'resources', lambda: {'ready': True})
    monkeypatch.setattr(voice, 'render', lambda *args: sample())
    monkeypatch.setattr(worker, 'respond', lambda *args: pytest.fail('Speech must not invoke an LLM'))
    recording = upload(audio).json()
    job = audio.client.post('/api/media/transcribe', json={'file_id': recording['id'], 'idempotency_key': str(uuid4())})
    assert job.status_code == 200, job.text
    spoken = audio.client.post('/api/media/speak', json={'text': 'Synthetic words', 'language': 'en', 'idempotency_key': str(uuid4())})
    assert spoken.status_code == 200, spoken.text
    audio.client.post('/api/auth/logout').raise_for_status()
    for task in (job.json(), spoken.json()):
        worker.execute(UUID(task['id']))
        done = audio.owner.get('/api/tasks/' + task['id'])
        assert done.status_code == 200 and done.json()['state'] == 'completed', done.text
    audio.client = connect(audio.native, audio.user, audio.device)
    transcript = audio.client.get('/api/tasks/' + job.json()['id']).json()
    assert transcript['result'] == 'Synthetic transcript'
    voice_job = audio.client.get('/api/tasks/' + spoken.json()['id']).json()
    assert audio.client.get('/api/media/recordings/' + voice_job['artifact_id'] + '/content').content == sample()


@pytest.mark.parametrize('change', ['revision', 'revoked', 'contract'])
def test_original_audio_worker_authority_cannot_be_regranted_or_mutated(audio, change):
    task, _ = script(audio)
    with connection() as db:
        if change == 'contract':
            db.execute("UPDATE tasks SET prompt='Different instruction' WHERE id=%s", (task['id'],))
        elif change == 'revision':
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (audio.device['id'],))
        else:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (audio.device['id'],))
    with pytest.raises(HTTPException):
        with connection(audio.user['id']) as db:
            audio_app_access.task_guard(db, UUID(task['id']))


def test_context_picker_and_reference_revision_remain_real_granted_sources(audio):
    note = audio.owner.post('/api/documents', json={'title': 'Audio notes', 'body': 'Selected source', 'ai_allowed': True}).json()
    resolved = audio.client.get('/api/media/sources/' + note['id'], params={'kind': 'note'})
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()['revision'] == note['revision'] and resolved.json()['readable'] is True and 'text' not in resolved.json() and 'body' not in resolved.json()
    ref = {'id': note['id'], 'kind': 'note', 'revision': note['revision'], 'mode': 'reference'}
    assert audio.client.post('/api/context/preview', json=ref).status_code == 200
    assert note['id'] in [row['id'] for row in audio.client.get('/api/context/sources').json()['items']]
    task, _ = script(audio, text='', attachments=[ref])
    audio.owner.patch('/api/documents/' + note['id'], json={'title': 'Updated', 'body': 'Changed source', 'revision': note['revision'], 'ai_allowed': True}).raise_for_status()
    with pytest.raises(HTTPException) as error:
        with connection(audio.user['id']) as db:
            audio_app_access.task_guard(db, UUID(task['id']))
    assert error.value.status_code == 409
    assert audio.client.get('/api/media/tasks').json() == [], 'A stale reference must not block the entire Audio view'
    scopes(audio.owner, audio.device, ['media', 'tasks'])
    audio.client = connect(audio.native, audio.user, audio.device)
    assert audio.client.get('/api/context/sources').json()['items'] == []
    assert audio.client.post('/api/context/preview', json=ref).status_code == 403


def test_audio_native_result_rechecks_recording_grants(audio, monkeypatch, native_data):
    from server import assistant_tools
    from test_native_tools import running

    monkeypatch.setattr(speech, 'ready', lambda: True)
    recording_response = upload(audio)
    assert recording_response.status_code == 200, recording_response.text
    recording = recording_response.json()
    response = audio.client.post('/api/media/transcribe', json=dict(
        file_id=recording['id'], language='en', idempotency_key=str(uuid4())))
    response.raise_for_status()
    task = response.json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Verified transcript' WHERE id=%s", (task['id'],))
    parent = running(audio.owner, audio.user)
    parent['tool_device_id'] = UUID(audio.device['id'])
    value = assistant_tools.invoke(parent, 'lumen_media_result', {'id': task['id']}, uuid4())
    assert value['text'] == 'Verified transcript'
    scopes(audio.owner, audio.device, ['media', 'tasks'])
    with pytest.raises(HTTPException):
        assistant_tools.invoke(parent, 'lumen_media_result', {'id': task['id']}, uuid4())


def test_audio_native_mcp_producers_use_the_same_jobs_and_grants(audio, monkeypatch, native_data):
    from server import assistant_tools, native_tools
    from test_native_tools import running, rpc
    monkeypatch.setattr(speech, 'ready', lambda: True)
    monkeypatch.setattr(voice, 'ready', lambda: True)
    monkeypatch.setattr(voice, 'resources', lambda: True)
    recording = upload(audio).json()
    parent = running(audio.owner, audio.user)
    with connection() as db:
        db.execute('UPDATE tasks SET tool_device_id=%s WHERE id=%s', (audio.device['id'], parent['id']))
    parent['tool_device_id'] = UUID(audio.device['id'])
    names = {'lumen_media_script', 'lumen_media_transcribe', 'lumen_media_speak'}
    with native_tools.binding(parent, lambda: None) as native:
        assert names <= {row['name'] for row in rpc(native, 'tools/list').json()['result']['tools']}
        for index, (name, args) in enumerate((
            ('lumen_media_script', {'mode': 'radio', 'text': 'Synthetic selected text'}),
            ('lumen_media_transcribe', {'file_id': recording['id']}),
            ('lumen_media_speak', {'text': 'Selected words', 'language': 'en'}),
        ), 2):
            response = rpc(native, 'tools/call', {'name': name, 'arguments': args}, index).json()['result']
            assert not response.get('isError'), response
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM audio_desktop_tasks').fetchone()['n'] == 3
        assert db.execute('SELECT count(*) n FROM assistant_tool_calls WHERE task_id=%s', (parent['id'],)).fetchone()['n'] == 3
    scopes(audio.owner, audio.device, ['tasks'])
    assert not names.intersection(row['name'] for row in assistant_tools.catalogue(parent))


@pytest.mark.parametrize('change', ['csrf', 'origin', 'grant', 'expired'])
def test_audio_session_and_upload_fail_closed(audio, change):
    if change == 'grant':
        scopes(audio.owner, audio.device, ['tasks'])
    elif change == 'expired':
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (audio.client.headers['X-Lumen-CSRF'],))
    else:
        audio.client.headers['X-Lumen-CSRF' if change == 'csrf' else 'Origin'] = 'incorrect'
    assert upload(audio).status_code in (401, 403)
    with connection() as db:
        assert not db.execute('SELECT 1 FROM files').fetchone()
    assert not list((audio.root / 'scratch').iterdir())


def test_audio_records_persist_account_payload_without_starting_jobs_and_restore(audio):
    identity = str(uuid4())
    body = {'id': identity, 'title': 'Lumen Agenda', 'mode': 'meeting', 'text': 'test\n\n\n\n\ntest1', 'attachments': []}
    created = audio.client.post('/api/media/records', json=body)
    assert created.status_code == 200, created.text
    assert created.json()['id'] == identity and created.json()['revision'] == 1
    assert audio.client.post('/api/media/records', json=body).json()['id'] == identity
    assert audio.owner.get('/api/media/records/' + identity).json()['text'] == body['text']
    assert audio.client.post('/api/media/records', json={**body, 'text': 'Different request'}).status_code == 409
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone(), 'Saving must not submit an AI task'
        payload = db.execute('SELECT f.* FROM files f JOIN audio_records a ON a.payload_id=f.id').fetchone()
        assert payload['purpose'] == 'context'
        assert payload['storage_target'] == db.execute("SELECT target_id FROM storage_classes WHERE name='app_data'").fetchone()['target_id']
        assert db.execute('SELECT count(*) n FROM files').fetchone()['n'] == 1, 'Replay rewrote the payload'
    other, _ = account()
    assert other.get('/api/media/records/' + identity).status_code == 404
    assert other.get('/api/media/records').json() == []
    edit = {'title': 'Lumen Agenda ergänzt', 'mode': 'meeting', 'text': 'Edited\n\n\ncontent', 'attachments': [], 'revision': 1}
    changed = audio.client.put('/api/media/records/' + identity, json=edit)
    assert changed.status_code == 200, changed.text
    assert changed.json()['revision'] == 2 and changed.json()['text'] == edit['text']
    assert audio.client.put('/api/media/records/' + identity, json=edit).status_code == 409
    assert other.put('/api/media/records/' + identity, json={**edit, 'revision': 2}).status_code == 404
    path = '/api/media/records/' + identity + '/archive'
    assert audio.client.patch(path, json={'revision': 2, 'archived': True}).json()['revision'] == 3
    assert audio.client.get('/api/media/records').json() == []
    assert audio.client.get('/api/media/records?archived=true').json()[0]['id'] == identity
    assert audio.client.put('/api/media/records/' + identity, json={**edit, 'revision': 3}).status_code == 409
    assert audio.client.patch(path, json={'revision': 3, 'archived': False}).json()['revision'] == 4
    restored = audio.client.get('/api/media/records/' + identity)
    assert restored.status_code == 200 and restored.json()['text'] == edit['text'] and restored.json()['revision'] == 4
    assert other.patch(path, json={'revision': 4, 'archived': True}).status_code == 404
    assert audio.client.delete('/api/media/records/' + identity).status_code == 405


def test_audio_record_publication_rechecks_live_cookie_and_keeps_gc_receipt(audio, monkeypatch):
    from threading import Event
    from server import storage
    actual = storage.Objects.put
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '2 seconds' WHERE csrf=%s", (audio.client.headers['X-Lumen-CSRF'],))
    def delayed(store, *args, **kwargs):
        result = actual(store, *args, **kwargs)
        Event().wait(2.1)
        return result
    monkeypatch.setattr(storage.Objects, 'put', delayed)
    response = audio.client.post('/api/media/records', json={'id': str(uuid4()), 'mode': 'radio', 'title': 'Lumen Entwurf', 'text': 'Own source'})
    assert response.status_code == 403, response.text
    with connection() as db:
        assert not db.execute('SELECT 1 FROM audio_records').fetchone()
        assert not db.execute('SELECT 1 FROM files').fetchone()
        assert db.execute('SELECT 1 FROM storage_gc').fetchone()


def test_audio_record_sources_and_payload_budget_fail_closed(audio):
    note = audio.owner.post('/api/documents', json={'title': 'Private note', 'body': 'Secret', 'ai_allowed': False}).json()
    body = {'id': str(uuid4()), 'title': 'Lumen Quellen', 'mode': 'radio', 'attachments': [
        {'kind': 'note', 'id': note['id'], 'revision': note['revision'], 'mode': 'reference'}]}
    assert audio.client.post('/api/media/records', json=body).status_code == 403
    with connection() as db:
        db.execute("UPDATE storage_targets SET budget_bytes=1048576 WHERE id=(SELECT target_id FROM storage_classes WHERE name='app_data')")
    audio.owner.post('/api/files', files={'file': ('Budget.bin', b'x' * (1048576 - 50), 'application/octet-stream')}).raise_for_status()
    response = audio.client.post('/api/media/records', json={**body, 'attachments': [], 'text': 'Within input limit, beyond configured storage budget'})
    assert response.status_code == 507, response.text
    with connection() as db:
        assert not db.execute('SELECT 1 FROM audio_records').fetchone()
