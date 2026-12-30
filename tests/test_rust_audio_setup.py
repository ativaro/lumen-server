"""Native speech setup and dictation: pinned downloads are verified; a dictation leaves nothing behind."""
import ctypes
import hashlib
import io
import json
import os
import threading
import time
import wave
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import native_worker
from database import connection
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")
ROOT = Path(__file__).resolve().parents[1]


def wav(seconds=0.1, sample=b"\1\0"):
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(sample * int(16000 * seconds))
    return data.getvalue()


@pytest.fixture
def upstream(monkeypatch, tmp_path):
    """A model host and a catalogue that names it: tiny synthetic models, real size and digest checks."""
    files, hits = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            content = files.get(self.path)
            self.send_response(200 if content is not None else 404)
            self.send_header("content-length", str(len(content or b"")))
            self.end_headers()
            self.wfile.write(content or b"")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    catalogue = json.loads((ROOT / "server/media_models.json").read_text())
    catalogue["speech"].update(model_url=base + "speech.bin", model_size=5, model_hash=hashlib.sha256(b"model").hexdigest())
    catalogue["speakers"].update(model_url=base + "speakers.onnx", model_size=8, model_hash=hashlib.sha256(b"speakers").hexdigest())
    catalogue["voice"]["base_url"] = base
    for index, entry in enumerate(catalogue["voice"]["models"]):
        content = b"voice%d" % index
        files["/" + entry[0]] = content
        entry[1:] = [len(content), hashlib.sha256(content).hexdigest()]
    files["/speech.bin"] = b"model"
    files["/speakers.onnx"] = b"speakers"
    (tmp_path / "models.json").write_text(json.dumps(catalogue))
    monkeypatch.setenv("LUMEN_TEST_MEDIA_MODELS", str(tmp_path / "models.json"))
    for variable in ("LUMEN_WHISPER_BIN", "LUMEN_TTS_BIN"):
        monkeypatch.setenv(variable, native_worker.script(tmp_path / variable.lower(), "exit 77"))
    try:
        yield dict(files=files, hits=hits, data=tmp_path / "data", catalogue=catalogue)
    finally:
        server.shutdown()
        server.server_close()


def admin():
    client, user = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    return client, user


def test_speech_model_is_installed_only_with_its_exact_size_and_digest(upstream):
    owner, _ = admin()
    member, person = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=false WHERE id=%s", (person["id"],))
    assert member.post("/api/speech/setup", json={}).status_code == 403
    folder = upstream["data"] / "speech-models"
    model = folder / upstream["catalogue"]["speech"]["filename"]
    # A wrong or oversized upstream answer never replaces or leaves a model.
    for wrong in (b"wrong", b"model-too-long"):
        upstream["files"]["/speech.bin"] = wrong
        refused = owner.post("/api/speech/setup", json={})
        assert refused.status_code == 502, refused.text
        assert refused.json()["detail"] == "Das Sprachmodell konnte nicht sicher installiert werden. Bitte erneut versuchen."
        assert not model.exists() and not list(folder.glob(".download-*"))
    upstream["files"]["/speech.bin"] = b"model"
    installed = owner.post("/api/speech/setup", json={})
    assert installed.status_code == 200 and installed.json()["ready"] is True, installed.text
    assert installed.json()["speakers"] is True
    speakers = folder / upstream["catalogue"]["speakers"]["filename"]
    assert model.read_bytes() == b"model" and model.stat().st_mode & 0o777 == 0o600
    assert speakers.read_bytes() == b"speakers" and speakers.stat().st_mode & 0o777 == 0o600
    assert not list(folder.glob(".download-*"))
    # A valid model is kept: no second download.
    before = len(upstream["hits"])
    assert owner.post("/api/speech/setup", json={}).json()["ready"] is True
    assert len(upstream["hits"]) == before
    # An installation from before speakers were told apart gets only the speaker model.
    speakers.unlink()
    assert owner.get("/api/speech/status").json()["speakers"] is False
    before = len(upstream["hits"])
    assert owner.post("/api/speech/setup", json={}).json()["speakers"] is True
    assert upstream["hits"][before:] == ["/speakers.onnx"]
    # A damaged model is replaced.
    model.write_bytes(b"other")
    assert owner.post("/api/speech/setup", json={}).status_code == 200 and model.read_bytes() == b"model"
    os.remove(os.environ["LUMEN_WHISPER_BIN"])
    missing = owner.post("/api/speech/setup", json={})
    assert missing.status_code == 503 and "fehlt im Server-Image" in missing.json()["detail"]


def test_a_worker_that_may_not_use_enough_memory_is_offered_no_voice(upstream, monkeypatch):
    """The last worker report decides both the status and admission, independent of the API container."""
    monkeypatch.delenv("LUMEN_WORKER_MEMORY", raising=False)
    native_worker.step("heartbeat")
    limit = Path("/sys/fs/cgroup/memory.max")
    value = limit.read_text().strip() if limit.exists() else "max"
    short = value != "max" and int(value) < 6 << 30
    with connection() as db:
        report = db.execute("SELECT name FROM service_health WHERE name LIKE 'voice-memory-%'").fetchone()
        assert report and report["name"] == ("voice-memory-short" if short else "voice-memory-ready")
        db.execute("INSERT INTO service_health(name) VALUES ('voice-memory-short') ON CONFLICT(name) DO UPDATE SET seen=now()")
    plain = "Die Sprachausgabe geht auf diesem Server noch nicht: Lumen darf hier weniger als die nötigen 6 GB Arbeitsspeicher nutzen."
    owner, _ = admin()
    status = owner.get("/api/voice/status").json()
    assert (status["resources"], status.get("lacks"), status.get("setting")) == (False, plain, "LUMEN_WORKER_MEMORY"), status
    refused = owner.post("/api/voice/setup", json={})
    assert refused.status_code == 409 and refused.json()["detail"] == plain, refused.text
    assert upstream["hits"] == []
    from uuid import uuid4
    refused = owner.post("/api/media/speak", json=dict(text="Test", language="de", idempotency_key=str(uuid4())))
    assert refused.status_code == 503 and refused.json()["detail"] == plain, refused.text
    root = Path(__file__).resolve().parents[1]
    for name in ("compose.yaml", "deploy/container/compose.yaml"):
        compose = (root / name).read_text()
        assert "    LUMEN_WORKER_MEMORY:" not in compose and "    mem_limit: ${LUMEN_WORKER_MEMORY:-${LUMEN_WORKER_DEFAULT:-4g}}" in compose, name
    monkeypatch.setenv("LUMEN_WORKER_MEMORY", "4g")
    with connection() as db:
        db.execute("INSERT INTO service_health(name) VALUES ('voice-memory-ready') ON CONFLICT(name) DO UPDATE SET seen=now()")
    status = owner.get("/api/voice/status").json()
    assert (status["resources"], status["lacks"], status["setting"]) == (True, None, None), status


def test_speech_setup_leaves_the_routine_clock_its_lock(upstream):
    """It holds its lock during the whole download: on the clock's key no routine and no wake would start."""
    owner, _ = admin()
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249003)")  # `access::routine_jobs`, during its round
        installed = owner.post("/api/speech/setup", json={})
        assert installed.status_code == 200, installed.text
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249007)")
        busy = owner.post("/api/speech/setup", json={})
        assert busy.status_code == 409 and busy.json()["detail"] == "Ein Sprachmodell wird bereits installiert."


def test_voice_models_are_installed_one_by_one_and_only_one_setup_runs(upstream):
    owner, _ = admin()
    folder = upstream["data"] / "voice-models"
    with connection() as db:
        db.execute("SELECT pg_advisory_xact_lock(86249005)")
        busy = owner.post("/api/voice/setup", json={})
        assert busy.status_code == 409 and busy.json()["detail"] == "Ein Sprachmodell wird bereits installiert."
    first, second = (entry[0] for entry in upstream["catalogue"]["voice"]["models"])
    upstream["files"]["/" + second] = b"wrong"
    assert owner.post("/api/voice/setup", json={}).status_code == 502
    assert (folder / first).read_bytes() == b"voice0" and not (folder / second).exists()
    upstream["files"]["/" + second] = b"voice1"
    before = len(upstream["hits"])
    done = owner.post("/api/voice/setup", json={})
    assert done.status_code == 200 and done.json()["ready"] is True, done.text
    assert upstream["hits"][before:] == ["/" + second], "The valid first model is not downloaded again"
    assert (folder / second).read_bytes() == b"voice1"


def test_dictation_is_recognized_from_a_private_recording_and_leaves_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "scratch"))
    (tmp_path / "scratch").mkdir()
    owner, user = account()
    guest, _ = account()
    url, headers = "/api/speech/dictate", {"Content-Type": "audio/wav"}
    assert owner.post(url, content=wav(), headers=headers).status_code == 503
    native_worker.speech_engines(monkeypatch)
    assert guest.post("/api/auth/logout").status_code == 200
    assert guest.post(url, content=wav(), headers=headers).status_code == 401
    assert owner.post(url, content=wav()).status_code == 415
    spoken = owner.post(url, content=wav(), headers=headers)
    assert spoken.status_code == 200, spoken.text
    # No timestamps in a dictation; the recording and its transcript are gone.
    assert spoken.json() == {"text": "Hallo Welt\n\nZweiter Satz"}
    assert not list((tmp_path / "scratch").iterdir())
    assert owner.get("/api/files").json() == []
    # Digital silence never reaches the recognizer.
    assert owner.post(url, content=wav(sample=b"\0\0"), headers=headers).json() == {"text": ""}
    assert owner.post(url, content=b"x" * (16000 * 2 * 90 + 4097), headers=headers).status_code == 413
    # An account that ends during the recognition gets no text.
    monkeypatch.setenv("LUMEN_WHISPER_BIN", native_worker.script(
        tmp_path / "slow-recognizer", "i=0; while [ $i -lt 4000000 ]; do i=$((i+1)); done\n"
        """printf '%s' '{"transcription":[{"offsets":{"from":0,"to":900},"text":"Zu spät"}]}' > transcript.json"""))
    answers = []
    request = threading.Thread(target=lambda: answers.append(owner.post(url, content=wav(), headers=headers)))
    request.start()
    time.sleep(0.6)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    request.join(timeout=60)
    assert answers and answers[0].status_code == 401 and "Zu spät" not in answers[0].text
    assert not list((tmp_path / "scratch").iterdir())


def test_a_dictation_of_the_full_90_seconds_may_be_stamped_past_its_end(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    native_worker.speech_engines(monkeypatch)
    # The recognizer counts in windows and stamps the last words a little behind the recording.
    monkeypatch.setenv("LUMEN_WHISPER_BIN", native_worker.script(
        tmp_path / "stamping",
        """printf '%s' '{"transcription":[{"offsets":{"from":87840,"to":90080},"text":"Ende"}]}' > transcript.json"""))
    owner, _ = account()
    spoken = owner.post("/api/speech/dictate", content=wav(seconds=90), headers={"Content-Type": "audio/wav"})
    assert spoken.status_code == 200 and spoken.json() == {"text": "Ende"}, spoken.text


def test_the_recognizer_gets_as_many_threads_as_the_server_may_use_processors(monkeypatch, tmp_path):
    allowed = sorted(os.sched_getaffinity(0))
    if len(allowed) < 2:
        pytest.skip("needs two processors")
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    native_worker.speech_engines(monkeypatch)
    # The stand-in says how many threads it was given.
    monkeypatch.setenv("LUMEN_WHISPER_BIN", native_worker.script(
        tmp_path / "counting", 'while [ $# -gt 1 ]; do [ "$1" = -t ] && threads=$2; shift; done\n'
        """printf '{"transcription":[{"offsets":{"from":0,"to":900},"text":"%s"}]}' "$threads" > transcript.json"""))
    owner, _ = account()
    os.sched_setaffinity(0, allowed[:2])
    try:
        # The server starts with this first request and inherits the two processors.
        spoken = owner.post("/api/speech/dictate", content=wav(), headers={"Content-Type": "audio/wav"})
    finally:
        os.sched_setaffinity(0, allowed)
    assert spoken.status_code == 200 and spoken.json() == {"text": "2"}, spoken.text


@contextmanager
def reads(path):
    """Asks whether anyone read the file's content since the last question (inotify IN_ACCESS)."""
    libc = ctypes.CDLL(None, use_errno=True)
    watch = libc.inotify_init1(os.O_NONBLOCK)
    try:
        assert libc.inotify_add_watch(watch, os.fsencode(path), 1) >= 0, ctypes.get_errno()

        def happened():
            seen = False
            while True:
                try:
                    seen = bool(os.read(watch, 4096)) or seen
                except BlockingIOError:
                    return seen
        yield happened
    finally:
        os.close(watch)


def test_the_speech_model_is_hashed_once_and_again_after_every_change(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    native_worker.speech_engines(monkeypatch)
    owner, _ = account()
    model = next((tmp_path / "data/speech-models").iterdir())

    def dictation():
        return owner.post("/api/speech/dictate", content=wav(), headers={"Content-Type": "audio/wav"}).status_code

    assert dictation() == 200
    with reads(model) as read:
        assert dictation() == 200
        assert not read(), "an unchanged model is not hashed again"
        old = model.stat()
        # Overwritten in place with the same size and the old modification time: still found.
        model.write_bytes(b"other")
        os.utime(model, ns=(old.st_atime_ns, old.st_mtime_ns))
        assert dictation() == 422 and read()
        assert dictation() == 422, "a damaged model is never remembered as good"
        model.write_bytes(b"model")
        assert dictation() == 200
    # Another file under the same name.
    other = model.with_name("replacement")
    other.write_bytes(b"other")
    os.utime(other, ns=(old.st_atime_ns, old.st_mtime_ns))
    os.replace(other, model)
    assert dictation() == 422
