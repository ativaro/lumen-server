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
from native_worker import running_task
from gateway_app import app
import tool_dispatch
from test_chat import CHATS, changed, cursor, group, ok, person
from test_held_changes import decide, steps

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
            if method == "SendData":
                time.sleep(getattr(live, "slow", 0))
            if method == getattr(live, "hang_once", None):
                live.hang_once = None
                time.sleep(2.5)
            reply = json.dumps(getattr(live, "answers", {}).get(method, {})).encode()
            self.send_response(live.status)
            self.send_header("content-length", str(len(reply)))
            self.end_headers()
            try:
                self.wfile.write(reply)
            except BrokenPipeError:
                pass  # A timed-out roster request.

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
    check = anna.client.post(f"{MEETINGS}/check")
    for response in (start(anna, chat), invited("x.y"), enter("x.y"), report(str(uuid.uuid4())), check):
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
    assert notices(anna, theirs)[0]["title"] == "Ben ruft an"
    assert meetings(anna)[theirs]["host"] is False
    assert act(anna, theirs, "end").status_code == 403
    assert ok(act(ben, theirs, "end")) == dict(id=theirs, closed=True)


def test_a_meeting_set_again_after_a_lost_answer_is_the_same_one(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    soon = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    body = dict(title="Gartenfest", starts=soon, key=str(uuid.uuid4()))
    answer = ok(start(anna, chat, **body))
    first = answer["id"]
    assert answer == ok(start(anna, chat, **body)) == {"id": first}
    assert list(meetings(ben)) == [first] and len(notices(ben, first)) == 1
    # Another one meant, and somebody else's with the same key, are their own.
    assert ok(start(anna, chat, **body | dict(key=str(uuid.uuid4()))))["id"] != first
    assert ok(start(ben, chat, **body))["id"] != first
    assert len(meetings(ben)) == 3


def test_a_guest_link_opens_this_meeting_and_nothing_else(isolated_database, livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat, title="  Planung\nSamstag "))["id"]
    from test_server_address_links import MAIN, addresses
    addresses()
    link = meetings(ben)[meeting]
    assert link["main_address"] == MAIN
    key = link["key"]
    # All a guest learns before joining.
    assert ok(invited(key)) == dict(title="Planung Samstag", by="Anna", starts=None, script=False, recording=False)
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
    renewed = ok(act(anna, meeting, "link"))
    assert renewed["main_address"] == MAIN
    new = renewed["key"]
    assert new != key and meetings(ben)[meeting]["key"] == new and changed(ben, before) == [chat]
    assert invited(key).status_code == 404 and enter(key).status_code == 404
    assert ok(invited(new))["by"] == "Anna"

    ok(act(anna, meeting, "end"))
    assert meeting not in meetings(anna)
    assert invited(new).json() == dict(detail="Dieser Link gilt nicht mehr.") and enter(new).status_code == 404
    assert act(ben, meeting, "join").status_code == 404
    assert ("DeleteRoom", dict(room="lumen-" + uuid.UUID(meeting).hex)) in [(m, b) for m, b, _ in livekit.calls]
    # Ben never answered: his stays, as a missed call.
    assert [(n["read"], n["resolved"]) for n in notices(ben, meeting)] == [(False, False)]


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
    assert [(n["title"], n["resolved"]) for n in notices(anna, now)] == [("Besprechung in „Gartenhaus“ verpasst", False)]
    ok(report(now))
    # Also not once its time has come: whoever hosts ends it.
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=now()-interval '1 hour' WHERE id=%s", (planned,))
    before = cursor(ben)
    ok(report(planned))
    # It stays, but the chat's open pages read again: with the room empty it may no longer be the one that is on.
    assert not ended(planned) and planned in meetings(ben) and changed(ben, before) == [chat]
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
    page = "".join(sources[name] for name in ("chat-meetings.tsx", "meeting.tsx", "meeting-guest.tsx", "meeting-devices.tsx", "meeting-record.ts"))
    used = {m[1] for m in re.finditer(r'(?:\btr|\bsay)\(\s*"((?:[^"\\]|\\.)*)"', page)}
    assert used and not sorted(used - set(english))
    details = set(re.findall(r'ApiError\(\s*StatusCode::\w+,\s*"([^"]+)"', (root / "rust/src/chat_meetings.rs").read_text()))
    assert details and not sorted(details - set(english))
    # Only the meeting itself (including devices and recording) knows LiveKit's library, and nobody loads it before a meeting is opened.
    assert sorted(name for name, text in sources.items() if 'from "livekit-client"' in text) == ["meeting-devices.tsx", "meeting-record.ts", "meeting.tsx"]
    assert [name for name, text in sources.items() if '"./meeting-devices"' in text] == ["meeting.tsx"]
    assert [name for name, text in sources.items() if '"./meeting-record"' in text] == ["meeting.tsx"]
    assert not [name for name, text in sources.items() if re.search(r'^import [^\n]*"\./meeting"', text, re.M)]


def delivery(who, quiet=(0, 0), **modes):
    """Her notification delivery: by default no quiet time, so a test does not depend on the hour it runs at."""
    value = ok(who.client.get("/api/notifications/delivery"))
    value.update(quiet_from=quiet[0], quiet_until=quiet[1], modes=modes)
    ok(who.client.put("/api/notifications/delivery", json=value))


def ringing(who, meeting):
    return meetings(who)[meeting]["ring"]


def mitteilung(who, meeting):
    with connection() as db:
        return db.execute("SELECT origin,push_mode,read,resolved FROM notifications WHERE user_id=%s AND source_key=%s",
                          (who.id, f"meeting:{meeting}")).fetchone()


def pair(one, other):
    """The chat of the two."""
    return ok(one.client.post(CHATS, json=dict(person=other.id)))["id"]


@pytest.mark.parametrize("direct", [False, True])
def test_a_meeting_that_begins_at_once_rings_until_she_answers(livekit, direct, people):
    anna, ben, cleo = people
    for who in (ben, cleo):
        delivery(who)
    chat = pair(anna, ben) if direct else group(anna, ben, cleo)
    after = cursor(ben)
    before = int(time.time())
    meeting = ok(start(anna, chat))["id"]
    ring = ringing(ben, meeting)
    assert ring["from"] == "Anna" and 40 <= ring["seconds"] <= 45
    if direct:
        assert set(ring) == {"from", "quiet", "seconds"} and ring["quiet"] is False
    else:
        assert ring["group"] == "Gartenhaus"
        assert notices(ben, meeting)[0]["title"] == "Besprechung in „Gartenhaus“ gestartet"
    # „Annehmen“ opens the chat on its way into the room: reading it leaves the call ringing, which it looks for.
    ok(ben.client.post(f"{CHATS}/{chat}/read", json=dict(seq=10**12)))
    assert ringing(ben, meeting)
    assert ringing(anna, meeting) is None, "nobody rings themselves"
    notice = mitteilung(ben, meeting)

    def read():
        return next(row["origin"] for row in ok(ben.client.get("/api/notifications"))["items"]
                    if row["origin"].get("meeting") == meeting)

    # What a device reads also says how long it still rings, by the Server's clock; the end itself stays.
    assert read()["ring"] == notice["origin"]["ring"] and 40 <= read()["ring_left"] <= 45
    assert "ring_left" not in notice["origin"], "counted at each reading, never stored"
    end = datetime.fromisoformat(notice["origin"].pop("ring").replace("Z", "+00:00")).timestamp()
    assert before + 45 <= end <= time.time() + 46
    assert notice["origin"] == dict(kind="chat", id=chat, meeting=meeting)
    assert notice["push_mode"] == "immediate", "a call goes to the phone at once"

    # "Später": her ringing ends and her pages hear it; the Mitteilung stays open and others still ring.
    other, second = chat, meeting
    if direct:
        other = pair(anna, cleo)
        second = ok(start(anna, other))["id"]
    after = cursor(ben)
    ok(act(ben, meeting, "later"))
    assert ringing(ben, meeting) is None and ringing(cleo, second)
    assert (mitteilung(ben, meeting)["read"], mitteilung(ben, meeting)["resolved"]) == (True, False)
    assert chat in changed(ben, after)
    ok(act(ben, meeting, "later"))
    ok(act(ben, meeting, "join"))
    assert mitteilung(ben, meeting)["resolved"], "joining settles what Später left open"

    # Joining answers too.
    after = cursor(cleo)
    ok(act(cleo, second, "join"))
    assert ringing(cleo, second) is None and other in changed(cleo, after)


def test_a_call_nobody_took_stays_as_a_missed_one(livekit, people):
    anna, ben, cleo = people
    for who in (ben, cleo):
        delivery(who)
    chat = group(anna, ben, cleo)
    meeting = ok(start(anna, chat))["id"]
    ok(act(ben, meeting, "later"))
    ok(act(anna, meeting, "end"))
    # "Später" was an answer: settled as before. Cleo gave none: hers stays unread.
    assert (mitteilung(ben, meeting)["read"], mitteilung(ben, meeting)["resolved"]) == (True, True)
    row = next(row for row in ok(cleo.client.get("/api/notifications"))["items"] if row["origin"].get("meeting") == meeting)
    assert (row["title"], row["read"], row["resolved"]) == ("Besprechung in „Gartenhaus“ verpasst", False, False)
    assert row["origin"]["ring_left"] == 0
    assert datetime.fromisoformat(row["origin"]["ring"].replace("Z", "+00:00")) <= datetime.now(timezone.utc)


def test_the_phone_names_the_caller_before_and_after_a_missed_call(livekit, people):
    anna, ben, _ = people
    delivery(ben)
    meeting = ok(start(anna, pair(anna, ben)))["id"]

    def title():
        headers = {"User-Agent": "Lumen CFNetwork", "Accept-Language": "en"}
        return next(row["title"] for row in ok(ben.client.get("/api/notifications", headers=headers))["items"]
                    if row["origin"].get("meeting") == meeting)

    assert title() == "Anna is calling"
    ok(act(anna, meeting, "end"))
    assert title() == "Missed call from Anna"
    assert [n["title"] for n in notices(ben, meeting)] == ["Verpasster Anruf von Anna"]
    row = next(row for row in ok(ben.client.get("/api/notifications"))["items"] if row["origin"].get("meeting") == meeting)
    assert row["origin"]["ring_left"] == 0
    assert datetime.fromisoformat(row["origin"]["ring"].replace("Z", "+00:00")) <= datetime.now(timezone.utc)


@pytest.mark.parametrize("direct", [False, True])
def test_what_does_not_ring(livekit, direct, people):
    anna, ben, cleo = people
    from test_chat import mute
    delivery(ben)
    chat = pair(anna, ben) if direct else group(anna, ben, cleo)
    muted = ben if direct else cleo
    ok(mute(muted, chat))
    meeting = ok(start(anna, chat))["id"]
    assert ringing(muted, meeting) is None and mitteilung(muted, meeting) is None
    if not direct:
        assert ringing(ben, meeting)
    ok(act(anna, meeting, "end"))
    ok(mute(muted, chat, False))

    # Older than the ringing time.
    meeting = ok(start(anna, chat))["id"]
    assert ringing(ben, meeting)
    with connection() as db:
        db.execute("UPDATE notifications SET origin=jsonb_set(origin,'{ring}',to_jsonb(now()-interval '1 second')) "
                   "WHERE source_key=%s", (f"meeting:{meeting}",))
    assert ringing(ben, meeting) is None
    assert next(row["origin"]["ring_left"] for row in ok(ben.client.get("/api/notifications"))["items"]
                if row["origin"].get("meeting") == meeting) == 0
    ok(act(anna, meeting, "end"))

    # Read in the notification centre or over a desktop's bridge counts as answered; her own choice of delivery
    # keeps the phone quiet but not the page.
    delivery(ben, message="inbox")
    meeting = ok(start(anna, chat))["id"]
    assert ringing(ben, meeting) and mitteilung(ben, meeting)["push_mode"] == "inbox"
    row = next(row for row in ok(ben.client.get("/api/notifications"))["items"] if row["origin"].get("meeting") == meeting)
    ok(ben.client.post(f"/api/notifications/{row['id']}", json=dict(revision=row["state_revision"], read=True)))
    assert ringing(ben, meeting) is None
    ok(act(anna, meeting, "end"))

    # Her quiet time: nothing rings her (no end of a ringing is written, which phone, desktop and browser ring from).
    # Her open page shows the call without a sound, as long as it would have rung.
    hour = datetime.now(timezone.utc).hour
    delivery(ben, quiet=(hour, (hour + 2) % 24))
    meeting = ok(start(anna, chat))["id"]
    ring = ringing(ben, meeting)
    if direct:
        assert ring["quiet"] is True and 40 <= ring["seconds"] <= 45
    else:
        assert ring is None
    assert "ring" not in mitteilung(ben, meeting)["origin"]
    with connection() as db:
        db.execute("UPDATE chat_meetings SET created=now()-interval '1 minute' WHERE id=%s", (meeting,))
    assert ringing(ben, meeting) is None
    ok(act(anna, meeting, "end"))

    # A set meeting is an invitation, not a call.
    delivery(ben)
    later = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    planned = ok(start(anna, chat, starts=later))["id"]
    assert ringing(ben, planned) is None and "ring" not in mitteilung(ben, planned)["origin"]

    if direct:
        # "Später" only for a member.
        assert act(cleo, ok(start(anna, chat))["id"], "later").status_code == 404


def calling(who, meeting):
    return meetings(who)[meeting]["call"]


def note(chat):
    """Whom the note of the chat's last ended meeting says it was about."""
    with connection() as db:
        return db.execute("SELECT about::text AS about FROM chat_messages WHERE chat_id=%s AND note='meeting' "
                          "ORDER BY seq DESC LIMIT 1", (chat,)).fetchone()["about"]


def test_who_calls_reads_whether_it_rings_and_what_the_other_said(livekit, people):
    anna, ben, cleo = people
    delivery(ben)
    chat = pair(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    call = calling(anna, meeting)
    assert set(call) == {"name", "seconds", "answered"} and (call["name"], call["answered"]) == ("Ben", None)
    assert 40 <= call["seconds"] <= 45
    assert calling(ben, meeting) is None, "only for who called"
    # Stopping the ringing alone (the way into the room, "Später", the iPhone's two buttons) declines nothing.
    ok(act(ben, meeting, "later"))
    assert calling(anna, meeting)["answered"] is None
    before = cursor(anna)
    ok(act(ben, meeting, "later", declined=True))
    assert calling(anna, meeting)["answered"] is False and chat in changed(anna, before)
    assert ringing(ben, meeting) is None
    # She takes it after all; a late "no" of another page takes that not back.
    before = cursor(anna)
    ok(act(ben, meeting, "join"))
    assert calling(anna, meeting)["answered"] is True and chat in changed(anna, before)
    ok(act(ben, meeting, "later", declined=True))
    assert calling(anna, meeting)["answered"] is True
    ok(act(anna, meeting, "end"))

    # Her quiet time is hers: who calls reads the same as ever, and then that nobody took it.
    hour = datetime.now(timezone.utc).hour
    delivery(ben, quiet=(hour, (hour + 2) % 24))
    meeting = ok(start(anna, chat))["id"]
    assert ringing(ben, meeting)["quiet"] and 40 <= calling(anna, meeting)["seconds"] <= 45
    with connection() as db:
        db.execute("UPDATE chat_meetings SET created=now()-interval '1 minute' WHERE id=%s", (meeting,))
    assert calling(anna, meeting)["seconds"] <= 0

    # A group has no caller status, and a "no" says nothing there.
    room = group(anna, ben, cleo)
    meeting = ok(start(anna, room))["id"]
    ok(act(ben, meeting, "later", declined=True))
    assert calling(anna, meeting) is None
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM meeting_answers WHERE meeting_id=%s", (meeting,)).fetchone()["n"] == 0


def test_a_call_that_was_not_taken_stands_in_the_chat(livekit, people):
    anna, ben, cleo = people
    delivery(ben)
    chat = pair(anna, ben)
    # Hung up before anybody answered, and declined: the note is about who did not take it.
    for answer in ((), (("later", dict(declined=True)),)):
        meeting = ok(start(anna, chat))["id"]
        for what, body in answer:
            ok(act(ben, meeting, what, **body))
        ok(act(anna, meeting, "end"))
        assert note(chat) == ben.id, answer
    # LiveKit's report of an empty room ends it on the server's own connection, and says the same.
    meeting = ok(start(anna, chat))["id"]
    assert report(meeting).status_code == 200
    assert note(chat) == ben.id
    meeting = ok(start(anna, chat))["id"]
    ok(act(ben, meeting, "join"))
    assert report(meeting).status_code == 200
    assert note(chat) is None, "taken: the note of a meeting that ended"
    # A group and a meeting set for a time keep that note.
    room = group(anna, ben, cleo)
    ok(act(anna, ok(start(anna, room))["id"], "end"))
    assert note(room) is None
    planned = ok(start(anna, chat, starts=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))["id"]
    begun(planned, 5)
    ok(act(anna, planned, "end"))
    assert note(chat) is None


def test_only_the_administration_tries_sound_and_picture(livekit, people):
    anna, ben, _ = people
    assert anna.client.post(f"{MEETINGS}/check").status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (anna.id,))
    entry = ok(anna.client.post(f"{MEETINGS}/check"))
    token = claims(entry["token"])
    assert entry["url"] == PUBLIC and token["sub"] == anna.id and token["video"]["roomJoin"]
    room = token["video"]["room"]
    assert room.startswith("lumen-") and claims(ok(anna.client.post(f"{MEETINGS}/check"))["token"])["video"]["room"] != room
    # It is no meeting: nothing is written, and the report of its end finds none.
    meeting = str(uuid.UUID(room.removeprefix("lumen-")))
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM chat_meetings WHERE id=%s", (meeting,)).fetchone()["n"] == 0
    assert report(meeting).status_code == 200


@pytest.mark.parametrize("direct", [False, True])
def test_a_quiet_time_she_allowed_stops_the_ringing_except_for_chats_let_through(livekit, direct):
    from test_chat_lumen import person as with_account  # her account, for the run that asks for the quiet time
    from test_quiet import quiet  # here: test_quiet imports, over the devices tests, from this file
    anna, ben, cleo = with_account("Anna"), with_account("Ben"), with_account("Cleo")
    delivery(ben)
    if direct:
        through, held = pair(anna, ben), pair(cleo, ben)
    else:
        through, held = group(anna, ben, name="Umzug"), group(anna, ben, name="Kantine")
    task = running_task(ben.account, tools_enabled=True)
    quiet(task, ruhe_durch=[through])
    step, = steps(ben, task)
    decide(ben, step)
    for who, chat, rings in ((cleo if direct else anna, held, False), (anna, through, True)):
        meeting = ok(start(who, chat))["id"]
        if direct:
            assert ringing(ben, meeting)["quiet"] is not rings
        else:
            assert bool(ringing(ben, meeting)) is rings
        assert ("ring" in mitteilung(ben, meeting)["origin"]) is rings


def test_muting_settles_a_waiting_call_only_for_the_person_who_muted(livekit, people):
    from test_chat import mute
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = ok(start(anna, chat))["id"]
    ok(mute(ben, chat))
    assert notices(ben, meeting)[0]["resolved"]
    assert not notices(cleo, meeting)[0]["resolved"]
    assert meetings(ben)[meeting]["ring"] is None


def begun(meeting, minutes):
    """A set meeting whose time came this long ago."""
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=now()-make_interval(mins=>%s) WHERE id=%s", (minutes, meeting))


def test_starting_leads_into_the_set_meeting_that_is_on(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    planned = ok(start(anna, chat, starts=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))["id"]
    # Not yet its time: „starten“ begins another room.
    other = ok(start(ben, chat))["id"]
    assert other != planned
    ok(act(ben, other, "end"))
    assert meetings(ben)[planned]["on"] is False and 3500 + 1800 < meetings(ben)[planned]["ends_in"] <= 3600 + 1800

    # Its time lasts: everyone who starts comes into it, nobody is rung and LiveKit is not asked.
    begun(planned, 5)
    told = notices(cleo, planned)
    livekit.calls.clear()
    assert ok(start(ben, chat))["id"] == planned and ok(start(cleo, chat))["id"] == planned
    row = meetings(ben)[planned]
    assert (row["on"], row["ring"]) == (True, None) and 1400 < row["ends_in"] <= 1500
    assert notices(cleo, planned) == told and livekit.calls == []

    # Its time is over and nobody is there: no way back into an old empty room.
    begun(planned, 45)
    assert meetings(ben)[planned]["on"] is False and meetings(ben)[planned]["ends_in"] <= 0
    fresh = ok(start(ben, chat))["id"]
    assert fresh != planned
    ok(act(ben, fresh, "end"))

    # Somebody is still in it: it runs on, however long.
    livekit.answers = {"ListParticipants": {"participants": [{"identity": anna.id, "state": "ACTIVE"}]}}
    assert meetings(ben)[planned]["on"] is True
    assert ok(start(ben, chat))["id"] == planned
    ok(act(anna, planned, "end"))
    assert ok(start(ben, chat))["id"] != planned


def test_lumen_begins_no_second_room_beside_the_set_one_that_is_on(livekit):
    from test_chat_lumen import person as with_account
    anna, ben = with_account("Anna"), with_account("Ben")
    chat = group(anna, ben)
    planned = ok(start(anna, chat, starts=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()))["id"]
    begun(planned, 5)
    task = running_task(ben.account, tools_enabled=True)
    said = tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, meeting=dict(title="")))
    assert said["asked"] is False and "already on" in said["status"]
    assert steps(ben, task) == []
