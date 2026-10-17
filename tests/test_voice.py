import io
import os
from pathlib import Path
import shutil
from uuid import uuid4
import wave
import pytest
from server import voice, worker
from test_auth import account


def sample():
    result = io.BytesIO()
    with wave.open(result, "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        output.writeframes(b"\0\0" * 2400)
    return result.getvalue()


def test_voice_task_ownership_replay_artifact_and_boundaries(monkeypatch, tmp_path):
    a, u = account()
    b, _ = account()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    body = {
        "text": "Guten Morgen. Files und Vault sind bereit.",
        "language": "de",
        "idempotency_key": str(uuid4()),
    }
    assert a.post("/api/media/speak", json=body).status_code == 503
    assert a.post("/api/voice/setup", json={}).status_code == 403
    monkeypatch.setattr(voice, "ready", lambda: True)
    monkeypatch.setattr(voice, "resources", lambda: True)
    # Historical scope fields are ignored; they cannot select another account.
    foreign = b.post("/api/media/speak", json={**body, "workspace_id": str(u["workspace_id"])})
    assert foreign.status_code == 200
    assert a.get("/api/tasks/" + foreign.json()["id"]).status_code == 404
    assert a.post("/api/media/speak", json={**body, "language": "auto"}).status_code == 422
    assert a.post("/api/media/speak", json={**body, "text": " "}).status_code == 400
    created = a.post("/api/media/speak", json=body)
    assert created.status_code == 200, created.text
    identity = created.json()["id"]
    assert a.post("/api/media/speak", json=body).json()["id"] == identity
    assert a.post("/api/media/speak", json={**body, "language": "en"}).status_code == 409
    assert (
        a.post(
            "/api/tasks",
            json={
                "prompt": "text",
                "kind": "speech",
                "speech_language": "de",
                "context_ids": [str(uuid4())],
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 400
    )

    def render(task, check, progress):
        check()
        assert task["prompt"] == body["text"] and task["speech_language"] == "de"
        return sample()

    monkeypatch.setattr(voice, "render", render)
    monkeypatch.setattr(worker, "respond", lambda *a: pytest.fail("TTS sent text to an LLM"))
    worker.execute(identity)
    task = a.get("/api/tasks/" + identity).json()
    assert task["state"] == "completed", task["error"]
    artifact = task["artifact_id"]
    assert a.get("/api/files/" + artifact + "/content").content == sample()
    assert b.get("/api/files/" + artifact + "/content").status_code == 404
    assert a.get("/api/files?workspace=" + str(u["workspace_id"])).json() == []
    files = a.get("/api/media/library?workspace=" + str(u["workspace_id"])).json()
    assert len(files) == 1 and files[0]["mime"] == "audio/wav" and files[0]["name"].endswith(".wav")
    worker.execute(identity)
    assert len(a.get("/api/media/library?workspace=" + str(u["workspace_id"])).json()) == 1
    assert a.get("/api/files/" + artifact).json()["purpose"] == "task_result"
    for text in ["日" * 225, "Hello " * 50, "Ein längerer Text. Noch ein Satz."]:
        pieces = voice.chunks(text)
        assert all(0 < len(part) <= 100 for part in pieces)
        assert "".join("".join(pieces).split()) == "".join(text.split())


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
    worker.execute(response.json()["id"])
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


def test_voice_download_atomic_and_mcp_scoped(monkeypatch, tmp_path):
    import hashlib
    from fastapi import HTTPException
    from server import speech
    from server.devices import token_user
    from server.mcp import caller, lumen_speak

    path = tmp_path / "model"
    path.write_bytes(b"previous valid model")
    monkeypatch.setattr(speech, "urlopen", lambda *a, **k: io.BytesIO(b"model"))
    expected = hashlib.sha256(b"model").hexdigest()
    with pytest.raises(HTTPException):
        speech.install_model(path, "fixed-upstream", 5, "wrong", lambda: None)
    assert path.read_bytes() == b"previous valid model" and not list(tmp_path.glob(".download-*"))

    def revoked():
        raise HTTPException(403, "Revoked")

    with pytest.raises(HTTPException):
        speech.install_model(path, "fixed-upstream", 5, expected, revoked)
    assert path.read_bytes() == b"previous valid model"
    speech.install_model(path, "fixed-upstream", 5, expected, lambda: None)
    assert path.read_bytes() == b"model"
    a, _ = account()
    device = a.post("/api/devices", json={"name": "Backup only", "capabilities": ["backup"]}).json()
    marker = caller.set(token_user(device["token"]))
    try:
        with pytest.raises(HTTPException) as denied:
            lumen_speak(str(uuid4()), "Explicit text", "en")
        assert denied.value.status_code == 403
        a.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]})
        monkeypatch.setattr(voice, "ready", lambda: True)
        monkeypatch.setattr(voice, "resources", lambda: True)
        task = lumen_speak(str(uuid4()), "Explicit text", "en")
        assert task["kind"] == "speech"
        a.delete("/api/devices/" + device["id"])
        with pytest.raises(HTTPException):
            lumen_speak(str(uuid4()), "Explicit text", "en")
    finally:
        caller.reset(marker)


def test_voice_cancel_kills_offline_child_and_cleans_chunks(monkeypatch, tmp_path):
    import hashlib
    import json
    import time

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setattr(voice, "resources", lambda: True)
    monkeypatch.setattr(
        voice,
        "MODELS",
        (("one", 1, hashlib.sha256(b"x").hexdigest()), ("two", 1, hashlib.sha256(b"x").hexdigest())),
    )
    voice.root().mkdir()
    for name in ("one", "two"):
        (voice.root() / name).write_bytes(b"x")
    secret = tmp_path / "other-user"
    secret.write_text("Private synthetic content")
    executable = tmp_path / "fake-voice"
    executable.write_text(
        "#!/usr/bin/python3\nimport os,socket,time,json\nfrom pathlib import Path\nproof={}\ntry: socket.socket(); proof['network']=True\nexcept PermissionError: proof['network']=False\ntry: open("
        + repr(str(secret))
        + ").read(); proof['other']=True\nexcept PermissionError: proof['other']=False\nproof['pid']=os.getpid()\nPath('proof.json').write_text(json.dumps(proof))\ntime.sleep(30)\n"
    )
    executable.chmod(0o700)
    monkeypatch.setenv("LUMEN_TTS_BIN", str(executable))
    proof = None

    def check():
        nonlocal proof
        candidates = list((tmp_path / "voice-jobs").glob("*/proof.json"))
        if candidates:
            proof = json.loads(candidates[0].read_text())
            raise RuntimeError("Cancelled deliberately")

    start = time.monotonic()
    with pytest.raises(RuntimeError, match="Cancelled deliberately"):
        voice.render(
            {"id": uuid4(), "speech_language": "de", "prompt": "A short test."}, check, lambda value: None
        )
    assert time.monotonic() - start < 5 and proof and not proof["network"] and not proof["other"]
    assert not Path("/proc", str(proof["pid"])).exists()
    assert not list((tmp_path / "voice-jobs").iterdir())
