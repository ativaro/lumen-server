"""The transcript of a meeting (`rust/src/meeting_script.rs`, migration 350): what is said becomes lines of the chat.

LiveKit is the stand-in of `test_chat_meetings`, the recognizer the stand-in of the speech tests: no model runs.
"""
import base64
import json
import os
import signal
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import binary, environment, execute, running_task
from test_chat import CHATS, group, ok, send, texts
from test_chat_lumen import asks_alone, claimed, decide, person, refused, waiting
from test_chat_meetings import MEETINGS, act, enter, guest, livekit as livekit, meetings, report, start
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)
from test_rust_audio_setup import wav
from test_rust_routine_scheduler import clock as clock, ready
from test_rust_wake import row as stored, tasks_of
from test_taskexec_tools import call, value

pytestmark = pytest.mark.usefixtures("isolated_database")
HEARD = "Hallo Welt Zweiter Satz"
MINUTES = "Protokoll: Entschieden: nichts. [00:00] Hallo."


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


@pytest.fixture
def hearing(livekit, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "scratch"))
    (tmp_path / "scratch").mkdir()
    native_worker.speech_engines(monkeypatch)
    livekit.scratch = tmp_path / "scratch"
    return livekit


def said(client, access, age=0, sample=b"\1\0"):
    return client.post(f"{MEETINGS}/{access['meeting']}/speech", params=dict(age_ms=age), content=wav(sample=sample),
                       headers={"Content-Type": "audio/wav", "X-Lumen-Speak": access["ticket"]})


def lines(who, meeting):
    return ok(who.client.get(f"{MEETINGS}/{meeting}/lines"))["lines"]


def later(meeting, column):
    with connection() as db:
        db.execute(f"UPDATE chat_meetings SET {column}=now()-interval '2 minutes' WHERE id=%s", (meeting,))


def test_a_slow_upload_holds_no_place_of_the_recognizer_and_no_second_one_of_its_speaker(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    mine = ok(act(anna, meeting, "join"))
    ok(act(anna, meeting, "script", on=True))
    link, sound, release = meetings(anna)[meeting]["key"], wav(sample=b"\1\0"), threading.Event()
    slow = [ok(enter(link, f"Gast {number}")) for number in range(12)]

    def trickle(access):
        def body():
            yield sound[:100]
            release.wait(30)
            yield sound[100:]
        return rust_server.post(f"{MEETINGS}/{meeting}/speech", content=body(),
                                headers={"Content-Type": "audio/wav", "X-Lumen-Speak": access["ticket"]})

    with ThreadPoolExecutor(len(slow)) as pool:
        held = [pool.submit(trickle, access) for access in slow]
        time.sleep(1)
        try:
            # As many slow ones as there are places, and another still gets through; their speakers hand in no second.
            assert ok(said(rust_server, mine))["line"]
            assert said(rust_server, slow[0]).status_code == 429
        finally:
            release.set()
        assert [answer.result().status_code for answer in held] == [200] * len(slow)
    assert ok(said(rust_server, slow[0]))["line"], "free again"


def recognizer(work):
    """The stand-in recognizer anew, at the path the running server calls."""
    native_worker.script(Path(os.environ["LUMEN_WHISPER_BIN"]), work)


WROTE = """printf '%s' '{"transcription":[{"offsets":{"from":0,"to":900},"text":"Satz"}]}' > transcript.json"""


def until(found, within=30):
    ends = time.monotonic() + within
    while time.monotonic() < ends:
        if found():
            return
        time.sleep(0.2)
    raise AssertionError("not in time")


def test_many_who_speak_at_once_are_all_written_however_long_it_takes(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    link = meetings(anna)[meeting]["key"]
    ok(act(anna, meeting, "script", on=True))
    guests = [ok(enter(link, f"Gast {number}")) for number in range(25)]
    recognizer("sleep 0.2\n" + WROTE)
    # One after another by the time they spoke, handed in all at once: nobody is turned away.
    with ThreadPoolExecutor(len(guests)) as pool:
        answers = list(pool.map(lambda pair: said(rust_server, pair[1], age=(25 - pair[0]) * 3000), enumerate(guests)))
    assert [answer.status_code for answer in answers] == [200] * 25, [answer.text for answer in answers]
    assert any(answer.json().get("waiting") for answer in answers), "the page does not wait for a long line"
    until(lambda: len(lines(anna, meeting)) == 25)
    assert [row["from"] for row in lines(anna, meeting)] == [f"Gast {number} (Gast)" for number in range(25)]
    assert not list(hearing.scratch.iterdir())


def test_a_recognition_that_only_needs_longer_is_written(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    # Longer than the minute a sentence once had, as on a computer many times slower.
    recognizer("sleep 62\n" + WROTE)
    assert ok(said(rust_server, mine))["waiting"]
    until(lambda: lines(anna, meeting), within=150)
    assert [row["words"] for row in lines(anna, meeting)] == ["Satz"]


def test_a_sentence_sent_late_keeps_its_time_and_one_sent_twice_is_written_once(hearing, people, rust_server):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))

    def hand(**params):
        return ok(rust_server.post(f"{MEETINGS}/{meeting}/speech", params=params, content=wav(sample=b"\1\0"),
                                   headers={"Content-Type": "audio/wav", "X-Lumen-Speak": mine["ticket"]}))

    assert hand(age_ms=600_000, began=1)["line"]
    assert hand(age_ms=601_000, began=1)["line"] is None, "sent again"
    assert hand(age_ms=0, began=2)["line"]
    first, _ = lines(anna, meeting)
    with connection() as db:
        ago = db.execute("SELECT extract(epoch FROM now()-said) AS s FROM meeting_lines WHERE seq=%s",
                         (first["number"],)).fetchone()["s"]
    assert 599 < ago < 660, ago
    # What waited long has a later number; Lumen reads it where it was said, as the transcript shows it.
    assert hand(age_ms=900_000, began=3)["line"]
    task = running_task(anna.account, tools_enabled=True)
    read = [row["number"] for row in tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"]
            if row.get("spoken")]
    assert read == [row["number"] for row in lines(anna, meeting)]
    assert read[0] > read[1]


def test_a_database_that_does_not_answer_for_a_moment_costs_no_sentence(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))

    def rename(table, to):
        with connection() as db:
            db.execute(f"ALTER TABLE {table} RENAME TO {to}")

    recognizer("sleep 2\n" + WROTE)
    # First the check of the speaker gets no answer while the recognizer works, then the line cannot be written.
    for count, table in enumerate(("chat_members", "meeting_lines"), 1):
        assert ok(said(rust_server, mine))["waiting"]
        rename(table, table + "_away")
        time.sleep(3)
        rename(table + "_away", table)
        until(lambda: len(lines(anna, meeting)) == count)
    assert [row["words"] for row in lines(anna, meeting)] == ["Satz", "Satz"]


def hand(server, access, sample=b"\1\0", **params):
    """As the page hands in: a recording, or with `ask` or `lost` nothing but what it knows."""
    content = None if params.get("ask") or params.get("lost") else wav(sample=sample)
    return server.post(f"{MEETINGS}/{access['meeting']}/speech", params=params, content=content,
                       headers={"Content-Type": "audio/wav", "X-Lumen-Speak": access["ticket"]})


def stamps(who, meeting):
    """Each line's speaker, words and time in milliseconds, as its receipt names it."""
    return [(row["from"], row["words"], round(datetime.fromisoformat(row["at"]).timestamp() * 1000))
            for row in lines(who, meeting)]


def when(taken):
    return int(taken["receipt"].split(".")[0])


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGKILL], ids=["update", "killed"])
def test_a_server_that_starts_anew_costs_no_sentence_and_writes_none_twice(hearing, people, rust_server, how):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    theirs = ok(enter(meetings(anna)[meeting]["key"], "Jonas"))
    bens = ok(act(ben, meeting, "join"))

    recognizer(WROTE)
    assert ok(hand(rust_server, mine, age_ms=9000, began=1))["line"]
    recognizer("sleep 30\n" + WROTE)
    waiting = [(access, began, ok(hand(rust_server, access, age_ms=age, began=began)))
               for access, began, age in ((mine, 2, 6000), (theirs, 3, 4000), (mine, 4, 2000), (bens, 5, 1000))]
    assert all(taken["waiting"] and taken["receipt"] for _, _, taken in waiting)
    # Asked after, or sent again because the answer got lost: it is one and waits.
    access, began, taken = waiting[0]
    for again in (dict(ask=True, receipt=taken["receipt"]), dict()):
        assert ok(hand(rust_server, access, began=began, **again)) == dict(line=None, waiting=True, receipt=taken["receipt"])
    written = stamps(anna, meeting)
    assert [row[:2] for row in written] == [("Anna", "Satz")]
    # Ben leaves the chat while his waits.
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))

    ok(act(anna, meeting, "end"))
    later(meeting, "ended")
    recognizer(WROTE)
    rust_server.rust_restart(how)
    note = "[Hier fehlt etwas]"
    notes = [("Jonas (Gast)", note, when(waiting[1][2])), ("Anna", note, when(waiting[2][2]))]
    # Asked to end, the server says where something is missing, once per speaker and at their last that waited;
    # killed, it cannot.
    assert stamps(anna, meeting) == written + (notes if how == signal.SIGTERM else [])

    # The room is not back yet. What was taken needs neither it nor the minute after the end, for a guest too.
    hearing.status = 404
    for access, began, taken in waiting[:3]:
        assert ok(hand(rust_server, access, began=began, ask=True, receipt=taken["receipt"])) == dict(line=None, again=True)
        # Without the server's word for it, or with another sound under it, it stays refused.
        assert hand(rust_server, access, began=began).status_code == 409
        assert hand(rust_server, access, began=began, sample=b"\2\0", receipt=taken["receipt"]).status_code == 422
        ok(hand(rust_server, access, began=began, receipt=taken["receipt"]))
    # Who has left the chat hands in nothing more.
    access, began, taken = waiting[3]
    assert hand(rust_server, access, began=began, receipt=taken["receipt"]).status_code == 409

    expected = sorted(written + [(who, "Satz", when(taken)) for who, (_, _, taken) in
                                 zip(("Anna", "Jonas (Gast)", "Anna"), waiting)], key=lambda row: row[2])
    until(lambda: stamps(anna, meeting) == expected)
    # Written is written: asked again or sent again, by this server or the next, it stays one.
    for _ in range(2):
        for access, began, taken in waiting[:3]:
            assert ok(hand(rust_server, access, began=began, ask=True, receipt=taken["receipt"])) == dict(line=None)
            assert ok(hand(rust_server, access, began=began, receipt=taken["receipt"])) == dict(line=None)
            # A page that closes now leaves no note where its sentence stands.
            assert ok(hand(rust_server, access, began=began, lost=True, receipt=taken["receipt"])) == dict(line=None)
        rust_server.rust_restart(how)
    assert stamps(anna, meeting) == expected


def test_a_note_of_a_gap_goes_where_nothing_was_said_and_stays_where_nothing_comes(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    theirs = ok(enter(meetings(anna)[meeting]["key"], "Jonas"))
    recognizer("sleep 30\n" + WROTE)
    quiet = ok(hand(rust_server, theirs, age_ms=5000, began=1))
    # Behind a sentence that waits, so it waits as well, whatever it holds.
    silent = ok(hand(rust_server, mine, age_ms=3000, began=2, sample=b"\0\0"))
    assert silent["waiting"]
    rust_server.rust_restart(signal.SIGTERM)
    assert [row["words"] for row in lines(anna, meeting)] == ["[Hier fehlt etwas]"] * 2
    recognizer(WROTE)
    # Anna's turns out to have no words: its note goes. Jonas's page is gone: his stays.
    assert ok(hand(rust_server, mine, began=2, sample=b"\0\0", receipt=silent["receipt"])) == dict(line=None)
    until(lambda: stamps(anna, meeting) == [("Jonas (Gast)", "[Hier fehlt etwas]", when(quiet))])
    # A page that closes before it noticed the new server says so for what it still held.
    gone = ok(hand(rust_server, mine, began=3, ask=True, receipt=silent["receipt"].replace(".", "0.", 1)))
    assert gone == dict(line=None, again=True), "a changed receipt is none"
    recognizer("sleep 30\n" + WROTE)
    held = ok(hand(rust_server, mine, age_ms=1000, began=4))
    rust_server.rust_restart()
    assert ok(hand(rust_server, mine, began=4, lost=True, receipt=held["receipt"]))["line"]
    assert stamps(anna, meeting)[-1] == ("Anna", "[Hier fehlt etwas]", when(held))


def test_the_lag_clears_when_the_last_that_waited_had_no_words(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    theirs = ok(enter(meetings(anna)[meeting]["key"], "Jonas"))

    def data():
        return [(body["topic"], "late" in json.loads(base64.b64decode(body["data"])))
                for method, body, _ in hearing.calls if method == "SendData"]

    # The last that waits turns out to be noise: no caption comes, so the room is told. It is the longer recording.
    recognizer("sleep 2\n[ $(wc -c < audio.wav) -gt 5000 ] && " + WROTE.replace("Satz", "[Musik]")
               + " || " + WROTE)
    ok(hand(rust_server, mine, age_ms=40_000, began=1))
    ok(hand(rust_server, theirs, began=2, sample=b"\1\0\1\0"))
    until(lambda: data() == [("line", True), ("caught-up", False)])
    hearing.calls.clear()
    assert ok(hand(rust_server, mine, began=3, sample=b"\0\0")) == dict(line=None), "nothing is ahead of it"
    assert data() == [("caught-up", False)]


def test_a_sentence_the_database_would_not_keep_is_handed_in_again(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))

    def rename(table, to):
        with connection() as db:
            db.execute(f"ALTER TABLE {table} RENAME TO {to}")

    recognizer("sleep 2\n" + WROTE)
    taken = ok(hand(rust_server, mine, began=1))
    ask = lambda: hand(rust_server, mine, began=1, ask=True, receipt=taken["receipt"])
    rename("meeting_lines", "meeting_lines_away")
    # Longer than all the pauses together: then the server forgets it and no longer says that it waits.
    ends = time.monotonic() + 90
    while ask().status_code == 200:
        assert time.monotonic() < ends
        time.sleep(1)
    rename("meeting_lines_away", "meeting_lines")
    assert ok(ask()) == dict(line=None, again=True)
    recognizer(WROTE)
    assert ok(hand(rust_server, mine, began=1, receipt=taken["receipt"]))["line"]
    assert stamps(anna, meeting) == [("Anna", "Satz", when(taken))]


def test_where_a_sentence_could_not_be_written_the_transcript_says_so(hearing, people, rust_server):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    theirs = ok(enter(meetings(anna)[meeting]["key"], "Jonas"))

    def note(access):
        return rust_server.post(f"{MEETINGS}/{meeting}/speech", params=dict(age_ms=1000, began=7, lost=True),
                                headers={"X-Lumen-Speak": access["ticket"]})

    # What the recognizer cannot do, after a second try.
    recognizer("exit 1")
    assert ok(said(rust_server, theirs, age=5000))["line"]
    # What the page had and cannot send any more, said once.
    hearing.status = 404
    assert ok(note(mine))["line"] and ok(note(mine))["line"] is None
    hearing.status = 200
    assert [(row["from"], row["words"]) for row in lines(anna, meeting)] == [
        ("Jonas (Gast)", "[Hier fehlt etwas]"), ("Anna", "[Hier fehlt etwas]")]
    # Long after the end a member may still leave the note, a guest may not; the words themselves no longer arrive.
    ok(act(anna, meeting, "end"))
    later(meeting, "ended")
    assert said(rust_server, mine).status_code == 409
    assert note(theirs).status_code == 409
    again = rust_server.post(f"{MEETINGS}/{meeting}/speech", params=dict(age_ms=1000, began=8, lost=True),
                             headers={"X-Lumen-Speak": mine["ticket"]})
    assert ok(again)["line"]
    assert len(lines(anna, meeting)) == 2, "one note for one gap"


def test_what_waits_when_a_meeting_ends_arrives_and_only_then_come_the_minutes(hearing, people, clock, rust_server):
    anna, ben, cleo = people
    chat = group(anna, ben)
    job = ready(anna.client, prompt="Schreib das Protokoll.", trigger="meeting.ended", chat_id=chat, once=True)
    meeting = ok(start(anna, chat))["id"]
    link = meetings(anna)[meeting]["key"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    theirs = [ok(enter(link, f"Gast {number}")) for number in range(3)]
    ok(said(rust_server, mine))
    recognizer("sleep 3\n" + WROTE)
    for access in theirs:
        assert ok(said(rust_server, access))["waiting"]
    ok(act(anna, meeting, "end"))

    def aged():
        with connection() as db:
            db.execute("UPDATE events SET created=created-interval '2 minutes' WHERE kind='meeting.ended'")

    def tick():
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (job["id"],))
        return clock()

    def fresh():
        with connection() as db:
            return db.execute("SELECT created>now()-interval '1 minute' AS new FROM events WHERE kind='meeting.ended'").fetchone()["new"]

    # The minute after the end passes while a guest's sentences still wait: each one written starts it anew.
    aged()
    assert len(lines(anna, meeting)) < 4, "sentences still wait"
    until(fresh)
    assert tick() == 0, "the minutes do not start while sentences wait"
    until(lambda: len(lines(anna, meeting)) == 4)
    time.sleep(0.5)
    assert tick() == 0
    aged()
    assert tick() == 1 and len(tasks_of(job["id"])) == 1


def test_after_a_start_the_minutes_of_a_meeting_with_a_gap_wait_their_minute_again(hearing, people, clock, rust_server):
    anna, ben, _ = people
    chat = group(anna, ben)
    job = ready(anna.client, prompt="Schreib das Protokoll.", trigger="meeting.ended", chat_id=chat, once=True)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    ok(hand(rust_server, mine, began=1, lost=True))
    ok(act(anna, meeting, "end"))

    def aged():
        with connection() as db:
            db.execute("UPDATE events SET created=created-interval '2 minutes' WHERE kind='meeting.ended'")

    def tick():
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (job["id"],))
        return clock()

    # An update takes longer than the minute: the pages get theirs after the server is back.
    aged()
    rust_server.rust_restart()
    assert tick() == 0
    aged()
    assert tick() == 1
    run, = tasks_of(job["id"])
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed' WHERE id=%s", (run["id"],))
    history = anna.client.get(f"/api/routines/{job['id']}/history").json()
    assert history[0]["arrivals"] == ["Neues in 1 Chat.", "Die neuen Sachen bleiben offen."]
    second = ok(start(anna, chat))["id"]
    assert ok(act(anna, second, "script", on=True))["first"]
    ok(act(anna, second, "end"))


def test_the_minutes_are_held_back_only_once_lumen_has_opened(hearing, people, monkeypatch, tmp_path, rust_server):
    marker = tmp_path / "server-updates" / "maintenance"
    marker.parent.mkdir()
    monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(marker.with_name("control.sock")))
    anna, ben, _ = people
    chat = group(anna, ben)
    ready(anna.client, prompt="Schreib das Protokoll.", trigger="meeting.ended", chat_id=chat, once=True)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    ok(hand(rust_server, mine, began=1, lost=True))
    ok(act(anna, meeting, "end"))

    def fresh():
        with connection() as db:
            return db.execute("SELECT created>now()-interval '1 minute' AS new FROM events WHERE kind='meeting.ended'"
                              ).fetchone()["new"]

    with connection() as db:
        db.execute("UPDATE events SET created=created-interval '2 minutes' WHERE kind='meeting.ended'")
    # The new version starts while the marker still lies: nothing is changed, so a way back loses nothing.
    marker.write_text("")
    rust_server.rust_restart()
    time.sleep(2)
    assert not fresh()
    marker.unlink()
    # The API leaves it to the worker, which need not have seen the mark: a repeated opening makes the worker anew.
    worker = subprocess.Popen([str(binary()), "worker"], env=environment())
    try:
        until(fresh)
    finally:
        worker.terminate()
        worker.wait(timeout=60)


def test_any_member_switches_the_transcript_and_everyone_is_told(hearing, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    link = meetings(anna)[meeting]["key"]
    assert ok(act(ben, meeting, "join"))["script"] is False and ok(enter(link))["script"] is False
    assert meetings(ben)[meeting]["script"] is False
    hearing.calls.clear()
    assert ok(act(ben, meeting, "script", on=True)) == dict(script=True, first=True, chat=chat)
    method, body, _ = hearing.calls[-1]
    assert method == "UpdateRoomMetadata" and json.loads(body["metadata"]) == dict(script=True)
    # Whoever comes to the entrance sees it before joining, a guest too.
    assert meetings(anna)[meeting]["script"] is True
    assert ok(guest().post(f"{MEETINGS}/guest", json=dict(key=link)))["script"] is True
    assert ok(enter(link))["script"] is True
    assert ok(act(anna, meeting, "script", on=False))["script"] is False
    # Where the page could not make the job for the minutes, whoever switches on next is asked to; one that waits is
    # enough.
    assert ok(act(anna, meeting, "script", on=True))["first"] is True, "nobody made one"
    assert ok(act(ben, meeting, "script", on=True))["first"] is False, "it runs already"
    ready(anna.client, prompt="Protokoll.", trigger="meeting.ended", chat_id=chat, once=True)
    ok(act(anna, meeting, "script", on=False))
    assert ok(act(ben, meeting, "script", on=True))["first"] is False, "one waits"
    assert act(cleo, meeting, "script", on=False).status_code == 404
    assert guest().post(f"{MEETINGS}/{meeting}/script", json=dict(on=False)).status_code in (401, 403)

    # Never "it runs" where the room cannot be told or nothing hears.
    ok(act(anna, meeting, "script", on=False))
    hearing.status = 500
    assert act(anna, meeting, "script", on=True).status_code == 502
    hearing.status = 200
    assert meetings(anna)[meeting]["script"] is False
    assert ok(anna.client.get(MEETINGS))["hears"] is True
    os.remove(os.environ["LUMEN_WHISPER_BIN"])
    refused = act(anna, meeting, "script", on=True)
    assert refused.status_code == 503 and "Spracherkennung" in refused.json()["detail"]
    assert ok(anna.client.get(MEETINGS))["hears"] is False, "the page then offers no switch"


def test_what_is_said_stands_under_the_speakers_name_and_no_sound_stays(hearing, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    mine = ok(act(anna, meeting, "join"))
    theirs = ok(enter(meetings(anna)[meeting]["key"], "Jonas"))
    off = said(anna.client, mine)
    assert off.status_code == 409 and off.json()["detail"] == "Die Mitschrift ist aus."
    ok(act(anna, meeting, "script", on=True))
    hearing.calls.clear()
    number = ok(said(anna.client, mine, age=5000))["line"]
    (asked, who, _), (sent, caption, _) = hearing.calls
    assert (asked, who["identity"], sent, caption["topic"]) == ("GetParticipant", anna.id, "SendData", "line")
    assert json.loads(base64.b64decode(caption["data"])) == {"number": number, "from": "Anna", "words": HEARD}
    ok(said(guest(), theirs))
    assert ok(said(anna.client, mine, sample=b"\0\0")) == {"line": None}, "silence is no line"
    assert [(row["from"], row["words"]) for row in lines(anna, meeting)] == [("Anna", HEARD), ("Jonas (Gast)", HEARD)]
    assert lines(ben, meeting) == lines(anna, meeting)
    assert not list(hearing.scratch.iterdir()) and ok(anna.client.get("/api/files")) == []

    # Nobody outside reads or speaks, and nobody speaks as another.
    assert cleo.client.get(f"{MEETINGS}/{meeting}/lines").status_code == 404
    # A guest has no account to read with: the transcript is the chat's members', whether it runs or is over.
    assert guest().get(f"{MEETINGS}/{meeting}/lines").status_code == 401
    other = ok(act(cleo, ok(start(cleo, group(cleo, ben, name="Andere")))["id"], "join"))
    for ticket in (other["ticket"], mine["ticket"][:-4] + "AAAA", ""):
        assert said(anna.client, dict(mine, ticket=ticket)).status_code == 401
    hearing.status = 404
    gone = said(guest(), theirs)
    assert gone.status_code == 404 and "nicht in der Besprechung" in gone.json()["detail"]
    hearing.status = 200
    bens = ok(act(ben, meeting, "join"))
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert said(ben.client, bens).status_code == 409, "who has left the chat speaks no more"
    assert ben.client.get(f"{MEETINGS}/{meeting}/lines").status_code == 404, "nor reads"

    # What was said just before it went off, or before the meeting ended, still arrives.
    ok(act(anna, meeting, "script", on=False))
    assert ok(said(anna.client, mine))["line"]
    later(meeting, "script_switched")
    assert said(anna.client, mine).status_code == 409
    ok(act(anna, meeting, "script", on=True))
    ok(act(anna, meeting, "end"))
    hearing.calls.clear()
    assert ok(said(anna.client, mine))["line"] and hearing.calls == [], "there is no room left to ask"
    assert said(guest(), theirs).status_code == 409, "a guest says nothing after the end"
    later(meeting, "ended")
    assert said(anna.client, mine).status_code == 409
    assert len(lines(anna, meeting)) == 4


def test_lumen_reads_what_was_said_and_only_a_watched_word_wakes(hearing, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    ok(send(anna, chat, "Gleich geht es los"))
    watched = {}
    for name, extra in (("Alles", {}), ("Wort", dict(words=["welt"]))):
        made = ok(ben.client.post("/api/routines",
                                  json=dict(name=name, prompt="Lies.", trigger="chat.message", chat_id=chat, **extra)))
        ok(ben.client.patch("/api/routines/" + made["id"], json=dict(enabled=True, revision=made["revision"])))
        watched[name] = made["id"]
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    number = ok(said(anna.client, ok(act(anna, meeting, "join"))))["line"]
    with connection() as db:
        woken = db.execute("SELECT payload->>'routine' AS routine FROM events WHERE kind='chat.message' "
                           "AND payload->>'seq'=%s", (str(number),)).fetchall()
    assert [row["routine"] for row in woken] == [watched["Wort"]]
    ok(send(ben, chat, "Bis gleich"))

    task = running_task(ben.account, tools_enabled=True)
    read = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))["messages"]
    assert [(row["from"], row["text"], row.get("spoken", False)) for row in read if "event" not in row] == [
        ("Anna", "Gleich geht es los", False), ("Anna", HEARD, True), ("Ben", "Bis gleich", False)]
    assert [row["number"] for row in read] == sorted(row["number"] for row in read)
    assert [row["at"] for row in read if row.get("spoken")] == ["00:00"], read
    searched = tool_dispatch.invoke(task, "lumen_chat_read", dict(query="zweiter"))
    hit, = searched["hits"]
    assert (hit["from"], hit["spoken"], hit["number"]) == ("Anna", True, number)
    assert hit["at"] == "00:00"
    # Lumen links a spoken line like a message, and that link opens the transcript at it.
    assert "it opens the transcript at that line" in searched["sources"] and "without a link" not in searched["sources"]
    assert ok(ben.client.get(f"{CHATS}/{chat}", params=dict(at=number)))["spoken"] == dict(meeting=meeting, line=number)

    # Who joins the chat later reads nothing that was said before.
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert lines(cleo, meeting) == []
    hers = running_task(cleo.account, tools_enabled=True)
    assert HEARD not in json.dumps(tool_dispatch.invoke(hers, "lumen_chat_read", dict(chat=chat)))


def test_a_guest_who_takes_a_name_is_no_named_sender(hearing, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    watched = {}
    for name, extra in (("Jeder", {}), ("Nur Anna", dict(senders=["Anna"]))):
        made = ok(ben.client.post("/api/routines", json=dict(
            name=name, prompt="Lies.", trigger="chat.message", chat_id=chat, words=["welt"], **extra)))
        ok(ben.client.patch("/api/routines/" + made["id"], json=dict(enabled=True, revision=made["revision"])))
        watched[name] = made["id"]
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    theirs = ok(enter(meetings(anna)[meeting]["key"], "Anna"))

    def woken(number):
        with connection() as db:
            rows = db.execute("SELECT payload->>'routine' AS routine FROM events WHERE kind='chat.message' "
                              "AND payload->>'seq'=%s", (str(number),)).fetchall()
        return sorted(row["routine"] for row in rows)

    assert woken(ok(said(guest(), theirs))["line"]) == [watched["Jeder"]]
    assert woken(ok(said(anna.client, mine))["line"]) == sorted(watched.values())


def test_the_protocol_is_an_ordinary_job_that_runs_once_after_a_meeting_with_a_transcript(
        hearing, people, clock, monkeypatch):
    anna, ben, cleo = people
    chat = group(anna, ben)

    def meeting(transcript):
        meeting = ok(start(anna, chat))["id"]
        if transcript:
            ok(act(anna, meeting, "script", on=True))
            ok(said(anna.client, ok(act(anna, meeting, "join"))))
        ok(act(anna, meeting, "end"))
        return ok(anna.client.get(f"{CHATS}/{chat}"))["messages"][-1]

    # What the page makes when the transcript is switched on: a paused job of the person, then switched on.
    job = ready(anna.client, prompt="Schreib das Protokoll.", trigger="meeting.ended", chat_id=chat, once=True)
    assert (job["once"], str(job["chat_id"])) == (True, chat)
    # A time has its next one anyway, and only a chat of her own can be watched.
    for body in (dict(trigger="interval", once=True), dict(trigger="meeting.ended")):
        assert anna.client.post("/api/routines", json=dict(name="Nein", prompt="x", **body)).status_code == 422
    assert cleo.client.post("/api/routines", json=dict(name="Nein", prompt="x", trigger="meeting.ended",
                                                       chat_id=chat)).status_code == 404

    # Who turns a start on news into one by the clock keeps a routine that runs again.
    other = ok(anna.client.post("/api/routines", json=dict(name="Später", prompt="x", trigger="file.created", once=True)))
    edited = ok(anna.client.put(f"/api/routines/{other['id']}", json=dict(
        name="Später", prompt="x", trigger="interval", revision=other["revision"])))
    assert edited["once"] is False

    def aged():
        with connection() as db:
            db.execute("UPDATE events SET created=created-interval '2 minutes' WHERE kind='meeting.ended'")

    def tick():
        with connection() as db:
            db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (job["id"],))
        return clock()

    quiet = meeting(transcript=False)
    assert (quiet["note"], quiet["text"]) == ("meeting", "")
    assert tick() == 0 and tasks_of(job["id"]) == [], "without a transcript there is nothing to write up"

    silent = ok(start(anna, chat))["id"]
    ok(act(anna, silent, "script", on=True))
    ok(act(anna, silent, "end"))
    aged()
    assert tick() == 0 and tasks_of(job["id"]) == [], "a transcript nobody spoke into uses up no job"

    # The one sentence of this meeting is still on its way when it ends.
    last = ok(start(anna, chat))["id"]
    ok(act(anna, last, "script", on=True))
    mine = ok(act(anna, last, "join"))
    ok(act(anna, last, "end"))
    over = ok(anna.client.get(f"{CHATS}/{chat}"))["messages"][-1]
    assert over["note"] == "meeting" and uuid.UUID(over["text"])
    ok(said(anna.client, mine))
    # The waiting job now has this meeting: one that follows at once gets its own.
    follows = ok(start(anna, chat))["id"]
    assert ok(act(anna, follows, "script", on=True))["first"] is True
    ok(act(anna, follows, "end"))
    assert tick() == 0, "a minute for what is still on the way"
    aged()
    assert tick() == 1
    run, = tasks_of(job["id"])
    news = json.loads(run["prompt"].rsplit("\n", 1)[1])["neu"]
    assert news == [dict(art="meeting.ended", id=chat, ab=over["seq"], bis=over["seq"])]
    assert stored(job["id"])["ended"] is not None, "one meeting, one protocol"
    assert job["id"] not in [row["id"] for row in ok(anna.client.get("/api/routines"))]

    # The run itself, nobody watching and its routine already over: it reads what was said and asks before it sends.
    def model(turn, *_):
        read = value(call(turn["_native"], "lumen_chat_read", dict(chat=chat), 1))
        assert [row["text"] for row in read["messages"] if row.get("spoken")] == [HEARD]
        assert over["seq"] in [row["number"] for row in read["messages"] if row.get("event") == "meeting"]
        # The minutes answer the note of the meeting.
        asked = dict(chat=chat, text=MINUTES, answers_number=over["seq"])
        assert value(call(turn["_native"], "lumen_chat_write", asked, 2))["sent"] is False
        return "Das Protokoll wartet auf dein Erlauben."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(str(run["id"]))
    assert MINUTES not in texts(ben, chat)
    with connection() as db:
        state = db.execute("SELECT state,error FROM tasks WHERE id=%s", (run["id"],)).fetchone()
    assert state["state"] == "waiting_approval", state["error"]
    row, = waiting(anna, run)
    assert row["lines"] == [dict(label="Antwort auf", text="Besprechung beendet")], "not the id the note carries"
    ok(decide(anna, run, row["id"], True))
    sent = ok(ben.client.get(f"{CHATS}/{chat}"))["messages"][-1]
    assert (sent["text"], sent["reply"], sent["quote"]["note"], sent["quote"]["text"]) == (MINUTES, over["id"], "meeting", "")
    # The page opens the transcript of the meeting the minutes answer: the quote names it, the note's words stay empty.
    assert sent["quote"]["meeting"] == over["text"]
    # People do not answer a note, and Lumen only this one kind.
    assert send(ben, chat, "Danke", reply_to=over["id"]).status_code == 400
    created = ok(anna.client.get(f"{CHATS}/{chat}"))["messages"][0]
    assert created["note"] == "created"
    other = running_task(anna.account, tools_enabled=True)
    with pytest.raises(Exception, match="gibt es nicht"):
        tool_dispatch.invoke(other, "lumen_chat_write", dict(chat=chat, text="x", answers_number=created["seq"]))
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (run["id"],))
    meeting(transcript=True)
    aged()
    assert tick() == 0 and len(tasks_of(job["id"])) == 1


def test_an_empty_room_ends_a_set_meeting_once_its_time_has_come_and_something_was_written_down(hearing, people):
    anna, ben, _ = people
    planned = ok(start(anna, group(anna, ben), starts="2099-01-01T10:00:00Z"))["id"]
    ok(act(anna, planned, "script", on=True))
    ok(said(anna.client, ok(act(anna, planned, "join"))))
    ok(report(planned))
    assert planned in meetings(anna), "before its time someone only looked in"
    later(planned, "starts")
    ok(report(planned))
    assert planned not in meetings(anna)


def test_a_meeting_called_off_before_its_time_leaves_no_note(hearing, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    planned = ok(start(anna, chat, starts="2099-01-01T10:00:00Z"))["id"]
    ok(act(anna, planned, "end"))
    assert [row["note"] for row in ok(anna.client.get(f"{CHATS}/{chat}"))["messages"]] == ["created"]


def test_what_was_said_in_a_running_meeting_is_all_found_with_the_chat_tool(hearing, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    said_words = [f"Satz {number}" for number in range(60)]
    with connection() as db:
        began = db.execute("SELECT created FROM chat_meetings WHERE id=%s", (meeting,)).fetchone()["created"]
        for words in said_words:
            db.execute("INSERT INTO meeting_lines(chat_id,meeting_id,speaker,said,words) "
                       "VALUES(%s,%s,'Gast',clock_timestamp(),%s)", (chat, meeting, words))
    # „Nur ich“, while the meeting is on: more than one reading holds, and the one before reaches its beginning.
    task = claimed(ok(asks_alone(anna, chat, "Was hab ich in dieser Besprechung verpasst?"))["task"])
    newest = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat))
    assert newest["older"]
    older = tool_dispatch.invoke(task, "lumen_chat_read", dict(chat=chat, before=newest["messages"][0]["number"]))
    spoken = [row for row in older["messages"] + newest["messages"] if row.get("spoken")]
    assert [row["text"] for row in spoken] == said_words
    assert all(datetime.fromisoformat(row["time"]) >= began for row in spoken)


def test_asked_while_the_meeting_runs_lumen_reads_what_was_said_by_then(hearing, people, monkeypatch):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    read = []

    def model(turn, *_):
        rows = value(call(turn["_native"], "lumen_chat_read", dict(chat=chat), 1))["messages"]
        read.append([row["number"] for row in rows if row.get("spoken")])
        return "Bisher: Hallo [00:00]."

    monkeypatch.setattr(native_worker, "respond", model)
    before = ok(said(anna.client, mine))["line"]
    first = ok(asks_alone(anna, chat, "Was hab ich in dieser Besprechung verpasst?"))["task"]
    execute(first)
    # The meeting goes on; the further question of the same conversation reads the new sentence too.
    after = ok(said(anna.client, mine))["line"]
    again = ok(anna.client.post(f"{CHATS}/{chat}/lumen", json=dict(
        key=str(uuid.uuid4()), prompt="Und seither?", after=first)))["task"]
    execute(again)
    assert read == [[before], [before, after]]
    with connection() as db:
        parent = db.execute("SELECT parent_id FROM tasks WHERE id=%s", (again,)).fetchone()["parent_id"]
    assert str(parent) == first
    # A member of the server who is not in the chat gets nothing, neither by asking nor by reading.
    assert asks_alone(cleo, chat, "Was hab ich in dieser Besprechung verpasst?").status_code == 404
    assert "Hallo" not in refused(running_task(cleo.account, tools_enabled=True), "lumen_chat_read", dict(chat=chat))


def test_an_update_while_a_caption_is_on_its_way_leaves_no_note_beside_the_words(hearing, people, rust_server):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben)))["id"]
    ok(act(anna, meeting, "script", on=True))
    mine = ok(act(anna, meeting, "join"))
    recognizer(WROTE)
    hearing.slow = 4
    taken = ok(hand(rust_server, mine, age_ms=3000, began=1))
    # The words stand already; only the caption to the room is still under way.
    assert taken["waiting"] and [row["words"] for row in lines(anna, meeting)] == ["Satz"]
    rust_server.rust_restart(signal.SIGTERM)
    hearing.slow = 0
    ok(hand(rust_server, mine, began=1, ask=True, receipt=taken["receipt"]))
    assert [row["words"] for row in lines(anna, meeting)] == ["Satz"]
