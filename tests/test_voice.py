import io
import os
from pathlib import Path
import shutil
from uuid import uuid4
import wave
import pytest
import media_models as voice
import native_worker as task_execution
from test_auth import account


def sample():
    result = io.BytesIO()
    with wave.open(result, "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        output.writeframes(b"\0\0" * 2400)
    return result.getvalue()


@pytest.mark.skipif(
    not os.getenv("LUMEN_LIVE_VOICE_FIXTURE"), reason="Explicit pinned public TTS fixture required"
)
def test_real_offline_native_synthesis(monkeypatch, tmp_path):
    fixture = Path(os.environ["LUMEN_LIVE_VOICE_FIXTURE"]).resolve()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_TTS_BIN", str(fixture / "llama-tts"))
    voice.root().mkdir(parents=True)
    for name, _, _ in voice.MODELS:
        shutil.copyfile(fixture / name, voice.root() / name)
    a, u = account()
    response = a.post(
        "/api/media/speak",
        json={
                "text": "Guten Morgen. Deine Sicherung wurde erfolgreich abgeschlossen.",
            "language": "de",
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 200, response.text
    task_execution.execute(response.json()["id"])
    result = a.get("/api/tasks/" + response.json()["id"]).json()
    assert result["state"] == "completed", result["error"]
    raw = a.get("/api/files/" + result["artifact_id"] + "/content").content
    with wave.open(io.BytesIO(raw)) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 24000)
        assert 24000 < audio.getnframes() < 24000 * 21
        assert len(set(audio.readframes(audio.getnframes()))) > 100
    assert not list((tmp_path / "voice-jobs").iterdir())
    print(
        "PASS: native source-built offline TTS -> durable task -> real WAV artifact; private chunks removed."
    )


