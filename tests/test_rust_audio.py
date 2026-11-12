"""R21 native Audio availability: same DTOs and grants; synthetic models never run."""
import json

import pytest

from server import speech, voice
from server.speech_model import MODEL_SIZE
from server.voice_model import MODELS
from test_auth import account
from test_desktop_app_session import paired
from test_desktop_audio import connect, scopes
from test_mobile_scopes import paired_mobile
from test_rust_api import auth

pytestmark = pytest.mark.usefixtures('isolated_database')
PATHS = ('/api/speech/status', '/api/voice/status')


def python(module):
    return json.loads(json.dumps(module.status()))  # The former FastAPI JSON reply.


@pytest.fixture
def models(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path / 'data'))
    executable = tmp_path / 'no-inference'
    executable.write_text('#!/bin/sh\nexit 77\n')
    executable.chmod(0o700)
    monkeypatch.setenv('LUMEN_WHISPER_BIN', str(executable))
    monkeypatch.setenv('LUMEN_TTS_BIN', str(executable))
    return [(speech.model_path(), MODEL_SIZE)] + [(voice.root() / name, size) for name, size, _ in MODELS]


def install(paths, size=None):
    for path, expected in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('wb') as stream:
            stream.truncate(expected if size is None else size)


def test_status_matches_setup_reply_before_and_after_sparse_install(models, rust_server):
    owner, _ = account()
    for path in PATHS:
        assert rust_server.get(path).status_code == 401
        assert rust_server.head(path, headers=auth(owner)).status_code == 405
    native = [rust_server.get(path, headers=auth(owner)) for path in PATHS]
    assert [r.json() for r in native] == [python(speech), python(voice)]
    assert native[0].json()['ready'] is False and native[1].json()['ready'] is False
    install(models[:1], 1)  # A truncated model is never reported as ready.
    assert rust_server.get(PATHS[0], headers=auth(owner)).json()['ready'] is False
    install(models)
    speech_status, voice_status = (rust_server.get(path, headers=auth(owner)).json() for path in PATHS)
    assert speech_status == python(speech) and speech_status['ready'] is True
    assert voice_status == python(voice) and voice_status['ready'] is True
    assert set(voice_status) == {'ready', 'resources', 'engine', 'download_bytes', 'languages', 'local'}


def test_status_keeps_mobile_and_desktop_app_grants():
    owner, _, mobile, identity = paired_mobile()
    path = '/api/devices/' + identity + '/data-access'
    owner.put(path, json=dict(areas=['tasks'], revision=owner.get(path).json()['revision'])).raise_for_status()
    assert [mobile.get(p).status_code for p in PATHS] == [403, 403]
    owner.put(path, json=dict(areas=['tasks', 'media'], revision=owner.get(path).json()['revision'])).raise_for_status()
    assert [mobile.get(p).status_code for p in PATHS] == [200, 200]
    owner, user, device, native = paired()
    scopes(owner, device, ['media', 'tasks'])
    audio = connect(native, user, device)
    assert [audio.get(p).status_code for p in PATHS] == [200, 200]
    scopes(owner, device, ['tasks'])
    assert [audio.get(p).status_code for p in PATHS] == [403, 403]
