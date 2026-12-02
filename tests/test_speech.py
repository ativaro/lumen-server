import io
import os
from pathlib import Path
import shutil
from uuid import uuid4
import wave
import pytest
import media_models as speech
import native_worker as task_execution
from test_auth import account


def wav(sample=b"\1\0"):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(sample * 1600)
    return data.getvalue()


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
    import tool_dispatch
    from paired_mcp import token_user, unwatched
    from paired_mcp import caller, lumen_media_script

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
        # Nobody watches the paired access: the job is refused there; a conversation she watches starts it with her artifact permission.
        unwatched(lumen_media_script, str(uuid4()), "radio", attachments=[ref])
    finally:
        caller.reset(marker)
    task = tool_dispatch.invoke(task_execution.running_task(u), "lumen_media_script", {"mode": "radio", "attachments": [ref]})
    prompts = []
    monkeypatch.setattr(task_execution, "respond", lambda task, context, *args: prompts.append(context) or "Synthetic script"
    )
    task_execution.execute(task["id"])
    assert "Chosen source only" in prompts[0]
    assert a.get("/api/tasks/" + task["id"]).json()["state"] == "completed"


pytestmark = pytest.mark.usefixtures("isolated_database")
