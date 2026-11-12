"""Completed media results remain bound to source, audience and device grants."""
from uuid import uuid4

from fastapi import HTTPException
import pytest

from server import assistant_tools
from server.db import connection
from test_auth import account
from test_speech import wav
from test_rust_audio import native_ready


@pytest.fixture
def result_case(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr('server.speech.ready', lambda: True)
    native_ready(monkeypatch)
    owner, user = account()
    upload = owner.post('/api/files', files={'file': ('recording.wav', wav(), 'audio/wav')})
    upload.raise_for_status()
    source = upload.json()
    response = owner.post('/api/media/transcribe', json=dict(file_id=source['id'], language='en', idempotency_key=str(uuid4())))
    response.raise_for_status()
    result = response.json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='A completed transcript' WHERE id=%s", (result['id'],))
    caller = dict(id=uuid4(), actor_id=user['id'], data_owner=user['data_owner'], attachments=[], context_ids=[], generation=1)
    return owner, user, source, result, caller


def read(caller, identity, offset=0):
    return assistant_tools.invoke(caller, 'lumen_media_result', dict(id=identity, offset=offset), uuid4())


def test_completed_transcript_has_bounded_result_and_source_receipt(result_case):
    _, user, _, result, caller = result_case
    value = read(caller, result['id'])
    assert value['state'] == 'completed' and value['text'] == 'A completed transcript'
    assert value['id'] == result['id'] and value['next_offset'] is None
    with connection(user['id']) as db:
        refs = assistant_tools.result_sources(db, caller, 'lumen_media_result', {'id': result['id']}, value)
        assistant_tools.checked_sources(db, dict(sources=[], source_revisions=refs), caller['data_owner'], user=user)
    assert refs == {'media_result:' + result['id']: True}


def test_result_rechecks_removed_recording_and_stored_receipt(result_case):
    owner, user, source, result, caller = result_case
    value = read(caller, result['id'])
    with connection(user['id']) as db:
        refs = assistant_tools.result_sources(db, caller, 'lumen_media_result', {'id': result['id']}, value)
    response = owner.patch('/api/files/' + source['id'], json=dict(
        name=source['name'], revision=source['revision'], folder_id=source['folder_id'], trashed=True))
    response.raise_for_status()
    with pytest.raises(HTTPException):
        read(caller, result['id'])
    with connection(user['id']) as db, pytest.raises(HTTPException):
        assistant_tools.checked_sources(db, dict(sources=[], source_revisions=refs), caller['data_owner'], user=user)


def test_unfinished_job_does_not_expose_partial_output(result_case):
    _, _, _, result, caller = result_case
    with connection() as db:
        db.execute("UPDATE tasks SET state='running',result='Unfinished text' WHERE id=%s", (result['id'],))
    value = read(caller, result['id'])
    assert value['state'] == 'running' and value['text'] == '' and value['next_offset'] is None


def test_foreign_or_nonmedia_task_is_not_a_media_result(result_case):
    _, _, _, result, caller = result_case
    _, foreign = account()
    with pytest.raises(HTTPException):
        read({**caller, 'id': uuid4(), 'actor_id': foreign['id'], 'data_owner': foreign['data_owner']}, result['id'])
    with connection() as db:
        db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (result['id'],))
    with pytest.raises(HTTPException):
        read(caller, result['id'])


def test_result_paginates_without_changing_source(result_case):
    _, _, _, result, caller = result_case
    text = 'Transcript line. ' * 1800
    with connection() as db:
        db.execute('UPDATE tasks SET result=%s WHERE id=%s', (text, result['id']))
    parts = []
    offset = 0
    while offset is not None:
        value = read(caller, result['id'], offset)
        parts.append(value['text'])
        offset = value['next_offset']
    assert ''.join(parts) == text and len(parts) == 3


def test_private_audio_does_not_enter_a_shared_answer(result_case):
    from server.data_ownership import DataOwner

    _, user, _, result, caller = result_case
    _, reader = account()
    project = uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,title,owner_id) VALUES(%s,'Shared output',%s)", (project, user['id']))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project, reader['id']))
    with pytest.raises(HTTPException):
        read({**caller, 'data_owner': DataOwner(user['id'], project)}, result['id'])


def test_mobile_needs_media_and_recording_grants(isolated_database, monkeypatch, tmp_path):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants

    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setattr('server.speech.ready', lambda: True)
    native_ready(monkeypatch)
    owner, user, _, phone = paired_mobile()
    source = owner.post('/api/files', files={'file': ('recording.wav', wav(), 'audio/wav')}).json()
    result = owner.post('/api/media/transcribe', json=dict(file_id=source['id'], language='en', idempotency_key=str(uuid4()))).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Transcript' WHERE id=%s", (result['id'],))
    caller = dict(id=uuid4(), actor_id=user['id'], data_owner=user['data_owner'], tool_device_id=phone,
                  attachments=[], context_ids=[], generation=1)
    grants(owner, phone, ['tasks', 'media', 'drive'])
    assert read(caller, result['id'])['text'] == 'Transcript'
    grants(owner, phone, ['tasks', 'media'])
    with pytest.raises(HTTPException):
        read(caller, result['id'])
    grants(owner, phone, ['tasks', 'drive'])
    with pytest.raises(HTTPException):
        read(caller, result['id'])
