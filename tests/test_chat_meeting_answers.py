"""„Ich komme“ and „Ich komme nicht“ for a meeting set for a time (`rust/src/chat_meetings.rs`, migration 490,
`meeting_answers`): every member of the chat answers, all of them see it, whoever said they are not coming has no
Termin and is not called when the time comes, and a move takes every answer away again.
"""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import execute, running_task
from test_chat import CHATS, group, ok
from test_chat_guests import invite as add_guest, look
from test_chat_lumen import asks, decide, parked, person, refused, turns, waiting
from test_chat_meeting_dates import BEGUN, come, language, move, one, soon, standing, tick, told
from test_chat_meetings import MEETINGS, act, delivery, livekit as livekit, meetings, mitteilung, start
from test_taskexec_tools import call, value

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def planned(who, chat, **body):
    return ok(start(who, chat, **dict(starts=soon(days=1).isoformat()) | body))["id"]


def answer(who, meeting, coming, starts=None):
    """As the card sends it: with the time it showed her."""
    return who.client.post(f"{MEETINGS}/{meeting}/answer",
                           json=dict(coming=coming, starts=starts or meetings(who)[meeting]["starts"]))


def stands(who, meeting):
    """Who comes, who does not and who has not said, as this person's list has it."""
    found = meetings(who)[meeting]["answers"]
    return {*found["coming"]}, {*found["not"]}, {*found["open"]}


def answers(meeting):
    with connection() as db:
        return db.execute("SELECT user_id,coming,answered FROM meeting_answers WHERE meeting_id=%s ORDER BY user_id",
                          (meeting,)).fetchall()


def slow(who):
    """Her appointments take a second to change, so that another request comes in meanwhile."""
    with connection() as db:
        db.execute("CREATE FUNCTION slow_date() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                   "IF NEW.creator_id=%s::uuid THEN PERFORM pg_sleep(1); END IF; RETURN NEW; END $$" % repr(who.id))
        db.execute("CREATE TRIGGER slow_date BEFORE UPDATE ON inbox_calendar_events FOR EACH ROW EXECUTE FUNCTION slow_date()")


def test_everyone_answers_and_all_see_it(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat, title="Gartenfest")
    # Who set it comes; the others have not said. All three read the same.
    for who in people:
        assert stands(who, meeting) == ({anna.id}, set(), {ben.id, cleo.id})
    invitation = mitteilung(ben, meeting)
    assert not invitation["read"] and not invitation["resolved"]
    assert ok(answer(ben, meeting, True)) == dict(id=meeting)
    assert stands(anna, meeting) == ({anna.id, ben.id}, set(), {cleo.id})
    # Answering is done with her invitation, on all her devices, and changes nobody else's.
    assert mitteilung(ben, meeting)["resolved"] and mitteilung(ben, meeting)["read"]
    assert not mitteilung(cleo, meeting)["resolved"]
    ok(answer(cleo, meeting, False))
    assert stands(ben, meeting) == ({anna.id, ben.id}, {cleo.id}, set())
    # She may change it until it begins.
    ok(answer(cleo, meeting, True))
    assert stands(ben, meeting) == ({anna.id, ben.id, cleo.id}, set(), set())
    # The same again changes nothing.
    before = answers(meeting)
    ok(answer(ben, meeting, True))
    assert answers(meeting) == before


def test_not_coming_takes_the_termin_and_coming_makes_it_stand_again(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    begin = soon(hours=3)
    meeting = planned(anna, chat, title="Gartenfest", starts=begin.isoformat())
    row = one(meeting, ben)
    ok(answer(ben, meeting, False))
    assert standing(meeting, ben) == [] and standing(meeting, anna)
    assert meetings(ben)[meeting]["date"] is None
    ok(answer(ben, meeting, True))
    back = one(meeting, ben)
    assert (back["id"], back["starts_at"], back["ends_at"]) == (row["id"], begin, begin + timedelta(minutes=30))
    assert meetings(ben)[meeting]["date"] == dict(calendar=str(back["calendar_id"]), event=str(back["id"]))
    # One that stands stays as it is, her own title and time included.
    move(ben, back, begin + timedelta(minutes=5), title="Mein Titel")
    revision = one(meeting, ben)["revision"]
    ok(answer(ben, meeting, True))
    assert (one(meeting, ben)["revision"], one(meeting, ben)["payload"]["title"]) == (revision, "Mein Titel")
    # Out of the Papierkorb it comes back at the time of the meeting, with her title and length.
    path = f"/api/calendar/local/{back['calendar_id']}/events/{back['id']}"
    ok(ben.client.delete(path, params=dict(revision=revision)))
    ok(answer(ben, meeting, True))
    mine = one(meeting, ben)
    assert (mine["payload"]["title"], mine["starts_at"], mine["ends_at"]) == ("Mein Titel", begin, begin + timedelta(hours=1))
    assert datetime.fromisoformat(mine["payload"]["start"]) == begin


def test_who_joined_later_has_the_termin_at_once_and_nobody_is_told(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = planned(anna, chat, title="Gartenfest")
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    assert stands(anna, meeting) == ({anna.id}, set(), {ben.id, cleo.id})
    row = one(meeting, cleo)
    assert told(cleo) == []
    ok(answer(cleo, meeting, True))
    assert one(meeting, cleo)["id"] == row["id"]
    # It names who set the meeting, not who answered.
    assert row["payload"]["description"] == "Besprechung in „Gartenhaus“. Angesetzt von Anna."
    assert told(cleo) == [] and stands(ben, meeting)[0] == {anna.id, cleo.id}


def test_a_move_opens_every_answer_again(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    begin, later = soon(hours=2), soon(hours=4)
    meeting = planned(anna, chat, title="Garten", starts=begin.isoformat())
    ok(answer(ben, meeting, False))
    ok(answer(cleo, meeting, True))
    old = meetings(ben)[meeting]["starts"]
    move(anna, one(meeting, anna), later)
    assert answers(meeting) == [] and stands(ben, meeting) == ({anna.id}, set(), {ben.id, cleo.id})
    # Who had said no has the Termin back, at the new time.
    assert (one(meeting, ben)["starts_at"], one(meeting, cleo)["starts_at"]) == (later, later)
    # A page that still shows the old time sets nothing.
    stale = answer(ben, meeting, False, old)
    assert stale.status_code == 409 and "verschoben" in stale.json()["detail"], stale.text
    assert answers(meeting) == [] and standing(meeting, ben)
    ok(answer(ben, meeting, False))
    # Moving back is a move: open again, and the answer of the first time does not come back.
    move(anna, one(meeting, anna), begin)
    assert answers(meeting) == [] and one(meeting, ben)["starts_at"] == begin


def test_what_she_deleted_by_hand_stays_gone_after_a_move(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben), starts=soon(hours=2).isoformat())
    row = one(meeting, ben)
    ok(ben.client.delete(f"/api/calendar/local/{row['calendar_id']}/events/{row['id']}", params=dict(revision=row["revision"])))
    move(anna, one(meeting, anna), soon(hours=4))
    assert standing(meeting, ben) == []


def test_who_is_not_coming_is_not_called_when_it_begins(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat, title="Gartenfest")
    ok(answer(ben, meeting, False))
    come(meeting)
    assert tick() == 1
    assert [row["title"] for row in told(ben)][-1] != BEGUN
    for who in (anna, cleo):
        assert [row["title"] for row in told(who)][-1] == BEGUN
    # Joining is open to everyone all the same.
    assert ok(act(ben, meeting, "join"))["token"]


def test_once_all_others_said_no_who_set_it_is_not_called_either(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat)
    ok(answer(ben, meeting, False))
    ok(answer(cleo, meeting, False))
    come(meeting)
    assert tick() == 1
    assert [row["title"] for who in people for row in told(who) if row["title"] == BEGUN] == []
    # What still stood open with her is done with.
    assert all(row["resolved"] for row in told(anna))


def test_one_between_two_and_one_alone_in_the_chat(livekit, people):
    anna, ben, _ = people
    pair = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    meeting = planned(anna, pair)
    ok(answer(ben, meeting, False))
    come(meeting)
    assert tick() == 1 and all(row["resolved"] for row in told(anna))
    assert [row["title"] for row in told(anna) if "begonnen" in row["title"]] == []
    # Alone with guests by link there is nobody who said no: she is called.
    alone = group(anna, ben)
    ok(ben.client.delete(f"{CHATS}/{alone}/members/{ben.id}"))
    theirs = planned(anna, alone)
    come(theirs)
    assert tick() == 1 and BEGUN in [row["title"] for row in told(anna)]


def test_no_answer_buttons_for_who_set_it_and_none_once_it_began(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = planned(anna, chat)
    starts = meetings(anna)[meeting]["starts"]
    mine = answer(anna, meeting, False)
    assert mine.status_code == 403 and "angesetzt" in mine.json()["detail"], mine.text
    come(meeting)
    late = answer(ben, meeting, False, starts)
    assert late.status_code == 409 and "begonnen" in late.json()["detail"], late.text
    # A meeting that began at once was never set: nothing to answer, no numbers.
    now = ok(start(anna, group(anna, ben)))["id"]
    assert meetings(ben)[now].get("answers") is None
    assert ok(anna.client.get(MEETINGS))["meetings"]
    refused = answer(ben, now, True, starts)
    assert refused.status_code == 400, refused.text
    ok(act(anna, meeting, "end"))
    assert answer(ben, meeting, True, starts).status_code == 404
    assert answers(meeting) == []


def test_who_leaves_takes_their_answer_along_and_comes_back_open(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat)
    ok(answer(ben, meeting, False))
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert answers(meeting) == [] and stands(anna, meeting) == ({anna.id}, set(), {cleo.id})
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[ben.id])))
    assert stands(ben, meeting) == ({anna.id}, set(), {cleo.id, ben.id})
    # Nobody else had said no: what she was told of him was done with as he went, and stays so.
    assert word(anna, meeting)["resolved"]
    ok(answer(ben, meeting, True))
    assert word(anna, meeting)["resolved"]


def test_who_set_it_and_left_or_is_disabled_is_neither_counted_nor_told(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(ben, chat)
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert stands(anna, meeting) == (set(), set(), {anna.id, cleo.id})
    before = told(ben)
    ok(answer(cleo, meeting, False))
    assert told(ben) == before
    other = planned(cleo, chat)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (cleo.id,))
    assert stands(anna, other) == (set(), set(), {anna.id})


def test_a_muted_chat_counts_as_open_and_she_answers_on_the_card(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    meeting = planned(anna, chat)
    assert stands(anna, meeting) == ({anna.id}, set(), {ben.id, cleo.id}) and told(cleo) == []
    ok(answer(cleo, meeting, True))
    assert stands(anna, meeting)[0] == {anna.id, cleo.id} and told(cleo) == []


def test_guests_see_and_answer_nothing(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    guest = add_guest(anna, chat)
    meeting = planned(anna, chat)
    ok(answer(ben, meeting, False))
    seen = ok(look(guest["key"]))
    assert "answers" not in str(seen) and "meeting_answers" not in str(seen)
    assert stands(anna, meeting) == ({anna.id}, {ben.id}, set())
    # Somebody who is not in the chat answers nothing.
    assert answer(cleo, meeting, True, meetings(ben)[meeting]["starts"]).status_code == 404
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"]) as db:
        db.execute("SET LOCAL ROLE lumen_app")
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (cleo.id,))
        assert db.execute("SELECT count(*) FROM meeting_answers").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("INSERT INTO meeting_answers(meeting_id,chat_id,user_id,coming) VALUES(%s,%s,%s,true)",
                       (meeting, chat, cleo.id))


def test_the_database_takes_an_answer_only_with_the_chat_of_the_meeting(livekit, people):
    anna, ben, _ = people
    chat, other = group(anna, ben), group(anna, ben)
    meeting = planned(anna, chat)
    with psycopg.connect(os.environ["LUMEN_DATABASE_URL"]) as db:
        db.execute("SET LOCAL ROLE lumen_app")
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (ben.id,))
        for wrong in ((meeting, other, ben.id), (meeting, chat, anna.id)):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
                db.execute("INSERT INTO meeting_answers(meeting_id,chat_id,user_id,coming) VALUES(%s,%s,%s,true)", wrong)
        db.execute("INSERT INTO meeting_answers(meeting_id,chat_id,user_id,coming) VALUES(%s,%s,%s,true)",
                   (meeting, chat, ben.id))


def test_a_calendar_that_cannot_follow_leaves_the_answer(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben))
    with connection() as db:
        db.execute("CREATE FUNCTION refuse_date() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                   "IF NEW.creator_id=%s::uuid THEN RAISE EXCEPTION 'no room'; END IF; RETURN NEW; END $$" % repr(ben.id))
        db.execute("CREATE TRIGGER refuse_date BEFORE INSERT OR UPDATE ON inbox_calendar_events FOR EACH ROW "
                   "EXECUTE FUNCTION refuse_date()")
    assert ok(answer(ben, meeting, False)) == dict(id=meeting, calendar_failed=True)
    assert stands(anna, meeting) == ({anna.id}, {ben.id}, set()) and standing(meeting, ben)
    with connection() as db:
        db.execute("DROP TRIGGER refuse_date ON inbox_calendar_events")
    # The same no again sees to the Termin and is no news.
    before, stand = answers(meeting), word(anna, meeting)
    assert ok(answer(ben, meeting, False)) == dict(id=meeting)
    assert standing(meeting, ben) == [] and answers(meeting) == before and word(anna, meeting) == stand


def test_a_move_and_an_answer_at_the_same_time_both_go_through(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben), starts=soon(hours=2).isoformat())
    old = meetings(ben)[meeting]["starts"]
    # The answer is held up in her calendar while it has the meeting; the move comes in meanwhile.
    slow(ben)
    later = soon(hours=5)
    with ThreadPoolExecutor(2) as pool:
        said = pool.submit(answer, ben, meeting, False, old)
        time.sleep(0.3)
        moved = pool.submit(move, anna, one(meeting, anna), later)
        assert said.result().status_code == 200, said.result().text
        assert moved.result()["meeting_moved"]
    assert answers(meeting) == [] and one(meeting, ben)["starts_at"] == later


def test_her_own_copy_moved_while_the_meeting_is_moved_both_go_through(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben), starts=soon(hours=2).isoformat())
    his, hers = one(meeting, ben), one(meeting, anna)
    # His own save is held up in the calendar with his row; the meeting is moved in the meantime.
    slow(ben)
    own = soon(hours=3)
    with ThreadPoolExecutor(2) as pool:
        by_hand = pool.submit(move, ben, his, own)
        time.sleep(0.3)
        moved = pool.submit(move, anna, hers, soon(hours=5))
        assert not by_hand.result().get("meeting_moved")
        assert moved.result()["meeting_moved"]
    # What he moved himself stays where he put it.
    assert one(meeting, ben)["starts_at"] == own


@pytest.mark.parametrize("coming", [True, False])
def test_an_answer_while_it_is_cancelled_finds_it_gone(livekit, people, coming):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben))
    starts = meetings(ben)[meeting]["starts"]
    # Cancelling is held up in his calendar; his answer comes in meanwhile.
    slow(ben)
    with ThreadPoolExecutor(2) as pool:
        ended = pool.submit(act, anna, meeting, "end")
        time.sleep(0.3)
        said = pool.submit(answer, ben, meeting, coming, starts)
        assert ended.result().status_code == 200, ended.result().text
        assert said.result().status_code == 404, said.result().text
    assert standing(meeting, ben) == [] and answers(meeting) == [] and word(anna, meeting) is None


@pytest.mark.parametrize("other", ["remove", "end"])
def test_who_set_it_moves_it_while_another_removes_her_or_cancels(livekit, people, other):
    anna, ben, _ = people
    chat = group(ben, anna)
    meeting = planned(anna, chat, starts=soon(hours=2).isoformat())
    hers = one(meeting, anna)
    # Her move is held up with her appointment in hand; he who manages the group takes it meanwhile.
    slow(anna)
    with ThreadPoolExecutor(2) as pool:
        moved = pool.submit(move, anna, hers, soon(hours=5))
        time.sleep(0.3)
        done = pool.submit(ben.client.delete, f"{CHATS}/{chat}/members/{anna.id}") if other == "remove" else (
            pool.submit(act, ben, meeting, "end"))
        assert moved.result()["meeting_moved"]
        assert done.result().status_code == 200, done.result().text
    assert standing(meeting, anna) == []


def test_a_move_gives_no_termin_to_who_never_had_one(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = planned(anna, chat, starts=soon(hours=2).isoformat())
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    # As where her calendar could not be written when she came.
    with connection() as db:
        db.execute("DELETE FROM inbox_calendar_events WHERE creator_id=%s", (cleo.id,))
    ok(answer(cleo, meeting, False))
    move(anna, one(meeting, anna), soon(hours=4))
    assert standing(meeting, cleo) == []


@pytest.mark.parametrize("there", ["guest", "in the room"])
def test_who_never_said_no_keeps_who_set_it_called(livekit, people, there):
    anna, ben, _ = people
    chat = group(anna, ben)
    if there == "guest":
        add_guest(anna, chat)
    else:
        # A guest by link is known only once they are in the room.
        livekit.answers = dict(ListParticipants=dict(participants=[dict(identity="gast-am-link")]))
    meeting = planned(anna, chat)
    ok(answer(ben, meeting, False))
    come(meeting)
    assert tick() == 1
    assert told(anna)[-1]["title"] == BEGUN
    assert [row["title"] for row in told(ben)][-1] != BEGUN


def test_the_way_leads_to_the_card_until_the_reminder_minute(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben))
    assert meetings(ben)[meeting]["waits"] is True
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=clock_timestamp()+interval '30 seconds' WHERE id=%s", (meeting,))
    assert meetings(ben)[meeting]["waits"] is False


# „Ich komme nicht“ tells who set the meeting, and nobody else.

NOT_BEN = "Ben kommt nicht zur Besprechung in „Gartenhaus“"
NOT_CLEO = "Cleo kommt nicht zur Besprechung in „Gartenhaus“"


def word(who, meeting):
    """The one Mitteilung of the meeting with her: title, body, read and settled, and whom it names."""
    with connection() as db:
        rows = db.execute("SELECT id,title,body,read,resolved,push_mode,push_pending,origin,updated FROM notifications "
                          "WHERE user_id=%s AND source_key=%s", (who.id, f"meeting:{meeting}")).fetchall()
    assert len(rows) <= 1
    return rows[0] if rows else None


def read(who, meeting):
    row = next(row for row in ok(who.client.get("/api/notifications"))["items"] if row["origin"].get("meeting") == meeting)
    ok(who.client.post(f"/api/notifications/{row['id']}", json=dict(revision=row["state_revision"], read=True)))


def test_each_no_tells_who_set_it_once_and_a_yes_tells_nobody(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat, title="Gartenfest")
    ok(answer(ben, meeting, True))
    assert word(anna, meeting) is None
    ok(answer(ben, meeting, False))
    said = word(anna, meeting)
    assert (said["title"], said["body"], said["read"], said["resolved"]) == (NOT_BEN, "Gartenfest", False, False)
    assert (said["origin"]["id"], said["origin"]["declined"]) == (chat, ben.id)
    # Nobody else hears of it: cleo keeps her invitation, ben has nothing new.
    assert word(cleo, meeting)["title"] == "Besprechung in „Gartenhaus“ angesetzt"
    assert word(ben, meeting)["resolved"]
    # A second tap changes and renews nothing.
    read(anna, meeting)
    stand = word(anna, meeting)
    ok(answer(ben, meeting, False))
    assert word(anna, meeting) == stand and stand["read"]
    # A new no after a yes is new to her.
    ok(answer(ben, meeting, True))
    ok(answer(ben, meeting, False))
    again = word(anna, meeting)
    assert (again["title"], again["read"], again["resolved"]) == (NOT_BEN, False, False)


def test_between_two_it_says_your_meeting(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"])
    ok(answer(ben, meeting, False))
    said = word(anna, meeting)
    assert (said["title"], said["body"]) == ("Ben kommt nicht zu deiner Besprechung", "")


def test_a_yes_takes_away_her_own_no_alone(livekit, people):
    anna, ben, cleo = people
    meeting = planned(anna, group(anna, ben, cleo))
    delivery(anna, message="immediate")
    ok(answer(ben, meeting, False))
    ok(answer(cleo, meeting, False))
    assert word(anna, meeting)["title"] == NOT_CLEO
    # Ben comes after all: what stands names Cleo and stays as it is.
    read(anna, meeting)
    stand = word(anna, meeting)
    ok(answer(ben, meeting, True))
    assert word(anna, meeting) == stand
    ok(answer(ben, meeting, False))
    assert word(anna, meeting)["title"] == NOT_BEN
    # The one it names comes: it is written anew with who still is not coming, and with nobody left it is done with.
    # It has gone to her phone and she has read it: it stays read, and nothing goes to her phone again.
    read(anna, meeting)
    with connection() as db:
        db.execute("UPDATE notifications SET push_pending=false WHERE user_id=%s", (anna.id,))
    ok(answer(ben, meeting, True))
    said = word(anna, meeting)
    assert (said["title"], said["origin"]["declined"], said["resolved"]) == (NOT_CLEO, cleo.id, False)
    assert said["read"] and not said["push_pending"]
    ok(answer(cleo, meeting, True))
    assert word(anna, meeting)["resolved"] and word(anna, meeting)["read"]
    # What she has settled herself is not brought up again by a yes.
    ok(answer(ben, meeting, False))
    ok(answer(cleo, meeting, False))
    with connection() as db:
        db.execute("UPDATE notifications SET read=true,resolved=true WHERE user_id=%s", (anna.id,))
    stand = word(anna, meeting)
    ok(answer(cleo, meeting, True))
    assert word(anna, meeting) == stand


def test_her_choices_hold_and_a_muted_chat_says_nothing(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat)
    hour = datetime.now(timezone.utc).hour
    delivery(anna, quiet=(hour, (hour + 2) % 24), message="immediate")
    ok(answer(ben, meeting, False))
    said = word(anna, meeting)
    assert said["push_mode"] == "immediate" and said["push_pending"]
    with connection(anna.id) as db:
        assert db.execute("SELECT push_after>now() AS later FROM notifications WHERE source_key=%s",
                          (f"meeting:{meeting}",)).fetchone()["later"]
    # Muting settles what waits, and nothing more comes.
    ok(anna.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    assert word(anna, meeting)["resolved"]
    stand = word(anna, meeting)
    ok(answer(cleo, meeting, False))
    assert word(anna, meeting) == stand


@pytest.mark.parametrize("done", ["join", "cancel", "move", "begin", "all"])
def test_what_happens_to_the_meeting_settles_the_word(livekit, people, done):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat, title="Gartenfest", starts=soon(hours=2).isoformat())
    ok(answer(ben, meeting, False))
    if done == "join":
        ok(act(anna, meeting, "join"))
    elif done == "cancel":
        ok(act(anna, meeting, "end"))
    elif done == "move":
        move(anna, one(meeting, anna), soon(hours=4))
    else:
        if done == "all":
            ok(answer(cleo, meeting, False))
        come(meeting)
        assert tick() == 1
    said = word(anna, meeting)
    if done == "begin":
        # Replaced by the call.
        assert (said["title"], said["resolved"], "declined" in said["origin"]) == (BEGUN, False, False)
    else:
        assert said["resolved"] and said["read"]
    if done == "move":
        # The same no to the new time is said again.
        ok(answer(ben, meeting, False))
        assert (word(anna, meeting)["title"], word(anna, meeting)["read"]) == (NOT_BEN, False)


def test_who_is_in_the_room_already_is_not_left_with_the_word(livekit, people):
    anna, ben, cleo = people
    meeting = planned(anna, group(anna, ben, cleo))
    ok(answer(ben, meeting, False))
    livekit.answers = dict(ListParticipants=dict(participants=[dict(identity=anna.id)]))
    come(meeting)
    assert tick() == 1
    said = word(anna, meeting)
    assert said["title"] == NOT_BEN and said["resolved"]


def test_the_word_reads_in_english_on_a_phone_and_keeps_the_title(livekit, people):
    anna, ben, _ = people
    language(anna, "en")
    meeting = planned(anna, group(anna, ben), title="Besprechung")
    ok(answer(ben, meeting, False))
    from test_chat_cards_language import PHONE
    row, = [row for row in ok(anna.client.get("/api/notifications/feed", headers=PHONE))["items"]
            if row["origin"].get("meeting") == meeting]
    assert (row["title"], row["body"]) == ("Ben isn’t coming to the meeting in “Gartenhaus”", "Besprechung")


# Lumen reads who is coming and answers with her yes, with the chat tools that are there.

def lumen_reads(who, chat):
    return tool_dispatch.invoke(running_task(who.account, tools_enabled=True), "lumen_chat_read", dict(chat=chat))


def ask(task, chat, **meeting):
    return tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, meeting=meeting))


def card(who, task):
    parked(task)
    row, = waiting(who, task)
    return row


def shown(row):
    return row["title"], {line["label"]: line["text"] for line in row["lines"]}


def test_lumen_reads_who_is_coming_by_name(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    assert "meetings" not in lumen_reads(ben, chat)
    meeting = planned(anna, chat, title="Gartenfest")
    ok(answer(ben, meeting, False))
    found, = lumen_reads(ben, chat)["meetings"]
    assert found == dict(id=meeting, title="Gartenfest", starts=meetings(ben)[meeting]["starts"], you="not_coming",
                         coming=["Anna"], not_coming=["Ben"], open=["Cleo"])
    assert [lumen_reads(who, chat)["meetings"][0]["you"] for who in (anna, cleo)] == ["organizer", "open"]


def test_where_somebody_without_an_account_reads_along_lumen_hears_nothing_of_it(livekit, people, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    anna, ben, _ = people
    chat = group(anna, ben)
    planned(anna, chat)
    add_guest(anna, chat)
    ok(asks(anna, chat, "@Lumen wer kommt?"))
    seen = []

    def model(turn, *_):
        seen.append(value(call(turn["_native"], "lumen_chat_read", dict(chat=chat), 2)))
        return "Dazu sehe ich hier nichts."

    monkeypatch.setattr(native_worker, "respond", model)
    execute(turns(anna)[-1]["id"])
    assert seen and "messages" in seen[0] and "meetings" not in seen[0], seen


@pytest.mark.parametrize("coming", [True, False])
def test_lumen_answers_only_with_her_yes(livekit, people, coming):
    anna, ben, _ = people
    chat = group(anna, ben)
    starts = datetime(datetime.now().year + 1, 3, 5, 10, 0, tzinfo=timezone.utc)
    meeting = planned(anna, chat, title="Gartenfest", starts=starts.isoformat())
    task = running_task(ben.account, tools_enabled=True)
    asked = ask(task, chat, id=meeting, coming=coming)
    assert asked["answered"] is False and answers(meeting) == []
    row = card(ben, task)
    question = "„Ich komme“ antworten?" if coming else "„Ich komme nicht“ antworten?"
    assert shown(row) == (question, {"Chat": "Gartenhaus", "Titel": "Gartenfest", "Beginn": f"05.03.{starts.year}, 10:00 UTC"})
    assert row["body"].startswith("Alle im Chat sehen deine Antwort.")
    # Her yes, nobody else's.
    assert decide(anna, task, row["id"], True).status_code in (403, 404, 409) and answers(meeting) == []
    ok(decide(ben, task, row["id"], True))
    assert [(str(one["user_id"]), one["coming"]) for one in answers(meeting)] == [(ben.id, coming)]
    assert len(standing(meeting, ben)) == int(coming)
    if not coming:
        # Her „nicht“ tells who set it, as a tap on the card does.
        assert word(anna, meeting)["title"] == NOT_BEN
    with connection() as db:
        receipt = db.execute("SELECT confirmation FROM assistant_tool_calls WHERE id=%s", (row["id"],)).fetchone()["confirmation"]
    assert receipt["effect"]["line"] == dict(what="Ich komme" if coming else "Ich komme nicht", subject="Gartenfest")


def test_the_card_of_an_answer_is_in_her_language(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    starts = datetime(datetime.now().year + 1, 3, 5, 10, 0, tzinfo=timezone.utc)
    meeting = planned(anna, chat, starts=starts.isoformat())
    language(ben, "en")
    task = running_task(ben.account, tools_enabled=True)
    ask(task, chat, id=meeting, coming=False)
    row = card(ben, task)
    assert shown(row) == ("Answer “I’m not coming”?", {"Chat": "Gartenhaus", "Start": f"5 Mar {starts.year}, 10:00 UTC"})
    assert row["body"].startswith("Everyone in the chat sees your answer.") and row["note"].startswith("If you allow it"), row


def test_an_answer_that_is_not_whole_or_cannot_be_asks_nothing(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    other = group(anna, ben)
    meeting = planned(anna, chat)
    late = group(anna, ben)
    begun = planned(anna, late)
    come(begun)
    task = running_task(ben.account, tools_enabled=True)
    start_at = soon(days=2).isoformat()
    for wanted in (dict(id=meeting), dict(coming=True), dict(id=meeting, coming=True, starts=start_at),
                   dict(id=meeting, coming=False, title="Planung"), dict(coming=False, title="Planung")):
        # Without starts such a call would begin a meeting at once and ring everybody.
        assert "Zum Antworten gehören genau id und coming" in refused(task, "lumen_chat_write", dict(chat=chat, meeting=wanted)), wanted
    assert "begonnen" in refused(task, "lumen_chat_write", dict(chat=late, meeting=dict(id=begun, coming=True)))
    # A meeting of another chat than the one named.
    assert refused(task, "lumen_chat_write", dict(chat=other, meeting=dict(id=meeting, coming=True)))
    assert "verschiebt oder sagt ab" in refused(running_task(anna.account, tools_enabled=True), "lumen_chat_write",
                                                dict(chat=chat, meeting=dict(id=meeting, coming=False)))
    assert refused(running_task(cleo.account, tools_enabled=True), "lumen_chat_write",
                   dict(chat=chat, meeting=dict(id=meeting, coming=True)))
    parked(task)
    assert waiting(ben, task) == [] and answers(meeting) == [] and answers(begun) == []


def test_moved_after_her_card_she_is_asked_again(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = planned(anna, chat, starts=datetime(datetime.now().year + 1, 3, 5, 10, 0, tzinfo=timezone.utc).isoformat())
    task = running_task(ben.account, tools_enabled=True)
    ask(task, chat, id=meeting, coming=False)
    old = card(ben, task)
    later = datetime(datetime.now().year + 1, 3, 6, 15, 0, tzinfo=timezone.utc)
    move(anna, one(meeting, anna), later)
    refusal = decide(ben, task, old["id"], True)
    assert refusal.status_code == 409 and "verschoben" in refusal.json()["detail"], refusal.text
    assert answers(meeting) == []
    new, = waiting(ben, task)
    assert new["id"] == old["id"] and shown(new)[1]["Beginn"] == f"06.03.{later.year}, 15:00 UTC", new
    # A window that still shows the old card answers nothing.
    assert decide(ben, task, old["id"], True).status_code == 409 and answers(meeting) == []
    ok(ben.client.post(f"/api/tasks/{task['id']}/approvals/tool/{new['id']}", json=dict(allow=True, renewed=new["renewed"])))
    assert [one["coming"] for one in answers(meeting)] == [False]


@pytest.mark.parametrize("how", ["leaves", "removed"])
def test_who_goes_is_named_no_longer_in_the_word_about_a_no(livekit, people, how):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat)

    def goes(who):
        by = who if how == "leaves" else anna
        ok(by.client.delete(f"{CHATS}/{chat}/members/{who.id}"))

    ok(answer(cleo, meeting, False))
    ok(answer(ben, meeting, False))
    read(anna, meeting)
    with connection() as db:
        db.execute("UPDATE notifications SET push_pending=false WHERE user_id=%s", (anna.id,))
    assert word(anna, meeting)["title"] == NOT_BEN
    # Ben goes: what stands names Cleo now, stays read and calls no device.
    goes(ben)
    said = word(anna, meeting)
    assert (said["title"], said["origin"]["declined"], said["read"], said["resolved"]) == (NOT_CLEO, cleo.id, True, False)
    assert not said["push_pending"]
    goes(cleo)
    assert word(anna, meeting)["resolved"]
