"""Meetings of Lumen Chat & Meet (`rust/src/chat_meetings.rs`, `rust/src/livekit.rs`, migration 293).

LiveKit is stood in for by a small server that records the room calls; its tokens and reports are checked and made
here with the standard library, in LiveKit's format.
"""
import base64
import hashlib
import hmac
import json
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from database import connection
from gateway_app import app
from test_chat import CHATS, changed, cursor, group, ok, person

MEETINGS = "/api/meetings"
KEY, SECRET = "lumen-test", "a-test-secret-of-more-than-thirty-two-characters"
PUBLIC = "wss://meet.test.invalid"


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def claims(token):
    """The claims of a token of this key pair; a wrong signature fails."""
    head, body, tag = token.split(".")
    assert json.loads(unb64(head)) == dict(alg="HS256", typ="JWT")
    assert hmac.compare_digest(unb64(tag), hmac.digest(SECRET.encode(), f"{head}.{body}".encode(), "sha256"))
    value = json.loads(unb64(body))
    assert value["iss"] == KEY and value["nbf"] <= time.time() + 5 and value["exp"] - value["nbf"] == 600
    return value


@pytest.fixture
def livekit(monkeypatch):
    live = SimpleNamespace(calls=[], status=200)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            grant = claims(self.headers["authorization"].removeprefix("Bearer "))["video"]
            method = self.path.removeprefix("/twirp/livekit.RoomService/")
            live.calls.append((method, body, grant))
            self.send_response(live.status)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name, value in (("URL", PUBLIC), ("API", f"http://127.0.0.1:{server.server_port}"), ("KEY", KEY), ("SECRET", SECRET)):
        monkeypatch.setenv(f"LUMEN_LIVEKIT_{name}", value)
    try:
        yield live
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def meetings(who):
    return {row["id"]: row for row in ok(who.client.get(MEETINGS))["meetings"]}


def start(who, chat, **body):
    return who.client.post(f"{CHATS}/{chat}/meetings", json=body)


def act(who, meeting, what, **body):
    return who.client.post(f"{MEETINGS}/{meeting}/{what}", **(dict(json=body) if body else {}))


def guest():
    """No account, no cookie, and a page of whatever public name."""
    return TestClient(app, headers={"Origin": "https://guests.test.invalid"})


def invited(key):
    return guest().post(f"{MEETINGS}/guest", json=dict(key=key))


def enter(key, name="Dora Beispiel"):
    return guest().post(f"{MEETINGS}/guest/join", json=dict(key=key, name=name))


def report(meeting, event="room_finished", secret=SECRET, body=None):
    body = body or json.dumps(dict(event=event, room=dict(name="lumen-" + uuid.UUID(meeting).hex))).encode()
    signed = b64(b'{"alg":"HS256","typ":"JWT"}') + "." + b64(json.dumps(dict(
        iss=KEY, exp=int(time.time()) + 60, sha256=base64.b64encode(hashlib.sha256(body).digest()).decode())).encode())
    token = signed + "." + b64(hmac.digest(secret.encode(), signed.encode(), "sha256"))
    return TestClient(app).post(f"{MEETINGS}/webhook", content=body,
                                headers={"Authorization": token, "Content-Type": "application/webhook+json"})


def notices(who, meeting):
    with connection() as db:
        return db.execute("SELECT title,body,read,resolved FROM notifications WHERE user_id=%s AND source_key=%s",
                          (who.id, f"meeting:{meeting}")).fetchall()


def ended(meeting):
    with connection() as db:
        return db.execute("SELECT ended IS NOT NULL AS done FROM chat_meetings WHERE id=%s", (meeting,)).fetchone()["done"]


def test_without_livekit_there_are_no_meetings(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    assert ok(anna.client.get(MEETINGS)) == dict(on=False, meetings=[])
    for response in (start(anna, chat), invited("x.y"), enter("x.y"), report(str(uuid.uuid4()))):
        assert response.status_code == 404 and "nicht eingerichtet" in response.json()["detail"], response.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM chat_meetings WHERE chat_id=%s", (chat,)).fetchone()["n"] == 0


def test_a_member_starts_the_others_are_told_and_join(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    before = cursor(ben)
    meeting = ok(start(anna, chat))["id"]
    # One at a time: whoever starts again, also somebody else, gets the running one.
    assert ok(start(anna, chat))["id"] == meeting and ok(start(ben, chat))["id"] == meeting
    assert changed(ben, before) == [chat]
    assert [(n["title"], n["body"], n["read"]) for n in notices(ben, meeting)] == [("Besprechung in „Gartenhaus“ gestartet", "Von Anna", False)]
    assert notices(anna, meeting) == []

    listed = ok(ben.client.get(MEETINGS))
    assert listed["on"] is True
    row = {row["id"]: row for row in listed["meetings"]}[meeting]
    assert (row["chat"], row["by"], row["host"], row["starts"], row["title"]) == (chat, anna.id, False, None, "")
    assert meetings(anna)[meeting]["host"] is True and meetings(anna)[meeting]["key"] == row["key"]

    entry = ok(act(ben, meeting, "join"))
    assert (entry["url"], entry["identity"], entry["host"]) == (PUBLIC, ben.id, False)
    token = claims(entry["token"])
    assert (token["sub"], token["name"]) == (ben.id, "Ben")
    assert token["video"] == dict(room="lumen-" + uuid.UUID(meeting).hex, roomJoin=True, canPublish=True, canSubscribe=True, canPublishData=True)
    assert all(n["read"] and n["resolved"] for n in notices(ben, meeting)), "joining settles the Mitteilung"

    # Somebody outside the chat: not listed, no way in, nothing to start, and nothing of it in the database for them.
    assert meetings(cleo) == {}
    for response in (act(cleo, meeting, "join"), act(cleo, meeting, "end"), start(cleo, chat)):
        assert response.status_code == 404, response.text
    with connection(cleo.id) as db:
        assert db.execute("SELECT count(*) AS n FROM chat_meetings WHERE id=%s", (meeting,)).fetchone()["n"] == 0
    # Only the link number changes by a member's own rights; ending is the server's step.
    with connection(anna.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("UPDATE chat_meetings SET ended=now() WHERE id=%s", (meeting,))
    assert livekit.calls == []


def test_who_invited_or_manages_the_group_hosts(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = ok(start(ben, chat))["id"]
    # Cleo neither invited nor manages.
    for response in (act(cleo, meeting, "end"), act(cleo, meeting, "link"), act(cleo, meeting, "remove", identity=ben.id),
                     act(cleo, meeting, "mute", identity=ben.id, track="TR_1")):
        assert response.status_code == 403, response.text
    assert livekit.calls == [] and not ended(meeting)
    assert [meetings(who)[meeting]["host"] for who in (anna, ben, cleo)] == [True, True, False]

    ok(act(anna, meeting, "mute", identity=cleo.id, track="TR_1"))
    ok(act(ben, meeting, "remove", identity=cleo.id))
    room = "lumen-" + uuid.UUID(meeting).hex
    assert [(method, body) for method, body, _ in livekit.calls] == [
        ("MutePublishedTrack", dict(identity=cleo.id, track_sid="TR_1", muted=True, room=room)),
        ("RemoveParticipant", dict(identity=cleo.id, room=room))]
    assert all(grant == dict(room=room, roomAdmin=True, roomCreate=True) for *_, grant in livekit.calls)
    livekit.status = 404
    gone = act(anna, meeting, "remove", identity="guest:nobody")
    assert (gone.status_code, gone.json()["detail"]) == (404, "Diese Person ist nicht in der Besprechung.")
    livekit.status = 500
    assert act(anna, meeting, "remove", identity=cleo.id).status_code == 502
    # It has ended even where LiveKit fails; the answer says that the room may still be open.
    assert ok(act(anna, meeting, "end")) == dict(id=meeting, closed=False)
    assert ended(meeting)

    # In a chat of two nobody manages: the one who opened the chat has no say over the other's meeting.
    pair = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    livekit.status = 200
    theirs = ok(start(ben, pair))["id"]
    assert notices(anna, theirs)[0]["title"] == "Ben hat eine Besprechung gestartet"
    assert meetings(anna)[theirs]["host"] is False
    assert act(anna, theirs, "end").status_code == 403
    assert ok(act(ben, theirs, "end")) == dict(id=theirs, closed=True)


def test_a_guest_link_opens_this_meeting_and_nothing_else(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat, title="  Planung\nSamstag "))["id"]
    key = meetings(ben)[meeting]["key"]
    # All a guest learns before joining.
    assert ok(invited(key)) == dict(title="Planung Samstag", by="Anna", starts=None)
    entry = ok(enter(key, "  Dora \n Beispiel "))
    token = claims(entry["token"])
    assert entry["url"] == PUBLIC and entry["identity"] == token["sub"] and token["sub"].startswith("guest:")
    assert token["name"] == "Dora Beispiel" and token["video"]["room"] == "lumen-" + uuid.UUID(meeting).hex
    assert set(token["video"]) == {"room", "roomJoin", "canPublish", "canSubscribe", "canPublishData"}
    assert ok(enter(key))["identity"] != entry["identity"]
    assert enter(key, " \n ").status_code == 422 and enter(key, "x" * 61).status_code == 422
    # A guest has no session: nothing else of Lumen answers them.
    stranger = guest()
    stranger.post(f"{MEETINGS}/guest/join", json=dict(key=key, name="Dora"))
    for path in (MEETINGS, CHATS, f"{CHATS}/{chat}", "/api/me"):
        assert stranger.get(path).status_code == 401, path
    assert stranger.post(f"{MEETINGS}/{meeting}/join").status_code in (401, 403)

    other = ok(start(ben, group(ben, anna, name="Zweite")))["id"]
    moved = uuid.UUID(other).hex + "." + key.split(".")[1]
    for wrong in (moved, key[:-2], "nonsense", ""):
        assert invited(wrong).status_code == 404 and enter(wrong).status_code == 404, wrong

    # Renewing: the earlier link opens nothing, the new one does; members see the new one.
    before = cursor(ben)
    new = ok(act(anna, meeting, "link"))["key"]
    assert new != key and meetings(ben)[meeting]["key"] == new and changed(ben, before) == [chat]
    assert invited(key).status_code == 404 and enter(key).status_code == 404
    assert ok(invited(new))["by"] == "Anna"

    ok(act(anna, meeting, "end"))
    assert meeting not in meetings(anna)
    assert invited(new).json() == dict(detail="Dieser Link gilt nicht mehr.") and enter(new).status_code == 404
    assert act(ben, meeting, "join").status_code == 404
    assert ("DeleteRoom", dict(room="lumen-" + uuid.UUID(meeting).hex)) in [(m, b) for m, b, _ in livekit.calls]
    assert all(n["read"] and n["resolved"] for n in notices(ben, meeting))


def test_set_for_a_time_and_what_an_empty_room_ends(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
    for bad, status in ((dict(starts="2020-01-01T10:00:00Z"), 400), (dict(starts="morgen"), 422),
                        (dict(title="x" * 121), 422), (dict(ends="2030-01-01T10:00:00Z"), 422)):
        assert start(anna, chat, **bad).status_code == status, bad
    planned = ok(start(anna, chat, title="Gartenfest planen", starts=soon.isoformat()))["id"]
    assert notices(ben, planned)[0]["title"] == "Besprechung in „Gartenhaus“ angesetzt"
    row = meetings(ben)[planned]
    assert datetime.fromisoformat(row["starts"]) == soon and row["title"] == "Gartenfest planen"
    assert datetime.fromisoformat(ok(invited(row["key"]))["starts"]) == soon
    # A set one does not stand in the way of starting now, and starting now is not the set one.
    now = ok(start(ben, chat))["id"]
    assert now != planned and set(meetings(anna)) >= {now, planned}

    # Only LiveKit's own report counts.
    assert report(now, secret="another-secret-of-more-than-thirty-two-chars").status_code == 401
    assert TestClient(app).post(f"{MEETINGS}/webhook", content=b"{}").status_code == 401
    ok(report(now, event="participant_left"))
    assert not ended(now)
    # An empty room ends what began at once, not what was set for a time (someone looked in and left again).
    ok(report(planned))
    assert not ended(planned) and planned in meetings(anna)
    before = cursor(ben)
    ok(report(now))
    assert ended(now) and now not in meetings(anna) and changed(ben, before) == [chat]
    assert all(n["read"] and n["resolved"] for n in notices(anna, now))
    ok(report(now))
    # Also not once its time has come: whoever hosts ends it.
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=now()-interval '1 hour' WHERE id=%s", (planned,))
    ok(report(planned))
    assert not ended(planned) and planned in meetings(ben)
    ok(act(anna, planned, "end"))
    assert ended(planned)

    # One that nobody ever ended falls away after a day, its link with it.
    old = ok(start(anna, chat))["id"]
    key = meetings(anna)[old]["key"]
    with connection() as db:
        db.execute("UPDATE chat_meetings SET created=now()-interval '25 hours' WHERE id=%s", (old,))
    assert old not in meetings(anna) and invited(key).status_code == 404 and act(ben, old, "join").status_code == 404
    assert ok(start(anna, chat))["id"] != old


def test_muted_chats_are_not_told_and_a_removed_member_leaves_the_room(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    meeting = ok(start(anna, chat))["id"]
    assert notices(cleo, meeting) == [] and notices(ben, meeting)
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert [(method, body["identity"]) for method, body, _ in livekit.calls] == [("RemoveParticipant", ben.id)]
    assert meetings(ben) == {} and act(ben, meeting, "join").status_code == 404
    # Leaving does the same; that they were not in the room is no error.
    livekit.status = 404
    ok(cleo.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    assert livekit.calls[-1][1]["identity"] == cleo.id and act(cleo, meeting, "join").status_code == 404


def test_the_page_brings_livekit_only_with_a_meeting_and_has_english_texts():
    root = Path(__file__).resolve().parents[1]
    english = json.loads((root / "web/src/en.json").read_text())
    sources = {path.name: path.read_text() for path in (root / "web/src").glob("*.ts*")}
    page = "".join(sources[name] for name in ("chat-meetings.tsx", "meeting.tsx", "meeting-guest.tsx"))
    used = {m[1] for m in re.finditer(r'(?:\btr|\bsay)\(\s*"((?:[^"\\]|\\.)*)"', page)}
    assert used and not sorted(used - set(english))
    details = set(re.findall(r'ApiError\(\s*StatusCode::\w+,\s*"([^"]+)"', (root / "rust/src/chat_meetings.rs").read_text()))
    assert details and not sorted(details - set(english))
    # Only the meeting itself knows LiveKit's library, and nobody loads it before a meeting is opened.
    assert [name for name, text in sources.items() if 'from "livekit-client"' in text] == ["meeting.tsx"]
    assert not [name for name, text in sources.items() if re.search(r'^import [^\n]*"\./meeting"', text, re.M)]
