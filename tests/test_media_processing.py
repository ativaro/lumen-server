"""Audio model selection uses the existing account engine and bounded media authority."""
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from server import engine, jobs, media, speech, voice
from server.db import connection
from server.data_ownership import DataOwner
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
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    if request.param == 'desktop':
        owner, user, device, native = paired()
        identity = device['id']
        scopes(owner, identity, ['media', 'tasks'])
        client = connect(native, user, device)
    else:
        owner, user, client, identity = paired_mobile()
        scopes(owner, identity, ['media', 'tasks'])
    monkeypatch.setattr(engine, 'models', lambda user: MODELS)
    return SimpleNamespace(owner=owner, user=user, client=client, device_id=identity)


@pytest.mark.parametrize('mode,kind', [('meeting', 'meeting_summary'), ('radio', 'radio_script')])
def test_script_forwards_the_optional_text_model(mode, kind, monkeypatch):
    monkeypatch.setattr(media, 'submit_media', lambda request, user: request.model_dump())
    result = media.script(media.Script(mode=mode, text='Synthetic input', model=MODELS[0]['id'],
                                       idempotency_key='selected-model'), user={'id': uuid4()})
    assert result['kind'] == kind
    assert result['model'] == MODELS[0]['id']
    default = media.script(media.Script(mode=mode, text='Synthetic input', idempotency_key='default-model'),
                           user={'id': uuid4()})
    assert default['model'] is None


@pytest.mark.parametrize('model', ['unqualified', 'synthetic/with space', 'synthetic/' + 'x' * 200])
def test_script_rejects_invalid_text_model_ids(model):
    with pytest.raises(ValidationError):
        media.Script(mode='radio', text='Synthetic input', model=model, idempotency_key='invalid-model')


def test_script_appends_a_bounded_explicit_user_instruction(monkeypatch):
    monkeypatch.setattr(media, 'submit_media', lambda request, user: request.model_dump())
    result = media.script(media.Script(mode='meeting', text='Synthetic source text',
                                       instruction='  Focus on the explicit decisions.  ',
                                       idempotency_key='instruction'), user={'id': uuid4()})
    assert 'Synthetic source text' in result['prompt']
    assert result['prompt'].endswith('Focus on the explicit decisions.')
    with pytest.raises(ValidationError):
        media.Script(mode='meeting', text='Synthetic input', instruction='x' * 2001,
                     idempotency_key='instruction-too-long')


def test_script_rejects_text_and_instruction_that_exceed_the_task_prompt_limit(monkeypatch):
    monkeypatch.setattr(media, 'submit_media', lambda *args: pytest.fail('Oversized prompt reached submit'))
    body = media.Script(mode='meeting', text='x' * 18000, instruction='y' * 2000,
                        idempotency_key='combined-limit')
    with pytest.raises(HTTPException) as denied:
        media.script(body, user={'id': uuid4()})
    assert denied.value.status_code == 422


@pytest.fixture
def native_models(audio_session, runtime):
    """The native producer checks the real account catalogue of the synthetic provider runtime."""
    engine.store_provider(audio_session.user['id'], dict(provider='fixture', api_key='synthetic-only-key', model=NATIVE[0]))
    return audio_session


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


@pytest.mark.parametrize('kind', ['transcription', 'speech'])
def test_text_model_cannot_replace_the_audio_codec(kind, isolated_database, monkeypatch):
    _, user, _, _ = paired()
    monkeypatch.setattr(engine, 'models', lambda user: MODELS)
    monkeypatch.setattr(speech, 'recording', lambda *args: None)
    monkeypatch.setattr(speech, 'ready', lambda: True)
    monkeypatch.setattr(voice, 'ready', lambda: True)
    monkeypatch.setattr(voice, 'resources', lambda: True)
    body = jobs.NewTask(prompt='Synthetic input', kind=kind, model=MODELS[0]['id'],
                        data_owner=DataOwner(user['id']), speech_language='de',
                        media_file=uuid4() if kind == 'transcription' else None,
                        idempotency_key=str(uuid4()))
    with pytest.raises(HTTPException) as denied:
        jobs.submit(body, user)
    assert denied.value.status_code == 400
    with connection() as db:
        assert not db.execute('SELECT 1 FROM tasks').fetchone()


def processing_models(monkeypatch, session, callback=lambda: None):
    secret = 'synthetic-key-never-public'

    def config(user_id):
        assert str(user_id) == str(session.user['id'])
        return {'provider': 'synthetic', 'model': MODELS[0]['id'], 'api_key': secret,
                'base_url': 'https://synthetic.invalid/v1', 'model_name': 'Configured model'}

    def models(user):
        assert str(user['id']) == str(session.user['id'])
        callback()
        return [dict(row, api_key=secret) for row in MODELS]

    monkeypatch.setattr(engine, 'load_config', config)
    monkeypatch.setattr(engine, 'models', models)
    monkeypatch.setattr(speech, 'ready', lambda: True)
    return secret


def test_processing_projects_existing_account_models_without_secrets(audio_session, monkeypatch):
    secret = processing_models(monkeypatch, audio_session)
    response = audio_session.client.get('/api/media/processing')
    assert response.status_code == 200, response.text
    assert response.json() == {
        'transcription': {'ready': True, 'model': 'small-q5_1', 'local': True},
        'generation': {'provider': 'synthetic', 'model': MODELS[0]['id']},
        'models': [{key: row[key] for key in ('id', 'name', 'provider')} for row in MODELS],
    }
    assert secret not in response.text and 'api_key' not in response.text
    assert audio_session.client.get('/api/provider').status_code == 403
    assert audio_session.client.get('/api/provider/models').status_code == 403
    assert audio_session.client.post('/api/provider', json={}).status_code == 403


@pytest.mark.parametrize('change', ['grant', 'revoked', 'logout'])
def test_processing_needs_the_live_media_grant_before_provider_lookup(audio_session, monkeypatch, change):
    processing_models(monkeypatch, audio_session,
                      lambda: pytest.fail('A revoked Audio session reached the account model catalogue'))
    if change == 'grant':
        scopes(audio_session.owner, audio_session.device_id, ['tasks'])
    elif change == 'revoked':
        with connection() as db:
            db.execute('UPDATE devices SET revoked=true WHERE id=%s', (audio_session.device_id,))
    else:
        assert audio_session.client.post('/api/auth/logout').status_code == 200
    assert audio_session.client.get('/api/media/processing').status_code in (401, 403)


def test_processing_rechecks_cookie_expiry_after_slow_catalogue(audio_session, monkeypatch):
    processing_models(monkeypatch, audio_session, lambda: Event().wait(1.05))
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '1 second' WHERE csrf=%s",
                   (audio_session.client.headers['X-Lumen-CSRF'],))
    response = audio_session.client.get('/api/media/processing')
    assert response.status_code == 403, response.text


def test_processing_failure_does_not_remove_the_audio_library(audio_session, monkeypatch):
    def unavailable(user):
        raise HTTPException(502, 'Synthetic catalogue unavailable')

    processing_models(monkeypatch, audio_session)
    monkeypatch.setattr(engine, 'models', unavailable)
    result = audio_session.client.get('/api/media/processing')
    assert result.status_code == 502, result.text
    assert 'synthetic-key-never-public' not in result.text
    library = audio_session.client.get('/api/media/library')
    assert library.status_code == 200 and library.json() == []


def test_processing_is_not_available_to_another_desktop_app(isolated_database, monkeypatch):
    from test_desktop_app_scopes import app_client

    _, user, device, native = paired()
    client = app_client(native, user, device, 'notes')
    monkeypatch.setattr(engine, 'models', lambda user: pytest.fail('A Notes session reached Audio models'))
    assert client.get('/api/media/processing').status_code == 403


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
                t.actor_id,coalesce(t.legacy_receipt_owner::text,lumen_data_key(t.data_owner)),t.tool_device_id,t.kind,t.prompt,t.request_hash,t.idempotency_key,
                t.media_file,t.speech_language,t.context_ids,t.attachments)::text,'UTF8')) AS unchanged
                FROM tasks t JOIN audio_desktop_tasks a ON a.task_id=t.id WHERE t.id=%s""", (identity,)).fetchone()
            assert unchanged['unchanged'], 'Existing default-model task proofs must retain their original hash'
        db.execute('UPDATE tasks SET model=%s WHERE id=%s', (MODELS[1]['id'], identity))
    assert audio_session.client.get('/api/tasks/' + identity).status_code == 403


def test_mcp_script_forwards_model_and_instruction(monkeypatch):
    from server import mcp, devices
    actor = {"id": uuid4()}
    checks = []
    monkeypatch.setattr(devices, "require", lambda user, capability: checks.append((user, capability)))
    monkeypatch.setattr(media, "script", lambda body, user: {"model": body.model, "instruction": body.instruction})
    token = mcp.caller.set(actor)
    try:
        result = mcp.lumen_media_script(request_id="synthetic-mcp", mode="meeting", text="Synthetic text",
                                        model=MODELS[0]["id"], instruction="Focus on decisions.")
    finally:
        mcp.caller.reset(token)
    assert result == {"model": MODELS[0]["id"], "instruction": "Focus on decisions."}
    assert checks == [(actor, "tasks")]
