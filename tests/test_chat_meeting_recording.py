"""The recording of a meeting (`rust/src/meeting_recording.rs`): pieces from the page of who records, one file that
says its length and can be wound, in her Drive and in the chat.

LiveKit is the stand-in of `test_chat_meetings.py`; the films are made with FFmpeg the way a browser hands them over,
written as a stream, so they name no length.
"""
import json
import os
import subprocess
import time
import uuid
from functools import cache
from pathlib import Path

import pytest

from database import connection
from test_chat import CHATS, group, ok, person, show
from test_chat_guests import fetch, invite, look
from test_chat_meetings import MEETINGS, invited, livekit, meetings, people, start  # noqa: F401  (fixtures)
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)

WEBM = "video/webm;codecs=vp8,opus"
MP4 = "video/mp4;codecs=avc1.4d002a,opus"


@cache
def film(kind):
    """Three seconds of a moving picture with a tone, as a stream like a browser's recorder writes it."""
    codec, out = (("libvpx", ["-f", "webm"]) if kind == WEBM
                  else ("libx264", ["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof"]))
    return subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=15", "-f", "lavfi", "-i",
                           "sine=frequency=440", "-t", "3", "-c:v", codec, "-g", "15", "-c:a", "libopus", *out, "pipe:1"],
                          check=True, capture_output=True).stdout


def probe(data, tmp_path):
    path = tmp_path / "got"
    path.write_bytes(data)
    found = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_name",
                                       "-of", "json", path], check=True, capture_output=True).stdout)
    return float(found["format"].get("duration", 0)), sorted(row["codec_name"] for row in found["streams"])


def url(meeting, recording, rest=""):
    return f"{MEETINGS}/{meeting}/recording/{recording}{rest}"


def record(who, meeting, kind=WEBM, name="Aufnahme Gartenhaus.webm", recording=None):
    recording = recording or str(uuid.uuid4())
    return recording, who.client.post(url(meeting, recording), json=dict(name=name, kind=kind))


def part(who, meeting, recording, offset, data):
    return who.client.put(url(meeting, recording), params=dict(offset=offset), content=data)


def finish(who, meeting, recording):
    return who.client.post(url(meeting, recording, "/finish"), json={})


def held(recording):
    return Path(os.environ["LUMEN_DATA"]) / "meeting-recordings" / recording


def filed(who, chat, count=1):
    """The file messages of the chat, once `count` of them are there."""
    for _ in range(300):
        rows = [row for row in show(who, chat)["messages"] if row["file"]]
        if len(rows) >= count:
            return rows
        time.sleep(0.1)
    raise AssertionError("the recording did not reach the chat")


def gone(recording):
    for _ in range(100):
        if not held(recording).exists():
            return True
        time.sleep(0.1)
    return False


def waits(who, recording):
    """The Mitteilung that says a recording waits for room."""
    with connection() as db:
        return db.execute("SELECT title,body,kind,read,resolved,archived,updated FROM notifications WHERE user_id=%s AND source_key=%s",
                          (who.id, f"meeting-recording:{recording}")).fetchall()


def told(live, who):
    """What the room was last told of this person."""
    return [body["attributes"] for method, body, _ in live.calls
            if method == "UpdateParticipant" and body["identity"] == who.id][-1]


@pytest.mark.parametrize("kind,extension,mime,codecs", [
    (WEBM, "webm", "video/webm", ["opus", "vp8"]),
    # Sound that not every player takes in MP4 is rewritten; the picture stays.
    (MP4, "mp4", "video/mp4", ["aac", "h264"]),
])
def test_a_recording_ends_as_one_file_with_its_length_in_drive_and_chat(livekit, people, tmp_path, kind, extension, mime, codecs):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    name = f"Aufnahme Gartenhaus.{extension}"
    recording, started = record(anna, meeting, kind, name)
    ok(started)
    assert told(livekit, anna) == dict(recording="1")

    data = film(kind)
    assert extension == "mp4" or b"\x1c\x53\xbb\x6b" not in data, "a stream has no index to wind by"
    third = len(data) // 3
    for offset in (0, third, 2 * third):
        assert ok(part(anna, meeting, recording, offset, data[offset:offset + third if offset < 2 * third else None]))["offset"] > offset
    # A part whose answer was lost comes again and changes nothing; a gap is refused.
    assert ok(part(anna, meeting, recording, third, data[third:2 * third]))["offset"] == len(data)
    assert part(anna, meeting, recording, len(data) + 5, b"later").status_code == 409

    # Left unread for later: the file the server files afterwards is not her writing there.
    ok(anna.client.post(f"{CHATS}/{chat}/read", json=dict(unread=True)))
    ok(finish(anna, meeting, recording))
    assert told(livekit, anna) == dict(recording="")
    row = filed(ben, chat)[-1]
    assert show(anna, chat)["left_unread"] is True
    assert (row["sender"], row["text"], row["file"]["name"], row["file"]["mime"]) == (anna.id, "", name, mime)
    message = f"{CHATS}/{chat}/messages/{row['id']}/file"
    got = ben.client.get(message, params=dict(preview=1))
    assert got.status_code == 200 and got.headers["content-type"] == mime and got.headers["content-disposition"].startswith("inline")
    seconds, found = probe(got.content, tmp_path)
    assert 2.5 < seconds < 3.6 and found == codecs
    # What a player needs to wind in it: the index of a WebM, the moov of an MP4 before its data.
    assert (b"\x1c\x53\xbb\x6b" in got.content if extension == "webm" else got.content.index(b"moov") < got.content.index(b"mdat"))
    wound = ben.client.get(message, headers=dict(range="bytes=100-199"), params=dict(preview=1))
    assert (wound.status_code, wound.content) == (206, got.content[100:200])
    # It is an ordinary file of Anna's Drive, and nothing of the folder here is left.
    assert [f["name"] for f in ok(anna.client.get("/api/files"))] == [name]
    assert gone(recording)
    # Done is done: said again, nothing happens, and nothing more comes to it.
    ok(finish(anna, meeting, recording))
    assert part(anna, meeting, recording, 0, b"again").status_code == 404
    assert len(filed(ben, chat)) == 1


def test_it_survives_the_end_of_the_meeting_and_a_page_that_is_gone(livekit, people, tmp_path):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    recording, started = record(ben, meeting)
    ok(started)
    data = film(WEBM)
    cut = len(data) * 2 // 3
    ok(part(ben, meeting, recording, 0, data[:cut // 2]))
    ok(anna.client.post(f"{MEETINGS}/{meeting}/end"))
    # Its last pieces still come; a new one does not begin.
    ok(part(ben, meeting, recording, cut // 2, data[cut // 2:cut]))
    assert record(ben, meeting)[1].status_code == 404
    time.sleep(1)
    assert not [row for row in show(anna, chat)["messages"] if row["file"]], "it runs as long as pieces come"

    # The browser is gone: nothing comes any more, and after a minute what is there is filed.
    past = time.time() - 120
    os.utime(held(recording) / recording, (past, past))
    row = filed(anna, chat)[-1]
    assert row["sender"] == ben.id
    seconds, _ = probe(anna.client.get(f"{CHATS}/{chat}/messages/{row['id']}/file").content, tmp_path)
    assert 1 < seconds < 2.6, "two thirds of three seconds"
    assert gone(recording)
    assert part(ben, meeting, recording, cut, data[cut:]).status_code == 404


def test_nothing_is_filed_before_lumen_has_opened(livekit, people, monkeypatch, tmp_path, rust_server):
    marker = tmp_path / "server-updates" / "maintenance"
    marker.parent.mkdir()
    monkeypatch.setenv("LUMEN_UPDATER_SOCKET", str(marker.with_name("control.sock")))
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    recording, started = record(ben, meeting)
    ok(started)
    ok(part(ben, meeting, recording, 0, film(WEBM)))
    # An update: its page cannot hand in any more, and the new version starts while the marker still lies.
    marker.write_text("")
    past = time.time() - 120
    os.utime(held(recording) / recording, (past, past))
    rust_server.rust_restart()
    time.sleep(3)
    assert held(recording).exists() and not [row for row in show(anna, chat)["messages"] if row["file"]]
    marker.unlink()
    assert filed(anna, chat)[-1]["sender"] == ben.id


def test_two_who_record_the_same_name_and_what_ffmpeg_cannot_read(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    unreadable = b"not a film at all" * 400
    for who in (anna, anna):
        recording, started = record(who, meeting)
        ok(started)
        ok(part(who, meeting, recording, 0, unreadable))
        ok(finish(who, meeting, recording))
        assert gone(recording)
    names = [row["file"]["name"] for row in filed(ben, chat, 2)]
    assert names[0] == "Aufnahme Gartenhaus.webm" and names[1].endswith(" Aufnahme Gartenhaus.webm") and names[0] != names[1]
    message = f"{CHATS}/{chat}/messages/{filed(ben, chat, 2)[0]['id']}/file"
    assert ben.client.get(message).content == unreadable, "better as it came than not at all"

    # One that never got a piece, or only the head a browser hands in before any picture, leaves nothing behind.
    for head in (b"", bytes(1221)):
        recording, started = record(anna, meeting)
        ok(started)
        if head:
            ok(part(anna, meeting, recording, 0, head))
        ok(finish(anna, meeting, recording))
        assert gone(recording) and len(filed(ben, chat, 2)) == 2
        assert ok(finish(anna, meeting, recording))["state"] == "none", "too short to keep"


def test_the_door_and_the_lists_say_that_somebody_records(livekit, people):
    """Before a microphone opens: who waits, member or guest of either kind, is told."""
    anna, ben, _ = people
    chat = group(anna, ben)
    visitor = invite(anna, chat)
    meeting = ok(start(anna, chat))["id"]
    key = meetings(anna)[meeting]["key"]

    def seen():
        return (meetings(anna)[meeting]["recording"], ok(invited(key))["recording"],
                ok(look(visitor["key"]))["recording"])

    def changes():
        with connection() as db:
            return db.execute("SELECT count(*) AS n FROM events WHERE kind='chat.changed' AND (data_owner).user_id=%s",
                              (anna.id,)).fetchone()["n"]

    assert seen() == (False, False, False)
    before = changes()
    recording, started = record(ben, meeting)
    ok(started)
    assert seen() == (True, True, True)
    # An open list hears of it: of the beginning and of the end.
    assert changes() == before + 1
    ok(part(ben, meeting, recording, 0, film(WEBM)))
    # The page is told when its recording lies in the chat, not before.
    assert ok(finish(ben, meeting, recording))["state"] == "saving"
    assert seen() == (False, False, False)
    assert changes() >= before + 2
    filed(anna, chat)
    assert gone(recording)
    assert ok(finish(ben, meeting, recording))["state"] == "chat"
    assert ok(finish(ben, meeting, str(uuid.uuid4())))["state"] == "none"


@pytest.mark.parametrize("readable", [True, False], ids=["rewritten", "as it came"])
def test_what_cannot_be_filed_now_is_kept_and_filed_later(livekit, people, monkeypatch, readable):
    data = film(WEBM) if readable else b"not a film at all" * 400
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    recording, started = record(anna, meeting)
    ok(started)
    ok(part(anna, meeting, recording, 0, data))
    # Her Drive is full when it ends.
    monkeypatch.setenv("LUMEN_USER_QUOTA_BYTES", "10")
    ok(finish(anna, meeting, recording))
    meta = held(recording) / "meta.json"
    for _ in range(100):
        if meta.stat().st_mtime > time.time() + 60:
            break
        time.sleep(0.1)
    assert meta.stat().st_mtime > time.time() + 60, "set aside until later"
    assert ok(finish(anna, meeting, recording))["state"] == "waits", "safe here, and said so"
    assert not [row for row in show(ben, chat)["messages"] if row["file"]]
    # She is told once that it waits, why, and what she can do; nobody else is.
    [said] = waits(anna, recording)
    assert said["title"] == "Aufnahme wartet: Dein Drive ist voll" and said["kind"] == "problem" and not said["resolved"]
    assert "Aufnahme Gartenhaus.webm" in said["body"] and "Papierkorb" in said["body"]
    assert not waits(ben, recording)
    # Marked done and closed while the Drive is still full, it stays as she left it.
    def mark(item, **state):
        return ok(anna.client.post(f"/api/notifications/{item['id']}", json=dict(revision=item["state_revision"], **state)))
    [item] = [one for one in ok(anna.client.get("/api/notifications/feed"))["items"] if one["title"] == said["title"]]
    item = mark(mark(item, resolved=True), archived=True)
    [said] = waits(anna, recording)
    assert said["resolved"] and said["archived"]
    # The next try fails the same way and says nothing again.
    os.utime(meta, (time.time() - 1, time.time() - 1))
    for _ in range(100):
        if meta.stat().st_mtime > time.time() + 60:
            break
        time.sleep(0.1)
    assert meta.stat().st_mtime > time.time() + 60 and waits(anna, recording) == [said]
    mark(mark(item, archived=False), resolved=False)

    # Room again, and its time has come: nothing was lost.
    monkeypatch.delenv("LUMEN_USER_QUOTA_BYTES")
    ok(anna.client.get("/api/files"))
    os.utime(meta, (time.time() - 1, time.time() - 1))
    assert filed(ben, chat)[-1]["file"]["name"] == "Aufnahme Gartenhaus.webm"
    assert gone(recording)
    # What no longer waits is settled.
    assert [row["resolved"] for row in waits(anna, recording)] == [True]


def test_a_guest_of_the_chat_gets_it_like_any_file_of_the_chat(livekit, people):
    """A guest of the meeting alone sees no chat and so nothing of this; a guest of the chat reads its file messages."""
    anna, ben, _ = people
    chat = group(anna, ben)
    visitor = invite(anna, chat)
    meeting = ok(start(anna, chat))["id"]
    recording, started = record(anna, meeting)
    ok(started)
    ok(part(anna, meeting, recording, 0, film(WEBM)))
    ok(finish(anna, meeting, recording))
    got = fetch(visitor["key"], filed(ben, chat)[-1]["id"])
    assert got.status_code == 200 and got.headers["content-disposition"].startswith("attachment;"), got.text


def test_who_may_not_record(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    recording, started = record(anna, meeting)
    ok(started)
    # Somebody outside the chat, a guest without an account and another member: no way to begin, add or end it.
    from test_chat_meetings import guest
    assert record(cleo, meeting)[1].status_code == 404
    assert guest().post(url(meeting, uuid.uuid4()), json=dict(name="x.webm", kind=WEBM)).status_code in (401, 403)
    assert guest().put(url(meeting, recording), params=dict(offset=0), content=b"x").status_code in (401, 403)
    for response in (part(ben, meeting, recording, 0, b"x"), finish(ben, meeting, recording),
                     record(ben, meeting, recording=recording)[1]):
        assert response.status_code == 404, response.text
    for wrong in (dict(name="..", kind=WEBM), dict(name="x.webm", kind="text/html")):
        assert anna.client.post(url(meeting, uuid.uuid4()), json=wrong).status_code in (400, 422)
    # Said again (after a broken connection) it is the same one, and the room hears it again.
    before = len(livekit.calls)
    ok(record(anna, meeting, recording=recording)[1])
    assert len(livekit.calls) == before + 1
    ok(finish(anna, meeting, recording))

    # Who is not in the room does not record, and nor does anybody while the room cannot be told.
    for status, answer in ((404, 409), (500, 502)):
        livekit.status = status
        other, refused = record(ben, meeting)
        assert refused.status_code == answer, refused.text
        assert not held(other).exists()
