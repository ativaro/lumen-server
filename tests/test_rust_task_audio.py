"""Native admission only: sparse availability fixtures must never run inference."""
from uuid import uuid4

import pytest

import task_oracle as jobs
import media_models as speech
import media_models as voice
from database import DataOwner
from database import connection
from media_models import MODEL_SIZE
from media_models import MODELS
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body
from test_speech import wav


@pytest.fixture
def configured(request, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    executable = tmp_path / "no-inference"
    executable.write_text("#!/bin/sh\nexit 77\n")
    executable.chmod(0o700)
    monkeypatch.setenv("LUMEN_WHISPER_BIN", str(executable))
    monkeypatch.setenv("LUMEN_TTS_BIN", str(executable))
    paths = [(speech.model_path(), MODEL_SIZE)] + [(voice.root() / name, size) for name, size, _ in MODELS]
    for path, size in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("wb") as stream:
            stream.truncate(size)
    return request.getfixturevalue("rust_server")


@pytest.mark.parametrize("kind", ["transcription", "speech", "radio_script", "meeting_summary", "household_check"])
def test_native_typed_task_matches_original_receipt(configured, kind):
    owner, user = account()
    extra = {"speech_language": "de"} if kind in ("transcription", "speech") else {}
    if kind == "transcription":
        uploaded = owner.post("/api/files", files={"file": ("selected.wav", wav(), "audio/wav")}).json()
        extra["media_file"] = uploaded["id"]
    request = body(kind=kind, **extra)
    response = configured.post("/api/tasks", headers=auth(owner), json=request)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["request_hash"] == jobs.request_fingerprint(jobs.NewTask(**request, data_owner=DataOwner(user["id"])))
    assert not task["tools_enabled"]
    assert configured.post("/api/tasks", headers=auth(owner), json=request).json()["id"] == task["id"]


def test_native_transcription_availability_type_foreign_and_changed_language(configured):
    owner, user = account()
    other, _ = account()
    uploaded = owner.post("/api/files", files={"file": ("recording.wav", wav(), "audio/wav")}).json()
    request = body(kind="transcription", media_file=uploaded["id"], speech_language="de")
    assert configured.post("/api/tasks", headers=auth(other), json=request).status_code == 404
    with speech.model_path().open("r+b") as stream:
        stream.truncate(1)
    assert configured.post("/api/tasks", headers=auth(owner), json=request).status_code == 503
    with speech.model_path().open("r+b") as stream:
        stream.truncate(MODEL_SIZE)
    response = configured.post("/api/tasks", headers=auth(owner), json=request)
    assert response.status_code == 200, response.text
    assert configured.post("/api/tasks", headers=auth(owner), json={**request, "speech_language": "en"}).status_code == 409
    text = owner.post("/api/files", files={"file": ("text.txt", b"Not audio", "text/plain")}).json()
    assert configured.post("/api/tasks", headers=auth(owner), json=body(kind="transcription", media_file=text["id"])).status_code == 400
    # Any Audio Studio format is admitted; the worker converts it.
    sound = owner.post("/api/files", files={"file": ("recording.mp3", b"ID3 synthetic", "audio/mpeg")}).json()
    admitted = configured.post("/api/tasks", headers=auth(owner), json=body(kind="transcription", media_file=sound["id"], speech_language="de"))
    assert admitted.status_code == 200, admitted.text


@pytest.mark.parametrize("kind", ["radio_script", "meeting_summary"])
def test_native_audio_context_ids_require_notes(configured, kind):
    owner, _ = account()
    note = owner.post("/api/documents", json={"kind":"note", "title":"Selected", "body":"Only this", "ai_allowed":True}).json()
    response = configured.post("/api/tasks", headers=auth(owner), json=body(kind=kind, context_ids=[note["id"]]))
    assert response.status_code == 200, response.text
    memory = owner.post("/api/documents", json={"kind":"memory", "title":"Memory", "body":"Not a note", "ai_allowed":True}).json()
    denied = configured.post("/api/tasks", headers=auth(owner), json=body(kind=kind, context_ids=[memory["id"]]))
    assert denied.status_code == 403, denied.text


def test_native_audio_mobile_requires_current_audio_and_file_grants(configured):
    from test_mobile_scopes import paired_mobile
    owner, user, mobile, device = paired_mobile()
    uploaded = owner.post("/api/files", files={"file": ("recording.wav", wav(), "audio/wav")}).json()
    request = body(kind="transcription", media_file=uploaded["id"])
    response = configured.post("/api/tasks", headers=auth(mobile), json=request)
    assert response.status_code == 200, response.text
    path = "/api/devices/" + str(device) + "/data-access"
    current = owner.get(path).json()
    assert owner.put(path, json={"revision":current["revision"], "areas":["tasks", "drive"]}).status_code == 200
    assert configured.post("/api/tasks", headers=auth(mobile), json=body(kind="transcription", media_file=uploaded["id"])).status_code == 403
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s", (user["id"],)).fetchone()["n"] == 1


@pytest.mark.parametrize("changes", [{"kind":"speech", "speech_language":"auto"}, {"kind":"speech", "speech_language":"de", "prompt":" "}, {"kind":"speech", "speech_language":"de", "prompt":"a"*18001}, {"kind":"speech", "speech_language":"de", "parent_id":str(uuid4())}, {"kind":"transcription"}, {"kind":"household_check", "context_ids":[str(uuid4())]}, {"kind":"meeting_summary", "target":str(uuid4())}])
def test_native_typed_task_invalid_combinations_do_not_queue(configured, changes):
    owner, user = account()
    response = configured.post("/api/tasks", headers=auth(owner), json=body(**changes))
    assert response.status_code == 400, response.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s", (user["id"],)).fetchone()["n"] == 0
