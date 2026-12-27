"""The text of a voice message (`rust/src/chat_said.rs`, migration 461): every new one is written down by the server's
own speech recognizer, whoever may hear it reads it, and nobody else. Search and previews show the words as they show
written ones. The recognizer is the stand-in of the speech tests: no model runs. Lumen reads them as it reads written words.
"""
import io
import json
import os
import signal
import subprocess
import time
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import CHATS, cursor, changed, drive, group, last, listed, ok, pin, pins, send, show, withdraw
from test_chat_guests import invite, look
from test_chat_links import system
from test_chat_lumen import asks, asks_alone, claimed, parked, person, turns, waiting
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_audio_setup import wav
from test_search import hits

pytestmark = pytest.mark.usefixtures("isolated_database")
HEARD = "Hallo Welt Zweiter Satz"


@pytest.fixture
def speech(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "scratch"))
    (tmp_path / "scratch").mkdir()
    native_worker.speech_engines(monkeypatch)
    return tmp_path


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def recognizer(work):
    """The stand-in recognizer anew, at the path the running server calls."""
    native_worker.script(Path(os.environ["LUMEN_WHISPER_BIN"]), work)


def writes(text):
    return f"""printf '{{"transcription":[{{"offsets":{{"from":0,"to":900}},"text":"%s"}}]}}' "{text}" > transcript.json"""


def speak(who, chat, sound=None, name="Sprachnachricht.wav", mime="audio/wav", text=""):
    take = drive(who, f"{uuid.uuid4().hex} {name}", sound or wav(), mime)
    ok(who.client.post(f"{CHATS}/{chat}/messages", json=dict(
        text=text, reply_to=None, key=str(uuid.uuid4()), file=take["id"], voice=14)))
    return last(who, chat)["id"], take


def said(who, chat, message):
    return next(row for row in show(who, chat)["messages"] if row["id"] == message)["said"]


def reread(who, chat, message, bare=True):
    """The message as a page that holds it already gets it with what changed since; None where it does not. `bare`: the
    page holds it without the words of a voice message (its own or quoted), and so names it (`web/src/chat.tsx`)."""
    rows = show(who, chat)["messages"]
    held = next(row["seq"] for row in rows if row["id"] == message)
    named = dict(bare=str(held)) if bare else {}
    again = show(who, chat, after=rows[-1]["seq"], **{"from": held}, **named)["changed"]
    return next((row for row in again if row["id"] == message), None)


def until(found, seconds=30):
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        if value := found():
            return value
        time.sleep(0.1)
    raise AssertionError("not in time")


def written(who, chat, message):
    """What stands under the player once it waits no more."""
    return until(lambda: (value := said(who, chat, message)) and "waiting" not in value and {"said": value})["said"]


def ask(who, chat, message):
    return who.client.post(f"{CHATS}/{chat}/messages/{message}/text")


def stored(message):
    with connection() as db:
        return db.execute("SELECT said,said_due,said_tries FROM chat_messages WHERE id=%s", (message,)).fetchone()


def test_a_new_voice_message_gets_its_text_and_who_may_hear_it_reads_it(speech, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    guest = invite(anna, chat)
    recognizer("sleep 1\n" + writes(HEARD))
    message, _ = speak(anna, chat)
    after = cursor(ben)
    assert said(ben, chat, message) == dict(waiting=True)
    assert written(ben, chat, message) == dict(text=HEARD)
    assert chat in changed(ben, after), "open pages read again"
    assert show(ben, chat)["speech"] is True
    # A page that has the message already gets the words with what changed since.
    assert reread(ben, chat, message)["said"] == dict(text=HEARD)
    # Lumen's own list of what the guest sees has the words, as the guest hears the recording.
    assert [row.get("said") for row in ok(look(guest["key"]))["messages"]] == [HEARD]
    # Who was not there hears nothing and reads nothing.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert message not in [row["id"] for row in show(cleo, chat)["messages"]]
    assert ask(cleo, chat, message).status_code == 404
    assert not list((speech / "scratch").iterdir())


def test_a_recording_as_browsers_send_it_is_converted_first(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    sound = speech / "take.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:a", "aac",
                    "-b:a", "32k", sound], check=True)
    # The recognizer says how many bytes of sound it got: two seconds as 16 kHz mono.
    recognizer(writes("$(($(wc -c < audio.wav) - 44))"))
    message, _ = speak(anna, chat, sound.read_bytes(), "Sprachnachricht.m4a", "audio/mp4")
    value = written(ben, chat, message)
    assert abs(int(value["text"]) - 2 * 16000 * 2) < 16000, value


def test_taken_back_or_binned_has_no_text(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    guest = invite(anna, chat)
    message, take = speak(anna, chat)
    written(ben, chat, message)
    # In the bin nobody hears it, so nobody reads it; taken out again, both are back.
    binned = ok(anna.client.patch(f"/api/files/{take['id']}",
                                  json=dict(name=take["name"], revision=take["revision"], trashed=True)))
    assert said(ben, chat, message) is None
    assert [row.get("said") for row in ok(look(guest["key"]))["messages"]] == [None]
    assert ask(ben, chat, message).status_code == 404
    ok(anna.client.patch(f"/api/files/{take['id']}",
                         json=dict(name=take["name"], revision=binned["revision"], trashed=False)))
    assert said(ben, chat, message) == dict(text=HEARD)
    ok(anna.client.delete(f"{CHATS}/{chat}/messages/{message}"))
    assert stored(message) == dict(said=None, said_due=None, said_tries=0)
    assert said(ben, chat, message) is None


def test_a_recording_deleted_for_good_takes_its_text_with_it(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    message, take = speak(anna, chat)
    written(ben, chat, message)
    with connection() as db:
        db.execute("DELETE FROM files WHERE id=%s", (take["id"],))
    assert stored(message)["said"] is None
    # A page that shows the words loses them.
    assert reread(ben, chat, message, bare=False)["said"] is None


def test_taken_back_while_it_is_written_ends_the_recognizer(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("echo $$ > child.pid\nexec /bin/sleep 60")
    message, _ = speak(anna, chat)
    until(lambda: list((speech / "scratch").glob("lumen-said-*/child.pid")))
    assert said(ben, chat, message) == dict(waiting=True)
    ok(anna.client.delete(f"{CHATS}/{chat}/messages/{message}"))
    until(lambda: not list((speech / "scratch").iterdir()), 10)
    assert stored(message) == dict(said=None, said_due=None, said_tries=0)


def test_binned_while_it_is_written_stops_saying_so(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("echo $$ > child.pid\nexec /bin/sleep 60")
    message, take = speak(anna, chat)
    until(lambda: list((speech / "scratch").glob("lumen-said-*/child.pid")))
    assert reread(ben, chat, message)["said"] == dict(waiting=True)
    ok(anna.client.patch(f"/api/files/{take['id']}",
                         json=dict(name=take["name"], revision=take["revision"], trashed=True)))
    until(lambda: stored(message) == dict(said=None, said_due=None, said_tries=0))
    # A page that still says it is being written must hear that it is not.
    assert reread(ben, chat, message)["said"] is None


def test_the_words_go_along_when_it_is_forwarded(speech, people):
    anna, ben, cleo = people
    chat, other = group(anna, ben), group(ben, cleo)
    message, _ = speak(anna, chat)
    written(ben, chat, message)
    recognizer("exit 1")
    ok(ben.client.post(f"{CHATS}/{chat}/messages/{message}/forward", json=dict(to=other, key=str(uuid.uuid4()))))
    assert last(cleo, other)["said"] == dict(text=HEARD)


def test_forwarded_while_it_is_written_it_is_written_once(speech, people):
    anna, ben, cleo = people
    chat, other, third = group(anna, ben), group(ben, cleo), group(anna, cleo)
    # Every run of the recognizer says something else.
    recognizer("sleep 1\n" + writes("$(date +%N)"))
    message, _ = speak(anna, chat)
    ok(ben.client.post(f"{CHATS}/{chat}/messages/{message}/forward", json=dict(to=other, key=str(uuid.uuid4()))))
    copy = last(cleo, other)["id"]
    # Passed on again from the copy that still waits.
    ok(cleo.client.post(f"{CHATS}/{other}/messages/{copy}/forward", json=dict(to=third, key=str(uuid.uuid4()))))
    further = last(anna, third)["id"]
    first = written(ben, chat, message)
    assert first["text"] and written(cleo, other, copy) == first and written(anna, third, further) == first


def test_silence_and_a_failing_recognizer_end_honestly_and_can_be_asked_again(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    silent, _ = speak(anna, chat, wav(sample=b"\0\0"))
    assert written(ben, chat, silent) == dict(text="")
    recognizer("exit 1")
    broken, _ = speak(anna, chat)
    assert written(ben, chat, broken) == dict(failed=True)
    recognizer(writes("Doch"))
    ok(ask(ben, chat, broken))
    assert written(ben, chat, broken) == dict(text="Doch")


def test_an_old_message_gets_its_words_when_somebody_asks(speech, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    model = next((speech / "data/speech-models").iterdir())
    weights = model.read_bytes()
    model.unlink()
    # Without the recognizer nothing changes: the message goes out, and no text is offered.
    message, _ = speak(anna, chat)
    assert said(ben, chat, message) == dict() and show(ben, chat)["speech"] is False
    assert stored(message) == dict(said=None, said_due=None, said_tries=0)
    assert ask(ben, chat, message).status_code == 503
    model.write_bytes(weights)
    assert said(ben, chat, message) == dict() and show(ben, chat)["speech"] is True
    # A page that held the message before learns that it can ask.
    assert reread(ben, chat, message)["said"] == dict()
    assert ask(cleo, chat, message).status_code == 404
    # Ben did not send it: whoever reads it may ask.
    ok(ask(ben, chat, message))
    assert written(anna, chat, message) == dict(text=HEARD)


def test_what_waits_is_written_after_a_restart(speech, people, rust_server):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("echo $$ > child.pid\nexec /bin/sleep 60")
    message, _ = speak(anna, chat)
    until(lambda: list((speech / "scratch").glob("lumen-said-*/child.pid")))
    assert stored(message)["said_tries"] == 1
    # Asked to end, as an update does: that start does not count, however often it happens.
    for _ in range(4):
        rust_server.rust_restart(signal.SIGTERM)
        until(lambda: stored(message)["said_tries"] == 1)
    recognizer(writes("Nach dem Neustart"))
    rust_server.rust_restart(signal.SIGKILL)
    assert written(ben, chat, message) == dict(text="Nach dem Neustart")


def test_no_text_is_written_before_lumen_has_opened(speech, people, monkeypatch, rust_server):
    marker = speech / "server-updates" / "maintenance"
    marker.parent.mkdir()
    monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(marker.with_name("control.sock")))
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("echo $$ > child.pid\nexec /bin/sleep 60")
    message, _ = speak(anna, chat)
    until(lambda: list((speech / "scratch").glob("lumen-said-*/child.pid")))
    # An update: the old version ends, and the new one starts while the marker still lies.
    marker.write_text("")
    recognizer(writes("Nach dem Update"))
    rust_server.rust_restart(signal.SIGTERM)
    time.sleep(3)
    assert stored(message)["said_tries"] == 0 and said(ben, chat, message) == dict(waiting=True)
    marker.unlink()
    assert written(ben, chat, message) == dict(text="Nach dem Update")


def long_sound(seconds):
    """Loud all through, with half a second of quiet at 27 s of every 30: where the recording is cut."""
    data = io.BytesIO()
    with wave.open(data, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        loud, quiet = b"\0\x40" * 8000, b"\0\0" * 8000
        stream.writeframes(b"".join(quiet if half % 55 == 54 else loud for half in range(seconds * 2)))
    return data.getvalue()


def test_a_long_message_goes_in_pieces_and_a_dictation_gets_in_between(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    # Each piece says how many bytes of sound it holds.
    recognizer("sleep 1\n" + writes("$(($(wc -c < audio.wav) - 44))"))
    message, _ = speak(anna, chat, long_sound(140))
    until(lambda: list((speech / "scratch").glob("lumen-said-*/audio.wav")))
    with ThreadPoolExecutor(1) as pool:
        dictation = pool.submit(lambda: ben.client.post(
            "/api/speech/dictate", content=wav(), headers={"Content-Type": "audio/wav"}))
        assert ok(dictation.result(timeout=20))["text"]
    assert said(ben, chat, message) == dict(waiting=True), "the dictation did not wait for the whole recording"
    pieces = [int(part) for part in written(ben, chat, message)["text"].split()]
    assert len(pieces) == 6 and sum(pieces) == 140 * 16000 * 2, pieces
    assert all(piece <= 30 * 16000 * 2 for piece in pieces)
    # Cut inside the quiet half second, not at the window's edge.
    assert 27 * 16000 * 2 < pieces[0] < 27.5 * 16000 * 2, pieces


def trash(who, take, trashed=True):
    return ok(who.client.patch(f"/api/files/{take['id']}",
                               json=dict(name=take["name"], revision=take["revision"], trashed=trashed)))


def quoted(who, chat, message):
    return next(row for row in show(who, chat)["messages"] if row["id"] == message)["quote"]["text"]


def test_the_search_finds_what_was_said_and_only_who_may_read_it(speech, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    message, take = speak(anna, chat)
    written(ben, chat, message)
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    for asked in (dict(), dict(chat=chat)):
        hit, = hits(ben, q="zweiter welt", **asked)
        # The passage is the text of the hit; `said` there would be a line of a meeting.
        assert (hit["id"], hit["text"], hit["voice"]) == (message, HEARD, 14) and "said" not in hit
        assert hits(cleo, q="zweiter", **asked) == [], "who joined later"
    # In the bin nobody reads it, so nobody finds it; taken out again it is back; taken back it is gone.
    binned = trash(anna, take)
    assert hits(ben, q="zweiter") == []
    trash(anna, binned, False)
    assert [hit["id"] for hit in hits(ben, q="zweiter")] == [message]
    ok(withdraw(anna, chat, message))
    assert hits(ben, q="zweiter") == []


def test_the_list_quotes_pins_and_threads_show_the_first_words(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    guest = invite(anna, chat)
    message, take = speak(anna, chat)
    written(ben, chat, message)

    def shown():
        view = show(ben, chat)
        return [quoted(ben, chat, reply), pins(ben, chat)[0][1], view["threads"][0]["first"]["text"],
                *(row["quote"]["text"] for row in ok(look(guest["key"]))["messages"] if "quote" in row)]

    assert listed(ben)[chat]["last"]["text"] == HEARD
    ok(pin(ben, chat, message))
    ok(send(ben, chat, "Danke", reply_to=message))
    reply = last(ben, chat)["id"]
    ok(ben.client.post(f"{CHATS}/{chat}/messages",
                       json=dict(text="Im Faden", reply_to=message, in_thread=True, key=str(uuid.uuid4()))))
    assert shown() == [HEARD] * 5, "the quote, the pin, the thread and both quotes of the guest"
    # The message itself keeps them under its player only.
    assert next(row for row in show(ben, chat)["messages"] if row["id"] == message)["text"] == ""
    trash(anna, take)
    assert shown() == [""] * 5


def test_a_page_with_an_answer_gets_the_words_it_quotes(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("exit 1")
    message, take = speak(anna, chat)
    written(ben, chat, message)
    ok(send(ben, chat, "Danke", reply_to=message))
    reply = last(ben, chat)["id"]
    recognizer(writes(HEARD))
    ok(ask(ben, chat, message))
    written(ben, chat, message)
    assert reread(ben, chat, reply)["quote"]["text"] == HEARD
    trash(anna, take)
    assert reread(ben, chat, reply, bare=False)["quote"]["text"] == ""


def test_a_read_brings_back_only_what_can_still_change(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    message, take = speak(anna, chat)
    written(ben, chat, message)
    ok(send(ben, chat, "Danke", reply_to=message))
    recognizer("exit 1")
    broken, _ = speak(anna, chat)
    written(ben, chat, broken)
    rows = show(ben, chat)["messages"]
    reply = next(row["id"] for row in rows if row["text"] == "Danke")
    seq = {row["id"]: row["seq"] for row in rows}

    def again(*bare):
        span = dict(after=rows[-1]["seq"], **{"from": rows[0]["seq"]})
        if bare:
            span["bare"] = ",".join(str(seq[one]) for one in bare)
        return {row["id"]: row for row in show(ben, chat, **span)["changed"]}

    # Nothing new: a voice message with its words does not travel again, nor the answer that quotes them.
    assert again() == {}
    # One without words comes where the page names it.
    assert list(again(broken)) == [broken]
    # The recording goes: what shows its words loses them, unasked.
    trash(anna, take)
    gone = again()
    assert sorted(gone) == sorted([message, reply])
    assert gone[message]["said"] is None and gone[reply]["quote"]["text"] == ""
    assert ben.client.get(f"{CHATS}/{chat}", params=dict(after=rows[-1]["seq"], bare="x")).status_code == 422


def test_written_words_beside_an_unwritten_recording_do_not_hide_it_in_a_quote(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("exit 1")
    message, _ = speak(anna, chat, text="Dazu der Plan")
    written(ben, chat, message)
    ok(send(ben, chat, "Danke", reply_to=message))
    reply = last(ben, chat)["id"]
    recognizer(writes(HEARD))
    ok(ask(ben, chat, message))
    written(ben, chat, message)
    # The quote shows the written words, so the page cannot tell that the spoken ones were missing.
    assert reread(ben, chat, reply, bare=False)["quote"]["text"] == f"Dazu der Plan\n{HEARD}"


def lumen_reads(who, task=None, **arguments):
    return tool_dispatch.invoke(task or running_task(who.account, tools_enabled=True), "lumen_chat_read", arguments)


def messages_read(who, chat, task=None):
    return [row for row in lumen_reads(who, task, chat=chat)["messages"] if "event" not in row]


def test_lumen_reads_and_searches_what_was_said_like_written_words(speech, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    message, take = speak(anna, chat)
    written(ben, chat, message)
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    row, = messages_read(ben, chat)
    assert (row["text"], row["voice_seconds"]) == (HEARD, 14) and "transcript" not in row
    hit, = lumen_reads(ben, query="zweiter")["hits"]
    assert (hit["number"], hit["text"], hit["voice_seconds"]) == (row["number"], HEARD, 14)
    # Who joined later reads and finds nothing of it.
    assert lumen_reads(cleo, query="zweiter")["hits"] == [] and HEARD not in json.dumps(lumen_reads(cleo, chat=chat))
    # Where the question stands in a chat a guest reads along, too: the guest hears it, so these words are read there.
    early = group(anna, ben, name="Fest")
    invite(anna, early)
    heard, _ = speak(anna, early)
    written(ben, early, heard)
    ok(asks(ben, early, "@Lumen was sagt Anna?"))
    task = claimed(turns(ben)[-1]["id"])
    assert [row["text"] for row in messages_read(ben, early, task)][0] == HEARD
    # In the bin nobody reads it, Lumen neither.
    trash(anna, take)
    row, = messages_read(ben, chat)
    assert row["text"] == "" and "transcript" not in row
    assert [hit["chat"] for hit in lumen_reads(ben, query="zweiter")["hits"]] == [early]


def test_lumen_learns_why_a_voice_message_has_no_words(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("echo $$ > child.pid\nexec /bin/sleep 60")
    message, _ = speak(anna, chat)
    row, = messages_read(ben, chat)
    assert (row["text"], row["transcript"]) == ("", dict(waiting=True))
    ok(anna.client.delete(f"{CHATS}/{chat}/messages/{message}"))
    recognizer("exit 1")
    broken, _ = speak(anna, chat)
    written(ben, chat, broken)
    row = messages_read(ben, chat)[-1]
    assert (row["text"], row["transcript"]) == ("", dict(failed=True))


def test_the_cards_she_allows_say_what_was_said(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    message, _ = speak(anna, chat)
    written(ben, chat, message)
    number = messages_read(ben, chat)[0]["number"]

    def card(who=ben, **arguments):
        ok(asks_alone(who, chat, "Antworte ihr"))
        task = claimed(turns(who)[-1]["id"])
        tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, **arguments))
        parked(task)
        step, = waiting(who, task)
        return step

    line = dict(label="Antwort auf", text=f"Anna: {HEARD}")
    assert line in card(text="Gern", answers_number=number)["lines"]
    thread = card(text="Gern", answers_number=number, in_thread=True)["lines"]
    assert dict(label="Im Faden zu", text=f"Anna: {HEARD}") in thread, thread
    assert card(mark=dict(label="Terrasse", numbers=[number]))["body"] == f"Anna: {HEARD}"
    # Everything the guest will read is what she allows, what was said included.
    assert f"Anna: {HEARD}" in card(anna, guest=dict(name="Frau Keller"))["body"]


def test_a_card_names_the_recording_where_nothing_was_written(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    recognizer("exit 1")
    message, take = speak(anna, chat)
    written(ben, chat, message)
    number = messages_read(ben, chat)[0]["number"]
    ok(asks_alone(ben, chat, "Antworte ihr"))
    task = claimed(turns(ben)[-1]["id"])
    tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, text="Gern", answers_number=number))
    parked(task)
    step, = waiting(ben, task)
    assert dict(label="Antwort auf", text=f"Anna: {take['name']}") in step["lines"], step["lines"]


def test_a_routine_that_waits_for_a_word_hears_it_spoken(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    names = {}
    for name, extra in (("Alles", {}), ("Wort", dict(words=["welt"]))):
        made = ok(ben.client.post("/api/routines", json=dict(
            name=name, prompt="Lies.", trigger="chat.message", chat_id=chat, **extra)))
        ok(ben.client.patch("/api/routines/" + made["id"], json=dict(enabled=True, revision=made["revision"])))
        names[made["id"]] = name

    def woken(message):
        with connection() as db:
            rows = db.execute("SELECT payload->>'routine' AS routine FROM events e JOIN chat_messages m ON "
                              "e.payload->>'seq'=m.seq::text AND e.payload->>'id'=m.chat_id::text "
                              "WHERE e.kind='chat.message' AND m.id=%s",
                              (message,)).fetchall()
        return sorted(names[row["routine"]] for row in rows)

    recognizer("sleep 1\n" + writes(HEARD))
    message, _ = speak(anna, chat)
    assert woken(message) == ["Alles"], "when it is sent: who waits for anything written there"
    written(ben, chat, message)
    assert woken(message) == ["Alles", "Wort"], "once the words are there: who waits for one of them"
    # Words asked for long after the message are old news.
    recognizer("exit 1")
    old, _ = speak(anna, chat)
    written(ben, chat, old)
    with connection() as db:
        db.execute("UPDATE chat_messages SET created=created-interval '1 hour' WHERE id=%s", (old,))
    recognizer(writes(HEARD))
    ok(ask(ben, chat, old))
    assert written(ben, chat, old) == dict(text=HEARD) and woken(old) == ["Alles"]
    # Passed on with its words: they are there when it is sent.
    other = group(anna, ben)
    first, _ = speak(anna, other)
    written(ben, other, first)
    ok(anna.client.post(f"{CHATS}/{other}/messages/{first}/forward", json=dict(to=chat, key=str(uuid.uuid4()))))
    assert woken(last(ben, chat)["id"]) == ["Alles", "Wort"]


def test_a_voice_message_sent_with_written_words_keeps_them(speech, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    message, _ = speak(anna, chat, text="Dazu der Plan")
    written(ben, chat, message)
    row, = messages_read(ben, chat)
    assert row["text"] == f"Dazu der Plan\n{HEARD}"


def test_a_report_and_drive_take_the_words_of_a_voice_message(speech, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    message, take = speak(anna, chat)
    written(ben, chat, message)
    # „In Chat & Meet“ at the recording in Drive says its words, as it says written ones.
    places = ok(anna.client.get(f"{CHATS}/linked", params=dict(kind="file", id=take["id"])))["places"]
    assert [place["text"] for place in places] == [HEARD]
    # So does a report of a system made from it.
    broken = system(cleo, "Testsystem")["id"]
    with connection() as db:
        db.execute("INSERT INTO infrastructure_shares(owner_id,user_id,role) VALUES(%s,%s,'manage')", (cleo.id, ben.id))
    report = ok(ben.client.post(f"/api/infrastructure/systems/{broken}/report?owner={cleo.id}",
                                json=dict(from_message=message)))
    detail = ok(ben.client.get(f"/api/infrastructure/incidents/{report['id']}?owner={cleo.id}"))
    assert [HEARD in entry["text"] for entry in detail["entries"] if entry["kind"] == "event"] == [True]
