"""Audio model selection uses the existing account engine and bounded media authority."""
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import service_keys as engine
from database import connection
from database import DataOwner
from test_desktop_app_session import paired
from test_desktop_audio import connect
from test_mobile_scopes import paired_mobile
from test_rust_provider_models import runtime as runtime  # noqa: F401


MODELS = [
    {'id': 'synthetic/first', 'name': 'First synthetic model', 'provider': 'synthetic', 'free': False},
    {'id': 'synthetic/second', 'name': 'Second synthetic model', 'provider': 'synthetic', 'free': True},
]
NATIVE = ('fixture/one', 'other/two')  # Catalogue of the synthetic native provider runtime.


def scopes(owner, identity, areas):
    path = '/api/devices/' + identity + '/data-access'
    result = owner.put(path, json={'areas': areas, 'revision': owner.get(path).json()['revision']})
    assert result.status_code == 200, result.text




















@pytest.fixture(params=['desktop', 'mobile'])
def audio_session(request, isolated_database, monkeypatch, tmp_path):
    """An Audio Studio desktop session or a phone with the media and tasks areas."""
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    if request.param == 'desktop':
        owner, user, device, native = paired()
        identity = device['id']
        scopes(owner, identity, ['media', 'tasks'])
        client = connect(native, user, device)
    else:
        owner, user, client, identity = paired_mobile()
        scopes(owner, identity, ['media', 'tasks'])
    return SimpleNamespace(owner=owner, user=user, client=client, device_id=identity)


@pytest.fixture
def native_models(isolated_database, runtime, audio_session):
    """The native producer checks the real account catalogue of the synthetic provider runtime."""
    engine.store_provider(audio_session.user['id'], dict(provider='fixture', api_key='synthetic-only-key', model=NATIVE[0]))
    return audio_session


def processing_provider(session, provider='fixture'):
    secret = 'synthetic-key-never-public'
    engine.store_provider(session.user['id'], dict(provider=provider, api_key=secret, model=provider + '/one'))
    return secret










def test_processing_is_not_available_to_another_desktop_app(isolated_database, monkeypatch):
    from test_desktop_app_scopes import app_client

    _, user, device, native = paired()
    client = app_client(native, user, device, 'notes')
    assert client.get('/api/media/processing').status_code == 403


# Restored after the R26 cleanup: these tests exercise the native owner.

@pytest.mark.parametrize('mode,kind', [('meeting', 'meeting_summary'), ('radio', 'radio_script')])
def test_selected_model_is_persisted_replayed_and_bound_to_the_original_device(native_models, mode, kind):
    audio_session = native_models
    body = dict(mode=mode, text='Synthetic input', model=NATIVE[0], idempotency_key=str(uuid4()))
    created = audio_session.client.post('/api/media/script', json=body)
    assert created.status_code == 200, created.text
    task = created.json()
    assert task['model'] == NATIVE[0] and task['kind'] == kind
    assert audio_session.client.post('/api/media/script', json=body).json()['id'] == task['id']
    changed = audio_session.client.post('/api/media/script', json={**body, 'model': NATIVE[1]})
    assert changed.status_code == 409, changed.text
    with connection() as db:
        row = db.execute('SELECT * FROM tasks WHERE id=%s', (task['id'],)).fetchone()
        assert row['actor_id'] == UUID(str(audio_session.user['id']))
        assert row['tool_device_id'] == UUID(audio_session.device_id)
        assert row['model'] == NATIVE[0] and row['tools_enabled'] is False



@pytest.mark.parametrize('mode', ['meeting', 'radio'])
def test_unavailable_text_model_creates_no_audio_task(audio_session, mode):
    result = audio_session.client.post('/api/media/script', json=dict(
        mode=mode, text='Synthetic input', model='synthetic/unavailable', idempotency_key=str(uuid4())))
    assert result.status_code == 400, result.text
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()



def test_processing_projects_existing_account_models_without_secrets(isolated_database, runtime, audio_session):
    secret = processing_provider(audio_session)
    response = audio_session.client.get('/api/media/processing')
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body['transcription']) == {'ready', 'model', 'local', 'speakers'} and body['transcription']['speakers'] is False
    assert body['transcription']['model'] == 'small-q5_1' and body['transcription']['local'] is True
    assert body['generation'] == {'provider': 'fixture', 'model': 'fixture/one'}
    assert {row['id'] for row in body['models']} >= set(NATIVE)
    assert all(set(row) == {'id', 'name', 'provider'} for row in body['models'])
    assert secret not in response.text and 'api_key' not in response.text
    assert audio_session.client.get('/api/provider').status_code == 403
    assert audio_session.client.get('/api/provider/models').status_code == 403
    assert audio_session.client.post('/api/provider', json={}).status_code == 403



@pytest.mark.parametrize('change', ['grant', 'revoked', 'logout'])
def test_processing_needs_the_live_media_grant_before_provider_lookup(audio_session, change):
    if change == 'grant':
        scopes(audio_session.owner, audio_session.device_id, ['tasks'])
    elif change == 'revoked':
        with connection() as db:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (audio_session.device_id,))
    else:
        assert audio_session.client.post('/api/auth/logout').status_code == 200
    assert audio_session.client.get('/api/media/processing').status_code in (401, 403)



def test_processing_rechecks_cookie_expiry_after_slow_catalogue(isolated_database, runtime, audio_session):
    processing_provider(audio_session, 'slow')
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s",
                   (audio_session.client.headers['X-Lumen-CSRF'],))
    response = audio_session.client.get('/api/media/processing')
    assert response.status_code in (401, 403), response.text



def test_processing_failure_does_not_remove_the_audio_library(isolated_database, runtime, audio_session):
    secret = processing_provider(audio_session, 'malformed')
    result = audio_session.client.get('/api/media/processing')
    assert result.status_code == 502, result.text
    assert secret not in result.text
    library = audio_session.client.get('/api/media/library')
    assert library.status_code == 200 and library.json() == []



@pytest.mark.parametrize('audio_session', ['desktop'], indirect=True)
@pytest.mark.parametrize('original_model', [None, 'fixture/one'])
def test_audio_task_model_mutation_invalidates_the_original_contract(native_models, original_model):
    audio_session = native_models
    body = dict(mode='meeting', text='Synthetic input', model=original_model, idempotency_key=str(uuid4()))
    response = audio_session.client.post('/api/media/script', json=body)
    assert response.status_code == 200, response.text
    identity = response.json()['id']
    assert audio_session.client.get('/api/tasks/' + identity).status_code == 200
    with connection() as db:
        if original_model is None:
            unchanged = db.execute("""SELECT a.contract_hash=sha256(convert_to(jsonb_build_array(
                t.actor_id,lumen_data_key(t.data_owner),t.tool_device_id,t.kind,t.prompt,t.request_hash,t.idempotency_key,
                t.media_file,t.speech_language,t.context_ids,t.attachments)::text,'UTF8')) AS unchanged
                FROM tasks t JOIN audio_desktop_tasks a ON a.task_id=t.id WHERE t.id=%s""", (identity,)).fetchone()
            assert unchanged['unchanged'], 'Existing default-model task proofs must retain their original hash'
        db.execute('UPDATE tasks SET model=%s WHERE id=%s', (MODELS[1]['id'], identity))
    assert audio_session.client.get('/api/tasks/' + identity).status_code == 403
