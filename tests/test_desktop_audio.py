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
import native_worker as task_execution
from database import connection
from service_keys import cipher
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
    other, _ = account()
    assert other.get(path).status_code == 404
    plain = audio.owner.post('/api/files', files={'file': ('Note.txt', b'not audio', 'text/plain')}).json()
    assert audio.client.get('/api/media/recordings/' + plain['id'] + '/content').status_code == 404
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM files WHERE name=%s', ('Meeting.wav',)).fetchone()['n'] == 1
    assert not list((audio.root / 'scratch').iterdir())


def test_recording_bound_before_bytes_and_publication(audio):
    assert upload(audio, data=b'').status_code == 422
    assert audio.client.post('/api/media/recordings', params={'name': 'Meeting.wav', 'request_id': str(uuid4())},
                             content=wav(), headers={'Content-Type': 'text/plain'}).status_code == 415
    assert upload(audio, name='../Meeting.wav').status_code == 422
    with connection() as db:
        assert not db.execute('SELECT 1 FROM files').fetchone()
    # No size of its own: what the account may store bounds a recording.
    assert upload(audio, data=b'\0' * (64 * 1024**2 + 1)).status_code == 200
    assert not list((audio.root / 'scratch').iterdir())


def test_the_audio_window_starts_reads_and_cancels_its_own_script_and_no_other_task(audio):
    task, payload = script(audio)
    assert task['kind'] == 'assistant' and task['engine_trace']['audio'] == 'meeting'
    assert task['tool_device_id'] == audio.device['id']
    assert audio.client.post('/api/media/script', json=payload).json()['id'] == task['id']
    with connection() as db:
        # An ordinary task: no binding of its own, one start.
        assert not db.execute('SELECT 1 FROM audio_desktop_tasks').fetchone()
        assert db.execute('SELECT count(*) n FROM outbox').fetchone()['n'] == 1
    assert [row['id'] for row in audio.client.get('/api/media/tasks').json()] == [task['id']]
    for path in ('', '/history', '/events', '/tools'):
        response = audio.client.get('/api/tasks/' + task['id'] + path)
        assert response.status_code == 200, (path, response.text)
    cancelled = audio.client.post('/api/tasks/' + task['id'] + '/cancel', json={})
    assert cancelled.status_code == 200 and cancelled.json()['state'] == 'cancelled', cancelled.text
    other, _ = account()
    assert other.get('/api/tasks/' + task['id']).status_code == 404
    normal = audio.owner.post('/api/tasks', json={'prompt': 'General', 'idempotency_key': str(uuid4())}).json()
    assert audio.client.get('/api/tasks/' + normal['id']).status_code == 404
    assert audio.client.get('/api/tasks/' + normal['id'] + '/history').status_code == 404
    # Its continuation is a conversation of the person, not a job of the window.
    next_turn = audio.owner.post('/api/tasks', json={'prompt': 'Shorter', 'parent_id': task['id'], 'idempotency_key': str(uuid4())})
    assert next_turn.status_code == 200, next_turn.text
    assert audio.client.get('/api/tasks/' + next_turn.json()['id']).status_code == 404


def test_a_script_of_the_audio_window_runs_with_the_sources_its_device_may_read(audio, monkeypatch):
    note = audio.owner.post('/api/documents', json={'kind': 'note', 'title': 'Chosen', 'body': 'Chosen note', 'ai_allowed': True}).json()
    task, _ = script(audio, attachments=[{'id': note['id'], 'kind': 'note', 'revision': note['revision'], 'mode': 'reference'}])
    prompts = []

    def typed_on(body):
        with connection() as db:
            db.execute('UPDATE documents SET body=%s,revision=revision+1 WHERE id=%s', (body, note['id']))

    def respond(row, context, *args):
        prompts.append(context)
        typed_on('Chosen note, third version')
        return 'Synthetic summary'

    monkeypatch.setattr(task_execution, 'respond', respond)
    typed_on('Chosen note, second version')
    task_execution.execute(task['id'])
    done = audio.client.get('/api/tasks/' + task['id']).json()
    assert done['state'] == 'completed' and done['result'] == 'Synthetic summary', done
    # That somebody writes on in the note, before and while the job runs, takes neither the job nor its result away.
    assert 'Explicit note source, id ' + note['id'] in prompts[0]
    with connection() as db:
        db.execute('UPDATE documents SET ai_allowed=false,ai_override=false WHERE id=%s', (note['id'],))
    assert audio.client.get('/api/tasks/' + task['id']).status_code in (403, 404, 409)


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


@pytest.mark.parametrize('change', ['csrf', 'expired', 'grant'])
def test_audio_record_publication_needs_the_live_session(audio, change):
    if change == 'grant':
        scopes(audio.owner, audio.device, ['media'])
    elif change == 'expired':
        with connection() as db:
            db.execute("UPDATE sessions SET expires=clock_timestamp()-interval '1 second' WHERE csrf=%s", (audio.client.headers['X-Lumen-CSRF'],))
    else:
        audio.client.headers['X-Lumen-CSRF'] = 'incorrect'
    response = audio.client.post('/api/media/records', json={'id': str(uuid4()), 'mode': 'radio', 'title': 'Lumen Entwurf', 'text': 'Own source'})
    assert response.status_code in (401, 403), response.text
    with connection() as db:
        assert not db.execute('SELECT 1 FROM audio_records').fetchone()
        assert not db.execute('SELECT 1 FROM files').fetchone()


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
        assert db.execute('SELECT 1 FROM storage_gc').fetchone(), 'Uncommitted bytes need a GC marker'
