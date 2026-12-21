"""The transcript of a meeting (`rust/src/meeting_script.rs`, migration 350): what is said becomes lines of the chat.

LiveKit is the stand-in of `test_chat_meetings`, the recognizer the stand-in of the speech tests: no model runs.
"""
import base64
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_chat import CHATS, group, ok, send, texts
from test_chat_lumen import asks_alone, claimed, decide, person, waiting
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
    os.remove(os.environ["LUMEN_WHISPER_BIN"])
    refused = act(anna, meeting, "script", on=True)
    assert refused.status_code == 503 and "Spracherkennung" in refused.json()["detail"]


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
    hit, = tool_dispatch.invoke(task, "lumen_chat_read", dict(query="zweiter"))["hits"]
    assert (hit["from"], hit["spoken"], hit["number"]) == ("Anna", True, number)
    assert hit["at"] == "00:00"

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
