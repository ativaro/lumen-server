"""Recognition and rendering in the native task body, with synthetic pinned models and engines.

The engines are tiny scripts behind the real isolated launcher; no model weights run.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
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


def test_a_small_voice_message_is_transcribed_like_any_recording(isolated_database, rust_server, media, tmp_path):
    """AAC in an MP4 written in fragments, as a browser's MediaRecorder writes it."""
    made = tmp_path / "take.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac", "-b:a", "32k",
                    "-movflags", "frag_keyframe+empty_moov+default_base_moof", str(made)], check=True)
    client, user = account()
    uploaded = client.post("/api/files", data={}, files={"file": ("Sprachnachricht.m4a", made.read_bytes(), "audio/mp4")})
    assert uploaded.status_code == 200, uploaded.text
    task = finished(queued(user, kind="transcription", media_file=uploaded.json()["id"], speech_language="de"))
    assert task["state"] == "completed", task["error"]
    assert task["result"] == "[00:00] Hallo Welt\n\n[01:01] Zweiter Satz"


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


def stretches(*parts):
    """16 kHz mono 16 bit, as the recognizer takes it: each part is (seconds, sample value)."""
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for seconds, value in parts:
            stream.writeframes(value.to_bytes(2, "little") * (16000 * seconds))
    return data.getvalue()


# What a stand-in recognizer can tell about the piece it got: its first sample, and its size in bytes.
FIRST = '"$(od -An -td2 -j44 -N2 audio.wav | tr -d " ")"'


def heard(word, more=FIRST):
    return ('printf \'{"transcription":[{"offsets":{"from":0,"to":900},"text":"%s %%s"}]}\' %s > transcript.json' % (word, more))


def asked(client, content):
    """The studio's „Zu Text machen“ for an uploaded recording."""
    answer = client.post("/api/media/transcribe", json={"file_id": recording(client, content), "language": "de",
                                                         "idempotency_key": str(uuid4())})
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


def stored(identity):
    with connection() as db:
        return db.execute("SELECT state,error,result,generation,engine_trace,updated FROM tasks WHERE id=%s", (identity,)).fetchone()


def test_a_long_recording_is_written_down_piece_after_piece(isolated_database, rust_server, media, monkeypatch):
    """35 minutes, longer than one recognition takes and larger than the studio once took: cut where it is quiet, silence
    passed over, the marks counting on."""
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "measure", heard("Teil", '"$(wc -c < audio.wav)"')))
    client, _ = account()
    content = stretches((290, 100), (320, 0), (1490, 200))
    assert len(content) > 64 * 1024 ** 2
    identity = asked(client, content)
    native_worker.execute(identity)
    task = stored(identity)
    assert task["state"] == "completed", task["error"]
    lines = task["result"].split("\n\n")
    assert [line.split()[0] for line in lines] == ["[00:00]", "[09:50]", "[14:45]", "[19:40]", "[24:35]", "[29:30]", "[34:25]"]
    assert all(int(line.split()[-1]) <= 300 * 32000 + 44 for line in lines), "a piece is at most five minutes"
    assert "heard" not in (task["engine_trace"] or {}), "what was kept for a restart goes with the result"
    assert not list((media / "speech-jobs").iterdir())


def test_a_transcription_goes_on_where_a_restarted_server_left_it(isolated_database, rust_server, media, monkeypatch):
    """The whole worker is stopped as a deploy stops it, a second one is started, and nothing else is done by hand."""
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "first", (
        'if [ %s = 2 ]; then echo $$ > child.pid; exec /bin/sleep 60; fi\n' % FIRST) + heard("eins")))
    client, _ = account()
    identity = asked(client, stretches((200, 1), (300, 2)))
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    worker = native_worker.spawn(**quiet)
    try:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and not list((media / "speech-jobs").glob("*/*/child.pid")):
            time.sleep(0.05)
        assert list((media / "speech-jobs").glob("*/*/child.pid")), "The second piece was not reached"
        shown = client.get(f"/api/tasks/{identity}").json()
        assert (shown["state"], shown["result"]) == ("running", "Sprache wird auf deinem Server erkannt · 4 von 9 Minuten")
        assert "heard" not in (shown.get("engine_trace") or {}), "the words kept for a restart are no part of the answer"
        worker.terminate()
        worker.wait(timeout=45)
        monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "second", heard("zwei")))
        # The minute of the lease and the half minute of the gone worker's heartbeat pass at once.
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s AND state='running'", (identity,))
            db.execute("UPDATE procrastinate_workers SET last_heartbeat=now()-interval '1 minute'")
        worker = native_worker.spawn(**quiet)
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and stored(identity)["state"] in ("queued", "running"):
            time.sleep(0.2)
    finally:
        worker.kill()
        worker.wait(timeout=5)
    task = stored(identity)
    assert (task["state"], task["generation"]) == ("completed", 2), task["error"]
    assert task["result"] == "[00:00] eins 1\n\n[04:55] zwei 2", "the first piece was not recognized again"


def test_a_large_recording_of_a_phone_goes_up_in_parts_and_is_written_down(isolated_database, rust_server, media):
    """The way the studio takes in the browser for a large file, under the name it gives an .m4a."""
    client, _ = account()
    content = wav()
    upload = client.post(f"/api/drive/uploads/{uuid4()}", json=dict(
        folder=None, name="Vorlesung.m4a", size=len(content), sha256=hashlib.sha256(content).hexdigest(),
        mime="audio/x-m4a", replaces=None, revision=None))
    assert upload.status_code == 200, upload.text
    key = upload.json()["id"]
    half = len(content) // 2
    for offset, part in ((0, content[:half]), (half, content[half:])):
        sent = client.put(f"/api/drive/uploads/{key}", params={"offset": offset}, content=part)
        assert sent.status_code == 200, sent.text
    saved = client.post(f"/api/drive/uploads/{key}/finish", json={})
    assert saved.status_code == 200, saved.text
    file = saved.json()
    assert (file["name"], file["mime"], file["size"]) == ("Vorlesung.m4a", "audio/x-m4a", len(content))
    order = client.post("/api/media/transcribe", json={"file_id": file["id"], "language": "de",
                                                        "idempotency_key": str(uuid4())})
    assert order.status_code == 200, order.text
    native_worker.execute(order.json()["id"])
    task = stored(order.json()["id"])
    assert task["state"] == "completed", task["error"]


def test_the_summary_of_a_long_text_gets_all_of_it(isolated_database, rust_server, media, monkeypatch):
    client, _ = account()
    given = []

    def read(task, context, check, progress):
        given.append(task["prompt"])
        return "Kurz."

    monkeypatch.setattr(native_worker, "respond", read)
    text = "Wort " * 30000 + "Ende der Vorlesung."
    order = client.post("/api/media/script", json={"mode": "meeting", "text": text, "idempotency_key": str(uuid4())})
    assert order.status_code == 200, order.text
    native_worker.execute(order.json()["id"])
    task = stored(order.json()["id"])
    assert task["state"] == "completed", task["error"]
    assert given and text in given[0]


def try_again(client, identity):
    """„Erneut versuchen“ of the task centre."""
    task = client.get(f"/api/tasks/{identity}").json()
    return client.post(f"/api/tasks/{identity}/rerun", json={"revision": task["revision"], "request_id": str(uuid4())})


def test_a_summary_that_failed_can_be_tried_again_however_long(isolated_database, rust_server, media, monkeypatch):
    client, _ = account()

    def breaks(task, context, check, progress):
        raise OSError("the provider does not answer")

    monkeypatch.setattr(native_worker, "respond", breaks)
    for words in (100, 30000):
        order = client.post("/api/media/script", json={"mode": "meeting", "text": "Wort " * words, "idempotency_key": str(uuid4())})
        assert order.status_code == 200, order.text
        native_worker.execute(order.json()["id"])
        assert stored(order.json()["id"])["state"] == "failed"
        again = try_again(client, order.json()["id"])
        assert again.status_code == 200, again.text
        # The same order: listed by the studio, and the handed-in text is still not hers.
        trace = stored(again.json()["id"])["engine_trace"]
        assert (trace["audio"], trace["foreign"]) == ("meeting", True), trace


def test_trying_again_goes_on_behind_what_a_failed_try_had_heard(isolated_database, rust_server, media, monkeypatch):
    client, _ = account()
    file = recording(client, stretches((200, 1), (300, 2)))

    def order(word, breaks=False, language="de"):
        """The studio's „Zu Text machen“ and „Noch einmal versuchen“, the recognizer then saying `word`."""
        fails = '[ %s != 2 ] || exit 1\n' % FIRST if breaks else ""
        monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / word, fails + heard(word)))
        answer = client.post("/api/media/transcribe", json={"file_id": file, "language": language, "idempotency_key": str(uuid4())})
        assert answer.status_code == 200, answer.text
        native_worker.execute(answer.json()["id"])
        return stored(answer.json()["id"]) | {"id": answer.json()["id"]}

    assert order("eins", breaks=True)["state"] == "failed"
    assert order("english", language="en")["result"] == "[00:00] english 1\n\n[04:55] english 2", "another language"
    # A try that fails at the same piece again loses nothing.
    assert order("zwei", breaks=True)["state"] == "failed"
    done = order("drei")
    assert done["result"] == "[00:00] eins 1\n\n[04:55] drei 2", "the first piece was not recognized again"
    # Once it is written, asking anew is a new transcription.
    assert order("vier")["result"] == "[00:00] vier 1\n\n[04:55] vier 2"
    # „Erneut versuchen“ makes the new task itself, and that one goes on behind the failed one too.
    failed = order("fuenf", breaks=True)
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "sechs", heard("sechs")))
    again = try_again(client, failed["id"])
    assert again.status_code == 200, again.text
    native_worker.execute(again.json()["id"])
    assert stored(again.json()["id"])["result"] == "[00:00] fuenf 1\n\n[04:55] sechs 2"


def test_a_long_transcription_lets_another_recording_in_between(isolated_database, rust_server, media, monkeypatch):
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "slow", ('[ %s != 1 ] || /bin/sleep 8\n' % FIRST) + heard("Teil")))
    client, _ = account()
    other, _ = account()
    long = asked(client, stretches((200, 1), (300, 2)))
    worker = native_worker.spawn(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        def until(identity, state):
            deadline = time.monotonic() + 90
            while stored(identity)["state"] != state:
                assert time.monotonic() < deadline, stored(identity)
                time.sleep(0.2)
        until(long, "running")
        short = asked(other, stretches((1, 3)))
        until(long, "completed")
        assert stored(short)["state"] == "completed", "the short recording waited for the whole long one"
        assert stored(short)["updated"] < stored(long)["updated"]
        assert stored(long)["result"] == "[00:00] Teil 1\n\n[04:55] Teil 2"
    finally:
        worker.kill()
        worker.wait(timeout=5)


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


def test_parts_are_heard_in_order_while_the_voice_works_and_cancel_stops_the_rest(isolated_database, media, rust_server, monkeypatch):
    """„Vorlesen“: sentence by sentence, the first one alone; only the task's reader hears a part; cancelling ends the run."""
    client, user = account()
    stranger, _ = account()
    # The stand-in "speaks" the first eight bytes of its part; from `block` on a call never ends by itself.
    voice = ("echo x >> calls\n[ \"$(wc -l < calls)\" -lt %d ] || { echo $$ > child.pid; exec /bin/sleep 60; }\n"
             "echo 'generated 12 frames' >&2\nprintf '" + VOICE_WAV[:-32] + "' > audio.wav\nhead -c 8 text.txt >> audio.wav")
    text = ("Erster Satz am 30.11. um 9.30 Uhr. Zweiter Satz, z. B. mit Dr. Weber und Nr. 4711.\n"
            "Dritter Satz mit der Frist am 15. Dezember, ca. 1.250,50 Euro und einer sehr langen Zeile! Vierter Satz?")

    def frames(content):
        with wave.open(io.BytesIO(content)) as stream:
            assert stream.getparams()[:3] == (1, 2, 24000)
            return stream.readframes(stream.getnframes())

    monkeypatch.setenv("LUMEN_TTS_BIN", script(media / "spoken", voice % 99))
    whole = finished(queued(user, kind="speech", prompt=text, speech_language="de"))
    assert whole["state"] == "completed", whole["error"]
    # No date, time, number or abbreviation ends a part; the result file keeps the order of the text.
    assert frames(client.get(f"/api/files/{whole['artifact_id']}/content").content) == b"Erster SZweiter Dritter Vierter "
    path = f"/api/tasks/{whole['id']}/speech"
    assert client.get(path).json() == {"total": 0, "ready": 0} and client.get(path + "/1").status_code == 404

    monkeypatch.setenv("LUMEN_TTS_BIN", script(media / "halting", voice % 2))
    task = queued(user, kind="speech", prompt=text, speech_language="de")
    path = f"/api/tasks/{task['id']}/speech"
    worker = subprocess.Popen([str(native_worker.binary()), "worker", "--once", f"execute:{task['id']}:1"],
                              env=native_worker.environment(), cwd=ROOT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        child = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not child:
            markers = list((media / "voice-jobs").glob("*/child.pid"))
            child = int(markers[0].read_text() or 0) if markers else None
            time.sleep(0.05)
        assert child, "The voice did not reach its second part"
        # The first sentence is ready while the second part is still computed.
        assert client.get(path).json() == {"total": 4, "ready": 1}
        first = client.get(path + "/1")
        assert first.status_code == 200 and first.headers["content-type"] == "audio/wav" and frames(first.content) == b"Erster S"
        assert [client.get(path + part).status_code for part in ("/2", "/0", "/x")] == [404, 404, 400]
        assert [stranger.get(path).status_code, stranger.get(path + "/1").status_code] == [404, 404]
        client.post(f"/api/tasks/{task['id']}/cancel", json={}).raise_for_status()
        worker.wait(timeout=20)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if (Path("/proc") / str(child) / "stat").read_text().split()[2] == "Z":
                    break
            except FileNotFoundError:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("The cancelled voice went on")
        with connection() as db:
            row = db.execute("SELECT state,artifact_id FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert (row["state"], row["artifact_id"]) == ("cancelled", None)
        assert not list((media / "voice-jobs").iterdir()) and client.get(path).json() == {"total": 0, "ready": 0}
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)


def test_recognizer_dies_with_the_worker_its_scratch_goes_and_the_task_goes_on(isolated_database, rust_server, media, monkeypatch):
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
            markers = list((media / "speech-jobs").glob("*/piece/child.pid"))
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
        def lost():
            with connection() as db:
                db.execute("UPDATE tasks SET state='running',lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
                native_worker.recover_expired(db)
                return db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]

        assert lost() == "queued" and not list((media / "speech-jobs").iterdir())
        # Restarts that bring it no further: held after three in a row, like any run.
        assert [lost() for _ in range(3)] == ["queued", "queued", "interrupted"]
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)


# The real speaker model and a synthetic two-voice recording, when the host has them (the gate sets both); the
# ONNX Runtime library comes from the memory search bundle, as for the encoder test: only through
# LUMEN_TEST_MEMORY_HOME (read only), never derived from the home folder, which test runs seal away from the installation.
SPEAKER_MODEL, SPEAKER_SAMPLE = os.environ.get("LUMEN_TEST_SPEAKER_MODEL"), os.environ.get("LUMEN_TEST_SPEAKER_SAMPLE")
MEMORY_BUNDLE = os.environ.get("LUMEN_TEST_MEMORY_HOME")
ONNX_RUNTIME = Path(MEMORY_BUNDLE, "runtime/libonnxruntime.so.1.30.0") if MEMORY_BUNDLE else None


@pytest.mark.skipif(not (SPEAKER_MODEL and SPEAKER_SAMPLE and ONNX_RUNTIME and ONNX_RUNTIME.is_file()), reason="speaker model, sample or ONNX Runtime missing")
def test_two_voices_are_told_apart_within_the_recording_only(isolated_database, rust_server, media, monkeypatch):
    """36 s of two synthetic voices taking turns, recognized in 3 s Stellen: each Stelle names its voice."""
    client, user = account()
    catalogue = json.loads((ROOT / "server/media_models.json").read_text())["speakers"]
    shutil.copyfile(SPEAKER_MODEL, media / "speech-models" / catalogue["filename"])
    monkeypatch.setenv("LUMEN_ONNX_RUNTIME", str(ONNX_RUNTIME))
    stellen = ",".join('{"offsets":{"from":%d,"to":%d},"text":"Teil %d"}' % (i * 3000, (i + 1) * 3000, i) for i in range(12))
    monkeypatch.setenv("LUMEN_WHISPER_BIN", script(media / "turns", "printf '%s' '{\"transcription\":[" + stellen + "]}' > transcript.json"))
    task = finished(queued(user, kind="transcription", media_file=recording(client, Path(SPEAKER_SAMPLE).read_bytes()), speech_language="de"))
    assert task["state"] == "completed", task["error"]
    voices = [line.split("**")[1] for line in task["result"].split("\n\n")]
    assert len(voices) == 12 and set(voices) == {"Stimme 1:", "Stimme 2:"}, task["result"]
    assert voices[0] == voices[1] == voices[6] == voices[7] == "Stimme 1:" and voices[3] == voices[4] == voices[10] == "Stimme 2:", task["result"]
    assert task["result"].startswith("[00:00] **Stimme 1:** Teil 0\n\n[00:03] **Stimme 1:** Teil 1")
    # Nothing of the voices stays: no vector, no file beside the result.
    assert not list((media / "speech-jobs").iterdir())
    with connection() as db:
        stored = db.execute("SELECT count(*) n FROM files WHERE (data_owner).user_id=%s AND purpose<>'user'", (user["id"],)).fetchone()["n"]
    assert stored == 1, "only the text as the task's result"
    # Without the speaker model the same recording is a text without voices.
    (media / "speech-models" / catalogue["filename"]).unlink()
    plain = finished(queued(user, kind="transcription", media_file=recording(client, Path(SPEAKER_SAMPLE).read_bytes()), speech_language="de"))
    assert plain["result"].startswith("[00:00] Teil 0\n\n[00:03] Teil 1") and "**" not in plain["result"]


def test_a_speech_run_waits_for_the_one_synthesis_and_keeps_it_however_long_it_takes(
        isolated_database, rust_server, media, monkeypatch):
    # A project's audio holds the lock of speech tasks without their place in the queue: the run waits instead of
    # failing, and its own lock outlives the pool's 15 s limit on idle transactions.
    _, user = account()
    monkeypatch.setenv("LUMEN_TTS_BIN", script(
        media / "slow", "/bin/sleep 20\necho 'generated 12 frames' >&2\nprintf '" + VOICE_WAV + "' > audio.wav"))
    task = queued(user, kind="speech", prompt="Kurz", speech_language="de")

    def one(query, *arguments):
        with connection() as db:
            return db.execute(query, arguments).fetchone()

    def holders():
        return one("SELECT count(*) AS n FROM pg_locks WHERE locktype='advisory' AND objid=86249006 AND granted")["n"]

    with connection() as other:
        other.execute("SELECT pg_advisory_xact_lock(86249006)")
        worker = subprocess.Popen([str(native_worker.binary()), "worker", "--once", f"execute:{task['id']}:1"],
                                  env=native_worker.environment(), cwd=ROOT, stdout=subprocess.DEVNULL)
        deadline = time.monotonic() + 60
        while one("SELECT state FROM tasks WHERE id=%s", task["id"])["state"] == "queued":
            assert time.monotonic() < deadline
            time.sleep(0.1)
        time.sleep(3)
        assert worker.poll() is None, one("SELECT state,error FROM tasks WHERE id=%s", task["id"])
    try:
        deadline = time.monotonic() + 30
        while not list(media.glob("voice-jobs/*")):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        time.sleep(17)
        assert holders() == 1
        assert worker.wait(timeout=120) == 0
    finally:
        worker.kill()
    row = one("SELECT state,error FROM tasks WHERE id=%s", task["id"])
    assert row["state"] == "completed", row["error"]


def test_a_dictation_waits_for_other_dictations_and_not_for_a_recording(
        isolated_database, rust_server, media, monkeypatch):
    client, user = account()
    second, _ = account()
    answer = """printf '%s' '{"transcription":[{"offsets":{"from":0,"to":900},"text":"Gehört"}]}' > transcript.json"""
    task = queued(user, kind="transcription", media_file=recording(client, wav()), speech_language="auto")
    # The worker's recording runs on and on; the API's stand-in takes one second.
    long = script(media / "recording-stand-in", "echo > started\nexec /bin/sleep 30")
    short = script(media / "dictation-stand-in", "/bin/sleep 1\n" + answer)
    monkeypatch.setenv("LUMEN_WHISPER_BIN", short)

    def recognizers():
        count = 0
        for process in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                count += process.read_bytes().split(b"\0")[:2] == [b"/bin/sh", os.fsencode(short)]
            except OSError:
                pass
        return count

    def dictate(person):
        return person.post("/api/speech/dictate", content=wav(), headers={"Content-Type": "audio/wav"})

    worker = subprocess.Popen([str(native_worker.binary()), "worker", "--once", f"execute:{task['id']}:1"],
                              env=native_worker.environment({"LUMEN_WHISPER_BIN": long}), cwd=ROOT,
                              stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while not list(media.glob("speech-jobs/*/piece/started")):
            assert worker.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        alone = dictate(client)
        assert alone.status_code == 200 and alone.json() == {"text": "Gehört"}, alone.text
        with ThreadPoolExecutor(2) as pool:
            both = [pool.submit(dictate, person) for person in (client, second)]
            most = 0
            while not all(answered.done() for answered in both):
                most = max(most, recognizers())
                time.sleep(0.05)
        assert [answered.result().status_code for answered in both] == [200, 200]
        assert most == 1, "dictations take turns"
        assert worker.poll() is None, "no dictation waited for the recording"
    finally:
        worker.kill()
        worker.wait(timeout=10)
