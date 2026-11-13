import io
import os
from pathlib import Path
import shutil
from uuid import uuid4
import wave
import pytest
from server import speech, task_execution
import native_worker
from test_auth import account


def wav(sample=b"\1\0"):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(sample * 1600)
    return data.getvalue()


def test_digital_silence_is_not_invented_speech(monkeypatch, tmp_path):
    import hashlib
    model=tmp_path/'model.bin';model.write_bytes(b'synthetic model')
    (tmp_path/'audio.wav').write_bytes(wav(b'\0\0'))
    monkeypatch.setattr(speech,'ready',lambda:True)
    monkeypatch.setattr(speech,'model_path',lambda:model)
    monkeypatch.setattr(speech,'MODEL_HASH',hashlib.sha256(model.read_bytes()).hexdigest())
    monkeypatch.setattr(speech.subprocess,'Popen',lambda *a,**k:pytest.fail('Zero samples must not reach an inference model'))
    checks=[]
    assert speech.recognize(tmp_path,'auto',lambda:checks.append(True),lambda text:None)==''
    assert checks==[True]


def test_transcription_sources_private_and_server_only(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, u = account()
    b, _ = account()
    assert b.post("/api/speech/setup", json={}).status_code == 403
    assert a.get("/api/speech/status").json()["ready"] is False
    uploaded = a.post(
        "/api/files",
        data={},
        files={"file": ("sample.wav", wav(), "audio/wav")},
    ).json()
    body = dict(

        prompt="Transcribe selected recording",
        kind="transcription",
        media_file=uploaded["id"],
        idempotency_key=str(uuid4()),
    )
    assert a.post("/api/tasks", json=body).status_code == 503
    monkeypatch.setattr(speech, "ready", lambda: True)
    created = a.post("/api/tasks", json=body)
    assert created.status_code == 200, created.text
    assert a.post("/api/tasks", json=body).json()["id"] == created.json()["id"]
    assert b.post("/api/tasks", json=body).status_code == 404
    assert (
        a.post("/api/tasks", json={**body, "kind": "assistant", "idempotency_key": str(uuid4())}).status_code
        == 400
    )
    assert (
        a.post("/api/tasks", json={**body, "media_file": None, "idempotency_key": str(uuid4())}).status_code
        == 400
    )
    assert a.post("/api/tasks", json={**body, "speech_language": "de --x"}).status_code == 422
    assert (
        a.post(
            "/api/tasks", json={**body, "speech_language": "ja", "idempotency_key": str(uuid4())}
        ).status_code
        == 200
    )


@pytest.mark.skipif(
    not os.getenv("LUMEN_LIVE_SPEECH_FIXTURE"), reason="Explicit public pinned speech fixture required"
)
def test_real_offline_transcription_worker(monkeypatch, tmp_path):
    fixture = Path(os.environ["LUMEN_LIVE_SPEECH_FIXTURE"]).resolve()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_WHISPER_BIN", str(fixture / "whisper-cli"))
    speech.model_path().parent.mkdir(parents=True)
    shutil.copyfile(fixture / "small-q5_1.bin", speech.model_path())
    a, u = account()
    dictated = a.post(
        "/api/speech/dictate",
        content=(fixture / "jfk.wav").read_bytes(),
        headers={"Content-Type": "audio/wav"},
    )
    assert dictated.status_code == 200, dictated.text
    assert "country" in dictated.json()["text"].lower() and "[00:" not in dictated.json()["text"]
    assert a.get("/api/files").json() == []
    uploaded = a.post(
        "/api/files",
        data={},
        files={"file": ("synthetic-public-speech.wav", (fixture / "jfk.wav").read_bytes(), "audio/wav")},
    ).json()
    response = a.post(
        "/api/tasks",
        json=dict(

            prompt="Transcribe public test recording",
            kind="transcription",
            media_file=uploaded["id"],
            speech_language="en",
            idempotency_key=str(uuid4()),
        ),
    )
    assert response.status_code == 200, response.text
    identity = response.json()["id"]
    task_execution.execute(identity)
    task = a.get("/api/tasks/" + identity).json()
    assert task["state"] == "completed", (task["state"], task["error"])
    assert "country" in task["result"].lower() and "[00:" in task["result"]
    assert a.get("/api/files/" + task["artifact_id"] + "/content").text == task["result"]
    assert not list((tmp_path / "speech-jobs").iterdir())
    print(
        "PASS: real offline CPU recognition -> worker -> timestamped artifact; temporary recording removed."
    )


def test_media_script_sources_and_model_context_are_explicit(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, u = account()
    b, v = account()
    foreign = b.post(
        "/api/documents",
        json={"title": "Private", "body": "Never share"},
    ).json()
    values = dict(

        mode="radio",
        text="Selected public text",
        idempotency_key=str(uuid4()),
    )
    assert a.post("/api/media/script", json={**values, "source_ids": [foreign["id"]]}).status_code == 403
    task = a.post("/api/media/script", json=values)
    assert task.status_code == 200, task.text
    assert a.post("/api/media/script", json=values).json()["id"] == task.json()["id"]
    assert b.get("/api/media/tasks").json() == []
    assert a.post("/api/media/script", json={**values, "minutes": 21}).status_code == 422
    prompts = []
    monkeypatch.setattr(
        task_execution,
        "respond",
        lambda task, context, *a: prompts.append((task, context)) or "Synthetic radio script",
    )
    task_execution.execute(task.json()["id"])
    result = a.get("/api/tasks/" + task.json()["id"]).json()
    assert result["state"] == "completed" and prompts[0][1] == ""
    assert "Selected public text" in prompts[0][0]["prompt"] and "Never share" not in str(prompts)


def test_recognizer_dies_with_worker_and_stale_recording_is_removed(monkeypatch, tmp_path):
    import subprocess
    import sys
    import time
    import hashlib
    from server.db import connection

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    executable = tmp_path / "recognizer"
    executable.write_text("#!/bin/sh\necho $$ > child.pid\nexec /bin/sleep 60\n")
    executable.chmod(0o700)
    monkeypatch.setenv("LUMEN_WHISPER_BIN", str(executable))
    speech.model_path().parent.mkdir(parents=True)
    speech.model_path().write_bytes(b"model")
    monkeypatch.setattr(speech, "MODEL_SIZE", 5)
    monkeypatch.setattr(speech, "MODEL_HASH", hashlib.sha256(b"model").hexdigest())
    a, u = account()
    file = a.post(
        "/api/files",
        data={},
        files={"file": ("test.wav", wav(), "audio/wav")},
    ).json()
    from fastapi.encoders import jsonable_encoder
    from server import media
    # The worker contract needs the tiny patched model; the in-process producer skips native readiness.
    task = jsonable_encoder(media.transcribe(media.Transcription(file_id=file["id"], idempotency_key=str(uuid4())), u))
    code = "import sys,hashlib; from server import speech,task_execution; speech.MODEL_SIZE=5; speech.MODEL_HASH=hashlib.sha256(b'model').hexdigest(); task_execution.execute(sys.argv[1])"
    parent = subprocess.Popen(
        [sys.executable, "-c", code, task["id"]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    child = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            markers = list((tmp_path / "speech-jobs").glob("*/child.pid"))
            if markers:
                child = int(markers[0].read_text())
                break
            time.sleep(0.05)
        assert child, "Recognizer did not start"
        parent.kill()
        parent.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            stat = Path("/proc") / str(child) / "stat"
            try:
                if stat.read_text().split()[2] == "Z":
                    break
            except FileNotFoundError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("Orphan recognizer survived worker")
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
            native_worker.recover_expired(db)
        assert not list((tmp_path / "speech-jobs").iterdir())
        assert a.get("/api/tasks/" + task["id"]).json()["state"] == "interrupted"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)


def test_deleted_media_source_never_reaches_model(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, u = account()
    note = a.post(
        "/api/documents",
        json={

            "title": "Chosen source",
            "body": "Private text",
            "ai_allowed": True,
        },
    ).json()
    task = a.post(
        "/api/media/script",
        json={

            "mode": "radio",
            "source_ids": [note["id"]],
            "idempotency_key": str(uuid4()),
        },
    ).json()
    assert a.delete("/api/documents/" + note["id"], params={"revision": note["revision"]}).status_code == 200
    sent = []
    monkeypatch.setattr(task_execution, "respond", lambda *args: sent.append(args) or "Must not run")
    task_execution.execute(task["id"])
    assert a.get("/api/tasks/" + task["id"]).json()["state"] == "failed" and sent == []


def test_media_file_context_uses_existing_artifact_permission(monkeypatch, tmp_path):
    from server.devices import token_user
    from server.mcp import caller, lumen_media_script

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    a, u = account()
    file = a.post(
        "/api/files",
        data={},
        files={"file": ("chosen.txt", b"Chosen source only", "text/plain")},
    ).json()
    device = a.post("/api/devices", json={"name": "Task-only", "capabilities": ["tasks"]}).json()
    marker = caller.set(token_user(device["token"]))
    ref = {"id": file["id"], "kind": "file", "revision": file["version"], "mode": "reference"}
    try:
        with pytest.raises(Exception) as denied:
            lumen_media_script(str(uuid4()), "radio", attachments=[ref])
        assert denied.value.status_code == 403
        a.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks", "artifacts"]})
        task = lumen_media_script(str(uuid4()), "radio", attachments=[ref])
        prompts = []
        monkeypatch.setattr(task_execution, "respond", lambda task, context, *args: prompts.append(context) or "Synthetic script"
        )
        task_execution.execute(task["id"])
        assert "Chosen source only" in prompts[0]
        assert a.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    finally:
        caller.reset(marker)


def test_dictation_ephemeral_boundaries_and_revocation(monkeypatch, tmp_path):
    from server.db import connection

    a, u = account()
    b, _ = account()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    url = "/api/speech/dictate"
    headers = {"Content-Type": "audio/wav"}
    assert a.post(url, content=wav(), headers=headers).status_code == 503
    monkeypatch.setattr(speech, "ready", lambda: True)
    assert b.post("/api/auth/logout").status_code == 200
    assert b.post(url, content=wav(), headers=headers).status_code == 401
    assert a.post(url, content=wav()).status_code == 415
    seen = []

    def recognize(directory, language, check, progress, **kwargs):
        check()
        seen.append(directory)
        assert (directory / "audio.wav").read_bytes() == wav()
        assert language == "auto" and kwargs["max_seconds"] == 90 and not kwargs["timestamps"]
        return "你好 Lumen. Files und Vault."

    monkeypatch.setattr(speech, "recognize", recognize)
    response = a.post(url, content=wav(), headers=headers)
    assert response.status_code == 200 and response.json()["text"] == "你好 Lumen. Files und Vault."
    assert len(seen) == 1 and not seen[0].exists()
    assert a.get("/api/files").json() == []
    assert a.post(url, content=b"x" * (16000 * 2 * 90 + 4097), headers=headers).status_code == 413
    assert len(seen) == 1
    with speech.recognition_slot():
        assert a.post(url, content=wav(), headers=headers).status_code == 409

    def revoked(directory, language, check, progress, **kwargs):
        seen.append(directory)
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (u["id"],))
        check()
        raise AssertionError("Revoked session was accepted")

    monkeypatch.setattr(speech, "recognize", revoked)
    assert a.post(url, content=wav(), headers=headers).status_code == 401
    assert not seen[-1].exists()


def test_dictation_disconnect_stops_recognizer_and_removes_audio(monkeypatch, tmp_path):
    import asyncio
    import threading
    import time
    from fastapi import HTTPException

    a, u = account()
    monkeypatch.setattr(speech, "ready", lambda: True)
    started = threading.Event()
    seen = []

    class Request:
        method = "POST"
        cookies = a.cookies
        headers = a.headers

        async def stream(self):
            yield wav()

        async def is_disconnected(self):
            return started.is_set()

    request = Request()
    request.headers["content-type"] = "audio/wav"

    def recognize(directory, language, check, progress, **kwargs):
        seen.append(directory)
        started.set()
        for _ in range(100):
            check()
            time.sleep(0.01)
        raise AssertionError("Disconnected request kept recognizing")

    monkeypatch.setattr(speech, "recognize", recognize)
    with pytest.raises(HTTPException) as result:
        asyncio.run(speech.dictate(request, u))
    assert result.value.status_code == 422 and len(seen) == 1 and not seen[0].exists()


pytestmark = pytest.mark.usefixtures("isolated_database")
