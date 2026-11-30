"""Recognition and rendering in the native task body, with synthetic pinned models and engines.

The engines are tiny scripts behind the real isolated launcher; no model weights run.
"""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4
import wave

import pytest

import native_worker
from database import connection
from test_auth import account

def wav(sample=b"\1\0"):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(sample * 1600)
    return data.getvalue()


script = native_worker.script
VOICE_WAV = native_worker.VOICE_WAV
ROOT = native_worker.ROOT


@pytest.fixture
def media(monkeypatch, tmp_path):
    """Pinned synthetic models in a private data directory; the worker reads this catalogue."""
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    native_worker.speech_engines(monkeypatch)
    return tmp_path


def queued(user, **fields):
    return native_worker.running_task(user, state="queued", **fields)


def finished(task):
    native_worker.execute(task["id"])
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (task["id"],)).fetchone()


def recording(client, content):
    uploaded = client.post("/api/files", data={}, files={"file": (f"{uuid4()}.wav", content, "audio/wav")})
    assert uploaded.status_code == 200, uploaded.text
    return uploaded.json()["id"]


def test_recording_becomes_a_timestamped_transcript(isolated_database, rust_server, media):
    client, user = account()
    task = finished(queued(user, kind="transcription", media_file=recording(client, wav()), speech_language="de"))
    assert task["state"] == "completed", task["error"]
    assert task["result"] == "[00:00] Hallo Welt\n\n[01:01] Zweiter Satz"
    with connection() as db:
        file = db.execute("SELECT name,mime,size FROM files WHERE id=%s", (task["artifact_id"],)).fetchone()
    assert file["mime"] == "text/markdown" and file["size"] == len(task["result"].encode())
    assert not list((media / "speech-jobs").iterdir())


def test_silence_never_reaches_the_engine_and_a_damaged_model_is_named(isolated_database, rust_server, media, monkeypatch):
    client, user = account()
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "loud", "touch started"))
    silent = finished(queued(user, kind="transcription", media_file=recording(client, wav(b"\0\0")), speech_language="auto"))
    assert (silent["state"], silent["result"]) == ("completed", "Keine Sprache erkannt.")
    assert not list(media.glob("speech-jobs/*"))
    next((media / "speech-models").iterdir()).write_bytes(b"other")
    damaged = finished(queued(user, kind="transcription", media_file=recording(client, wav()), speech_language="auto"))
    assert (damaged["state"], damaged["error"]) == ("failed", "Das Sprachmodell ist beschädigt. Bitte erneut einrichten.")


def test_a_foreign_or_wrong_recording_is_not_transcribed(isolated_database, rust_server, media):
    client, user = account()
    stranger, _ = account()
    foreign = finished(queued(user, kind="transcription", media_file=recording(stranger, wav()), speech_language="auto"))
    assert (foreign["state"], foreign["error"]) == ("failed", "Verarbeitung fehlgeschlagen. Bitte erneut versuchen.")
    broken = finished(queued(user, kind="transcription", media_file=recording(client, b"RIFF kein Ton"), speech_language="auto"))
    assert (broken["state"], broken["error"]) == ("failed", "Die Aufnahme konnte nicht gelesen werden.")


def pcm(channels, width, rate, seconds, sample):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        stream.writeframes(sample * (rate * seconds))
    return data.getvalue()


def test_the_server_converts_any_recording_itself_and_stores_no_copy(isolated_database, rust_server, media, monkeypatch):
    """No Drive file for the recognizer: the job folder holds the converted sound, and only there."""
    client, user = account()
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "inspect", (
        'printf \'{"transcription":[{"offsets":{"from":0,"to":900},"text":"%s %s %s"}]}\' '
        '"$(od -An -tu2 -j22 -N2 audio.wav)" "$(od -An -tu4 -j24 -N4 audio.wav)" "$(ls | tr \'\\n\' \' \')" > transcript.json')))
    stereo = recording(client, pcm(2, 2, 44100, 1, b"\1\0\2\0"))

    def drive():
        with connection() as db:
            return db.execute("SELECT id,name FROM files WHERE (data_owner).user_id=%s AND purpose='user' ORDER BY id", (user["id"],)).fetchall()

    before = drive()
    task = finished(queued(user, kind="transcription", media_file=stereo, speech_language="de"))
    assert task["state"] == "completed", task["error"]
    assert task["result"].split() == ["[00:00]", "1", "16000", "audio.wav"]
    assert drive() == before and not any("Spracherkennung" in row["name"] for row in before)
    assert not list((media / "speech-jobs").iterdir())
    longer = finished(queued(user, kind="transcription", media_file=recording(client, pcm(1, 1, 8000, 905, b"\x80")), speech_language="de"))
    assert (longer["state"], longer["error"]) == ("failed", "Aufnahmen dürfen höchstens 15 Minuten lang sein.")


def test_text_is_rendered_in_parts_into_one_audio_file(isolated_database, rust_server, media, monkeypatch):
    _, user = account()
    text = " ".join(["Wort"] * 30)  # Two parts of at most 100 characters.
    task = finished(queued(user, kind="speech", prompt=text, speech_language="de"))
    assert task["state"] == "completed", task["error"]
    assert task["result"] == "Vertonung abgeschlossen. Die Audiodatei ist bereit."
    with connection() as db:
        file = db.execute("SELECT name,mime,size,sha256 FROM files WHERE id=%s", (task["artifact_id"],)).fetchone()
    merged = io.BytesIO()
    with wave.open(merged, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes([1, 0, 2, 0, 3, 0, 4, 0]) * 2)
    assert file["name"] == f"Lumen-Audio-{task['id']}.wav" and file["mime"] == "audio/wav"
    assert (file["size"], file["sha256"]) == (len(merged.getvalue()), hashlib.sha256(merged.getvalue()).hexdigest())
    assert not list((media / "voice-jobs").iterdir())
    # A part that hit the engine's generation cap is no result, whatever the engine reports.
    monkeypatch.setenv("LUMEN_TTS_BIN", script(
        media / "capped", "echo 'generated 256 frames' >&2\nprintf '" + VOICE_WAV + "' > audio.wav"))
    capped = finished(queued(user, kind="speech", prompt="Kurz", speech_language="de"))
    assert capped["error"] == "Die Stimme konnte einen Abschnitt nicht vollständig lesen. Bitte den Text kürzen."
    unknown = finished(queued(user, kind="speech", prompt="Kurz", speech_language="xx"))
    assert unknown["error"] == "Text oder Sprache ist für die Vertonung ungültig."


def test_recognizer_dies_with_the_worker_and_its_scratch_is_removed(isolated_database, rust_server, media, monkeypatch):
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "slow", "echo $$ > child.pid\nexec /bin/sleep 60"))
    client, user = account()
    task = queued(user, kind="transcription", media_file=recording(client, wav()), speech_language="auto")
    worker = subprocess.Popen([str(native_worker.binary()), "worker", "--once", f"execute:{task['id']}:1"],
                              env=native_worker.environment(), cwd=ROOT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        child = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not child:
            markers = list((media / "speech-jobs").glob("*/child.pid"))
            child = int(markers[0].read_text() or 0) if markers else None
            time.sleep(0.05)
        assert child, "The recognizer did not start"
        worker.kill()
        worker.wait(timeout=5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if (Path("/proc") / str(child) / "stat").read_text().split()[2] == "Z":
                    break
            except FileNotFoundError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("An orphaned recognizer survived its worker")
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
            native_worker.recover_expired(db)
            state = db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]
        assert state == "interrupted" and not list((media / "speech-jobs").iterdir())
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)
