"""A meeting set for a time is a Termin in the calendar of everyone in the chat, with a reminder and a way back
(`rust/src/chat_meeting_dates.rs`, called from `chat_meetings.rs` and `chat.rs`): the Termin is an ordinary event of the
person's own calendar, its id derived from meeting and person, and it points back through the payload key `_meeting`.
At its time a step of the worker's clock tells everyone in the chat that it has begun, once (`chat_meetings.rs`,
`chat_meetings.begun` of migration 487).
"""
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

import native_worker
import tool_dispatch
from accounts import no_quiet, quiet_time
from database import DataOwner, connection
from test_chat import CHATS, cursor, group, ok, person
from test_chat_devices import desktop_of
from test_chat_guests import invite as add_guest
from test_chat_meetings import act, delivery, ended, livekit as livekit, meetings, start
from test_desktop_app_scopes import app_client

pytestmark = pytest.mark.usefixtures("isolated_database")


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def soon(**span):
    return (datetime.now(timezone.utc) + timedelta(**span)).replace(microsecond=0)


def calendar(who, title="Büro"):
    return ok(who.client.post("/api/calendar/local", json=dict(id=str(uuid.uuid4()), title=title)))["id"]


def dates(meeting, who=None):
    """The Termine of a meeting in the calendars, as the database holds them: all, or those one person can see."""
    with connection(who.id if who else None) as db:
        return db.execute(
            "SELECT e.id,e.calendar_id,e.creator_id,e.payload,e.starts_at,e.ends_at,e.revision,c.title AS calendar "
            "FROM inbox_calendar_events e JOIN inbox_calendars c ON c.id=e.calendar_id "
            "WHERE e.payload->'_meeting'->>'id'=%s ORDER BY e.created,e.id", (meeting,)).fetchall()


def standing(meeting, who=None):
    return [row for row in dates(meeting, who) if not row["payload"].get("_trashed")]


def one(meeting, who):
    row, = standing(meeting, who)
    return row


def shown(who, row, begin):
    """What her calendar page lists for that day."""
    day = begin.date()
    page = ok(who.client.get(f"/api/calendar/local/{row['calendar_id']}/events",
                             params=dict(start=str(day - timedelta(days=1)), end=str(day + timedelta(days=2)))))
    return [item for item in page["items"] if item["id"] == str(row["id"])]


def reminders(who):
    with connection(who.id) as db:
        return db.execute("SELECT id,title,body,kind,origin,visible_after FROM notifications "
                          "WHERE origin->>'kind'='calendar_event' ORDER BY id").fetchall()


def remind(who):
    """Her calendar reminders as the worker makes them, with the Terminerinnerungen switched on."""
    no_quiet(who.client)
    settings = ok(who.client.get("/api/inbox/preferences"))
    ok(who.client.put("/api/inbox/preferences", json={**settings, "notify_calendar": True, "poll_minutes": 0}))


def work(who):
    with connection(who.id) as db:
        db.execute("UPDATE inbox_preferences SET processed_at=NULL")
    native_worker.step("inbox")


def test_a_set_meeting_stands_in_the_calendar_of_everyone_in_the_chat(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    add_guest(anna, chat)
    # Ben has two calendars: the Termin goes into the first one he made. Anna has none: hers is made.
    first = calendar(ben)
    calendar(ben, "Privat")
    begin = soon(hours=3)
    meeting = ok(start(anna, chat, title="Gartenfest planen", starts=begin.isoformat()))["id"]

    # Everyone with an account in the chat, the one who set it too; nobody outside and no guest.
    assert sorted(str(row["creator_id"]) for row in standing(meeting)) == sorted([anna.id, ben.id])
    assert standing(meeting, cleo) == []
    with connection(cleo.id) as db:
        assert db.execute("SELECT count(*) AS n FROM inbox_calendars").fetchone()["n"] == 0
    for who in (anna, ben):
        row = one(meeting, who)
        payload = row["payload"]
        assert (payload["title"], payload["reminder_minutes"], payload["repeat"]) == ("Gartenfest planen", 1, "none")
        assert row["starts_at"] == begin and row["ends_at"] - row["starts_at"] == timedelta(minutes=30)
        assert payload["_meeting"] == dict(chat=chat, id=meeting)
        assert "Anna" in payload["description"] and "Gartenhaus" in payload["description"]
    assert str(one(meeting, ben)["calendar_id"]) == first
    assert one(meeting, anna)["calendar"] == "Kalender"
    with connection(anna.id) as db:
        assert db.execute("SELECT count(*) AS n FROM inbox_calendars WHERE owner_id=%s", (anna.id,)).fetchone()["n"] == 1

    # The calendar shows it as any other, and says where it came from.
    row = one(meeting, ben)
    item, = shown(ben, row, begin)
    assert (item["title"], item["meeting"]) == ("Gartenfest planen", dict(chat=chat, id=meeting))
    assert "_meeting" not in item and shown(anna, one(meeting, anna), begin)

    # Both Termine are the person's own: she may change hers, and it stays hers.
    assert str(row["creator_id"]) == ben.id


def test_a_meeting_without_a_title_and_one_between_two(livekit, people):
    anna, ben, _ = people
    pair = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    meeting = ok(start(anna, pair, starts=soon(days=1).isoformat()))["id"]
    for who in (anna, ben):
        payload = one(meeting, who)["payload"]
        assert payload["title"] == "Besprechung" and payload["description"] == "Angesetzt von Anna."


def language(who, name):
    ok(who.client.put("/api/sync-preferences", json={"revision": 0, "enabled": False,
                                                      "profile": {"language": name, "appearance": "glass"}}))


def test_a_termin_is_written_in_her_language(livekit, people):
    anna, ben, cleo = people
    language(ben, "en")
    chat = group(anna, ben, cleo)
    meeting = ok(start(anna, chat, starts=soon(days=1).isoformat()))["id"]
    pair = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    alone = ok(start(anna, pair, starts=soon(days=1).isoformat()))["id"]
    # Ben set Lumen to English: the Termin, what it says and the calendar made for him are English; Anna's stay German.
    english = one(meeting, ben)
    assert (english["payload"]["title"], english["calendar"]) == ("Meeting", "Calendar")
    assert english["payload"]["description"] == "Meeting in “Gartenhaus”. Set by Anna."
    assert one(alone, ben)["payload"]["description"] == "Set by Anna."
    german = one(meeting, anna)
    assert (german["payload"]["title"], german["calendar"]) == ("Besprechung", "Kalender")
    assert german["payload"]["description"] == "Besprechung in „Gartenhaus“. Angesetzt von Anna."
    # What the people wrote stays as they wrote it.
    titled = ok(start(anna, chat, title="Quittenernte", starts=soon(days=2).isoformat()))["id"]
    assert one(titled, ben)["payload"]["title"] == "Quittenernte"


def test_a_meeting_that_begins_at_once_is_no_termin(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat))["id"]
    assert dates(meeting) == []
    assert meetings(ben)[meeting]["date"] is None


def test_the_same_request_again_makes_no_second_termin(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    body = dict(title="Gartenfest", starts=soon(days=1).isoformat(), key=str(uuid.uuid4()))
    meeting = ok(start(anna, chat, **body))["id"]
    assert ok(start(anna, chat, **body))["id"] == meeting
    assert len(standing(meeting)) == 2
    # Another meeting meant is another Termin.
    other = ok(start(anna, chat, **body | dict(key=str(uuid.uuid4()))))["id"]
    assert other != meeting and len(standing(other)) == 2 and len(standing(meeting)) == 2
    with connection(ben.id) as db:
        assert db.execute("SELECT count(*) AS n FROM inbox_calendar_events").fetchone()["n"] == 2


def test_muted_members_have_the_termin_too(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    meeting = ok(start(anna, chat, starts=soon(days=1).isoformat()))["id"]
    assert len(standing(meeting)) == 3 and len(standing(meeting, cleo)) == 1


def test_the_reminder_comes_where_she_has_calendar_reminders_on(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    remind(ben)
    begin = soon(minutes=40)
    meeting = ok(start(anna, chat, title="Gartenfest", starts=begin.isoformat()))["id"]
    work(ben)
    work(anna)
    row, = reminders(ben)
    assert (row["title"], row["body"], row["kind"]) == ("Deine Terminerinnerung", "Gartenfest", "reminder")
    assert row["origin"]["item_id"] == str(one(meeting, ben)["id"])
    assert row["visible_after"] == begin - timedelta(minutes=1)
    # Anna never switched them on: the Termin stands in her calendar, no reminder is made for her.
    assert reminders(anna) == []


def test_calling_a_meeting_off_takes_the_termin_back(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    remind(ben)
    begin = soon(minutes=40)
    meeting = ok(start(anna, chat, starts=begin.isoformat()))["id"]
    other = ok(start(anna, chat, starts=soon(hours=3).isoformat()))["id"]
    # A guest of the chat is no member with a calendar: calling off passes them by.
    add_guest(anna, chat)
    work(ben)
    assert len(reminders(ben)) == 2
    row = one(meeting, ben)
    after = cursor(ben)
    ok(act(anna, meeting, "end"))
    assert standing(meeting) == [] and len(dates(meeting)) == 3
    assert shown(ben, row, begin) == []
    # The page of every one of them hears that the calendar changed, and the reminder no longer holds.
    assert [e["payload"]["id"] for e in ok(ben.client.get("/api/events", params=dict(after=after))) if e["kind"] == "calendar.changed"] == [str(row["calendar_id"])]
    work(ben)
    first, = [n for n in reminders(ben) if n["origin"]["item_id"] == str(row["id"])]
    gone = ok(ben.client.get(f"/api/notifications/{first['id']}"))
    assert gone["source_current"] is False and gone["resolved"] is True
    # Another meeting's Termine stay, and a second call changes nothing.
    assert len(standing(other)) == 3
    assert act(anna, meeting, "end").status_code == 404 and len(dates(meeting)) == 3


def test_a_meeting_that_has_begun_leaves_its_termin_in_the_calendar_when_it_ends(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat, starts=soon(hours=1).isoformat()))["id"]
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=now()-interval '1 hour' WHERE id=%s", (meeting,))
    ok(act(anna, meeting, "end"))
    assert len(standing(meeting)) == 2


def test_who_leaves_or_is_taken_out_of_the_chat_keeps_no_termin(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = ok(start(anna, chat, starts=soon(days=1).isoformat()))["id"]
    assert len(standing(meeting)) == 3
    add_guest(anna, chat)
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert sorted(str(row["creator_id"]) for row in standing(meeting)) == sorted([anna.id, cleo.id])
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    assert [str(row["creator_id"]) for row in standing(meeting)] == [anna.id]
    # A meeting that had begun stays in the calendar of one who leaves later: it happened.
    again = group(anna, ben)
    gone = ok(start(anna, again, starts=soon(hours=1).isoformat()))["id"]
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=now()-interval '1 hour' WHERE id=%s", (gone,))
    ok(ben.client.delete(f"{CHATS}/{again}/members/{ben.id}"))
    assert len(standing(gone)) == 2


def test_the_meeting_knows_whether_a_termin_stands_for_her(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat, starts=soon(days=1).isoformat()))["id"]
    for who in (anna, ben):
        row = one(meeting, who)
        assert meetings(who)[meeting]["date"] == dict(calendar=str(row["calendar_id"]), event=str(row["id"]))
    # She took hers out of the calendar herself: then it says so, for her alone.
    row = one(meeting, ben)
    ok(ben.client.delete(f"/api/calendar/local/{row['calendar_id']}/events/{row['id']}", params=dict(revision=row["revision"])))
    assert meetings(ben)[meeting]["date"] is None and meetings(anna)[meeting]["date"]
    # Calling it off again finds hers already out; nothing breaks.
    ok(act(anna, meeting, "end"))
    assert standing(meeting) == []


def test_a_calendar_that_cannot_take_the_termin_does_not_stop_the_meeting(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    with connection() as db:
        db.execute("CREATE FUNCTION refuse_date() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                   "IF NEW.creator_id=%s::uuid THEN RAISE EXCEPTION 'no room'; END IF; RETURN NEW; END $$" % repr(ben.id))
        db.execute("CREATE TRIGGER refuse_date BEFORE INSERT ON inbox_calendar_events FOR EACH ROW EXECUTE FUNCTION refuse_date()")
    body = dict(starts=soon(days=1).isoformat(), key=str(uuid.uuid4()))
    result = ok(start(anna, chat, **body))
    meeting = result["id"]
    assert result["calendar_failed"] == ["Ben"]
    assert all("calendar_failed" not in meetings(who)[meeting] for who in (anna, ben, cleo))
    # Even if the calendar works again, repeating this invitation must not write again.
    with connection() as db:
        db.execute("DROP TRIGGER refuse_date ON inbox_calendar_events")
    assert ok(start(anna, chat, **body)) == {"id": meeting}
    assert meeting in meetings(ben)
    assert sorted(str(row["creator_id"]) for row in standing(meeting)) == sorted([anna.id, cleo.id])
    assert meetings(ben)[meeting]["date"] is None
    # Her Mitteilung is there all the same.
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s AND source_key=%s",
                          (ben.id, f"meeting:{meeting}")).fetchone()["n"] == 1


def test_a_window_with_the_right_chat_alone_sets_it_too(livekit):
    owner, user, device, native, carl = desktop_of("Carl")
    ben = person("Ben")
    chat = group(carl, ben)
    window = app_client(native, user, device, "chat")
    begin = soon(days=1)
    meeting = ok(window.post(f"{CHATS}/{chat}/meetings", json=dict(title="Fenster", starts=begin.isoformat())))["id"]
    assert sorted(str(row["creator_id"]) for row in standing(meeting)) == sorted([carl.id, ben.id])
    row = one(meeting, carl)
    assert ok(window.get("/api/meetings"))["meetings"][0]["date"] == dict(calendar=str(row["calendar_id"]), event=str(row["id"]))
    ok(window.post(f"/api/meetings/{meeting}/end"))
    assert standing(meeting) == []


def move(who, row, begin, **fields):
    body = dict(id=str(row["id"]), revision=row["revision"], title=row["payload"]["title"],
                start=begin.isoformat(), end=(begin + timedelta(hours=1)).isoformat())
    return ok(who.client.put(f"/api/calendar/local/{row['calendar_id']}/events/{row['id']}", json={**body, **fields}))


def test_the_others_are_told_each_time_a_meeting_moves(livekit, people):
    from test_chat_meetings import notices
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    begin = soon(hours=2)
    meeting = ok(start(anna, chat, starts=begin.isoformat()))["id"]

    def told(who):
        return [(row["title"], row["read"]) for row in notices(who, meeting)]

    def read(who):
        row = next(row for row in ok(who.client.get("/api/notifications"))["items"] if row["origin"].get("meeting") == meeting)
        ok(who.client.post(f"/api/notifications/{row['id']}", json=dict(revision=row["state_revision"], read=True)))

    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    before = told(cleo)
    for target in (soon(hours=4), begin):
        read(ben)
        move(anna, one(meeting, anna), target)
        assert told(ben) == [("Besprechung in „Gartenhaus“ verschoben", False)]
    # Whoever moved it knows, and a muted chat stays quiet.
    assert told(anna) == [] and told(cleo) == before
    # Her own copy is her own business.
    read(ben)
    move(ben, one(meeting, ben), soon(hours=6))
    assert told(ben) == [("Besprechung in „Gartenhaus“ verschoben", True)]


def test_moving_and_undoing_the_organizers_date_moves_the_invitation_and_reminders(livekit, people):
    from test_chat_meetings import invited
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    remind(ben)
    begin, later, own = soon(minutes=40), soon(hours=2), soon(hours=3)
    meeting = ok(start(anna, chat, title="Garten", starts=begin.isoformat()))["id"]
    key = meetings(anna)[meeting]["key"]
    work(ben)
    move(cleo, one(meeting, cleo), own)
    assert datetime.fromisoformat(meetings(anna)[meeting]["starts"]) == begin
    for target, minutes in [(later, 60), (begin, 30)]:
        # The editor takes a single change back with another PUT at the latest revision.
        move(anna, one(meeting, anna), target, end=(target + timedelta(minutes=minutes)).isoformat())
        assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == target
        assert datetime.fromisoformat(ok(invited(key))["starts"]) == target
        work(ben)
        copy = one(meeting, ben)
        assert (copy["starts_at"], copy["ends_at"]) == (target, target + timedelta(minutes=30))
        pending = [n["visible_after"] for n in reminders(ben)
                   if not ok(ben.client.get(f"/api/notifications/{n['id']}"))["resolved"]]
        assert pending == [target - timedelta(minutes=1)]
        assert one(meeting, cleo)["starts_at"] == own


@pytest.mark.parametrize("personal", ["delete", "series", "day", "past", "copy_series", "card"])
def test_personal_calendar_changes_stay_personal(livekit, people, personal):
    from test_chat_meetings import invited
    anna, ben, _ = people
    begin, later = soon(hours=2), soon(hours=4)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat()))["id"]
    key = meetings(ben)[meeting]["key"]
    row = one(meeting, anna)
    if personal == "card":
        task = native_worker.running_task(dict(id=anna.id, data_owner=DataOwner(uuid.UUID(anna.id))), watched=False)
        event = dict(id=str(row["id"]), revision=row["revision"], start=later.isoformat(),
                     end=(later + timedelta(hours=1)).isoformat())
        assert tool_dispatch.invoke(task, "lumen_inbox_calendar_edit",
                                    dict(calendar_id=str(row["calendar_id"]), change=dict(event=event)))["done"] is False
        step, = ok(anna.client.get("/api/acts"))
        assert step["names"]["appointment"]["moves"] is True
        assert shown(anna, row, begin)[0].get("can_move_meeting")
        assert not shown(ben, one(meeting, ben), begin)[0].get("can_move_meeting")
    elif personal == "delete":
        path = f"/api/calendar/local/{row['calendar_id']}/events/{row['id']}"
        ok(anna.client.delete(path, params=dict(revision=row["revision"])))
        assert not standing(meeting, anna)
    elif personal == "series":
        move(anna, row, later, repeat="daily")
    elif personal == "day":
        day = soon(days=1).date()
        move(anna, row, later, start=str(day), end=str(day + timedelta(days=1)))
    elif personal == "past":
        move(anna, row, soon(days=-1))
    else:
        move(ben, one(meeting, ben), begin, repeat="weekly")
        move(anna, row, later)
    expected = later if personal == "copy_series" else begin
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == expected
    assert datetime.fromisoformat(ok(invited(key))["starts"]) == expected
    assert one(meeting, ben)["starts_at"] == begin
    if personal == "card":
        assert ok(anna.client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)))["state"] == "done"
        assert datetime.fromisoformat(ok(invited(key))["starts"]) == later
        assert one(meeting, ben)["starts_at"] == later


@pytest.mark.parametrize("minutes", [15, 60])
def test_personal_copy_duration_survives_a_move(livekit, people, minutes):
    anna, ben, _ = people
    begin, later = soon(hours=2), soon(hours=4)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat()))["id"]
    duration = timedelta(minutes=minutes)
    move(ben, one(meeting, ben), begin, end=(begin + duration).isoformat())
    for target in (later, begin):
        move(anna, one(meeting, anna), target, end=(target + timedelta(minutes=30)).isoformat())
        assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == target
        copy = one(meeting, ben)
        assert (copy["starts_at"], copy["ends_at"]) == (target, target + duration)
        event, = shown(ben, copy, target)
        assert datetime.fromisoformat(event["start"]) == target
        assert datetime.fromisoformat(event["end"]) == target + duration


def test_organizer_extends_first_then_moves_and_undoes_without_changing_the_copy(livekit, people):
    anna, ben, _ = people
    begin, later = soon(hours=2), soon(hours=4)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat()))["id"]
    # First only extend Anna's appointment. Then move it and take the move back.
    for target in (begin, later, begin):
        move(anna, one(meeting, anna), target, end=(target + timedelta(hours=1)).isoformat())
        assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == target
        for who, minutes in [(anna, 60), (ben, 30)]:
            row = one(meeting, who)
            assert (row["starts_at"], row["ends_at"]) == (target, target + timedelta(minutes=minutes))


def test_the_same_instant_with_another_offset_does_not_move_the_meeting(livekit, people):
    anna, ben, _ = people
    begin, own = soon(hours=2), soon(hours=4)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat()))["id"]
    # Turning a series back into a single appointment is personal too.
    move(anna, one(meeting, anna), own, repeat="daily")
    move(anna, one(meeting, anna), own)
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == begin
    move(anna, one(meeting, anna), own.astimezone(timezone(timedelta(hours=2))))
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == begin
    assert one(meeting, ben)["starts_at"] == begin


def test_move_receipt_distinguishes_a_shared_move_from_a_personal_copy_duration(livekit, people):
    anna, ben, _ = people
    begin, later = soon(hours=2), soon(hours=4)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat()))["id"]
    assert not move(ben, one(meeting, ben), begin).get("meeting_moved")
    assert move(anna, one(meeting, anna), later).get("meeting_moved")
    assert move(anna, one(meeting, anna), begin).get("meeting_moved")


def test_a_meeting_held_once_waits_for_her_yes_also_when_her_appointment_is_past(livekit, people):
    anna, ben, _ = people
    begin = soon(days=1)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat()))["id"]
    past = soon(days=-1)
    move(anna, one(meeting, anna), past)
    row = one(meeting, anna)
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == begin
    assert shown(anna, row, past)[0].get("can_move_meeting")
    target = begin + timedelta(hours=4)
    event = dict(id=str(row["id"]), revision=row["revision"], start=target.isoformat(),
                 end=(target + timedelta(hours=1)).isoformat())
    task = native_worker.running_task(dict(id=anna.id, data_owner=DataOwner(uuid.UUID(anna.id))))
    result = tool_dispatch.invoke(task, "lumen_inbox_calendar_edit",
                                  dict(calendar_id=str(row["calendar_id"]), change=dict(event=event)))
    assert result["done"] is False
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == begin


BEGUN = "Besprechung in „Gartenhaus“ hat begonnen"
SET = "Besprechung in „Gartenhaus“ angesetzt"


def told(who):
    """Her Mitteilungen of meetings and of the calendar, in the order they were made."""
    with connection() as db:
        return db.execute("SELECT title,body,read,resolved,push_mode,push_pending,push_after,origin,updated FROM notifications "
                          "WHERE user_id=%s AND (source_key LIKE 'meeting:%%' OR origin->>'kind'='calendar_event') ORDER BY id",
                          (who.id,)).fetchall()


def titles(*people_):
    return [[row["title"] for row in told(who)] for who in people_]


def come(meeting, ago=timedelta(seconds=1)):
    """The time of this meeting came `ago` ago."""
    with connection() as db:
        db.execute("UPDATE chat_meetings SET starts=now()-%s::interval WHERE id=%s", (ago, meeting))


def tick():
    """One step of the worker's clock: how many meetings it took up."""
    return native_worker.step("meetings")["begun"]


def began(meeting):
    with connection() as db:
        return db.execute("SELECT begun IS NOT NULL AS done FROM chat_meetings WHERE id=%s", (meeting,)).fetchone()["done"]


def planned(who, chat, **body):
    return ok(start(who, chat, **dict(starts=soon(hours=1).isoformat()) | body))["id"]


def test_at_its_time_everyone_in_the_chat_is_told_once_also_who_set_it(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat, title="Gartenfest planen")
    # Before its time there is the invitation and nothing else.
    assert tick() == 0 and not began(meeting)
    assert titles(anna, ben, cleo) == [[], [SET], [SET]]
    # Ben put the invitation off until later: at its time it is back all the same.
    with connection() as db:
        db.execute("UPDATE notifications SET snoozed_until=now()+interval '1 day' WHERE user_id=%s", (ben.id,))
    come(meeting)
    after = cursor(ben)
    assert tick() == 1 and began(meeting)
    for who in people:
        row, = told(who)
        assert (row["title"], row["body"], row["read"], row["resolved"]) == (BEGUN, "Gartenfest planen", False, False)
        # It does not ring.
        assert row["origin"] == dict(kind="chat", id=chat, meeting=meeting, begun=True)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM notifications WHERE snoozed_until IS NOT NULL").fetchall()
    assert [e["kind"] for e in ok(ben.client.get("/api/events", params=dict(after=after)))
            if e["kind"].startswith("notification.")] == ["notification.created"]
    stand = [told(who) for who in people]
    assert tick() == 0 and [told(who) for who in people] == stand


def test_after_a_restore_nobody_is_called_together_for_what_has_begun(livekit, people):
    """What came due between the backup and the restore is over; a meeting still to come is told as always."""
    anna, ben, _ = people
    due, later = (planned(anna, group(anna, ben)) for _ in range(2))
    come(due)
    cut = (Path(__file__).parents[1] / "updater/src/sql/stop-delivery.sql").read_text()
    with connection() as db:
        db.execute(cut.replace("COMMIT;", ""))
        left = db.execute("SELECT id FROM chat_meetings WHERE begun IS NULL").fetchall()
        db.rollback()
    assert [str(row["id"]) for row in left] == [later]
    assert not began(due)


def test_two_ticks_at_once_tell_once_and_one_that_breaks_off_is_done_again(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben))
    come(meeting)
    # Another tick holds the meeting: this one leaves it.
    with connection() as db:
        db.execute("SELECT 1 FROM chat_meetings WHERE id=%s FOR UPDATE", (meeting,))
        assert tick() == 0
    assert titles(anna, ben) == [[], [SET]]
    # It breaks off at one of them: nothing of it stays, and the next step does it whole.
    with connection() as db:
        db.execute("CREATE FUNCTION refuse_notice() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                   "IF NEW.user_id=%s::uuid THEN RAISE EXCEPTION 'no room'; END IF; RETURN NEW; END $$" % repr(ben.id))
        db.execute("CREATE TRIGGER refuse_notice BEFORE INSERT ON notifications FOR EACH ROW EXECUTE FUNCTION refuse_notice()")
    with pytest.raises(AssertionError):
        tick()
    assert not began(meeting) and titles(anna, ben) == [[], [SET]]
    with connection() as db:
        db.execute("DROP TRIGGER refuse_notice ON notifications")
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: tick(), range(2))) == [0, 1]
    assert titles(anna, ben) == [[BEGUN], [BEGUN]]


def test_with_factory_settings_it_goes_to_the_phone_at_once(livekit, people):
    anna, ben, cleo = people
    # No choice of how a kind is delivered; only the hours of the quiet time, so that the test runs at any hour.
    for who in (anna, ben):
        no_quiet(who.client)
    hour = datetime.now(timezone.utc).hour
    quiet_time(cleo.client, start=hour, end=(hour + 2) % 24)
    meeting = planned(anna, group(anna, ben, cleo))
    come(meeting)
    assert tick() == 1
    for who in (anna, ben):
        row, = told(who)
        assert (row["push_mode"], row["push_pending"]) == ("immediate", True)
        assert row["push_after"] <= datetime.now(timezone.utc)
    # Her quiet time holds as for everything else.
    row, = told(cleo)
    assert row["push_pending"] and row["push_after"] > datetime.now(timezone.utc)


def quiet_through(who, *chats):
    """A quiet time she allowed Lumen ("Ruhe bis"), an hour long, that lets these chats through."""
    with connection() as db:
        db.execute("INSERT INTO acts(id,user_id,kind,area,title,step,asked,state,decided) VALUES(gen_random_uuid(),%s,'quiet','tasks',"
                   "'Ruhe',jsonb_build_object('kind','quiet','until',now()+interval '1 hour','except',%s::jsonb),true,'done',now())",
                   (who.id, json.dumps(chats)))


def owed(who):
    """What her phone is still to get of a meeting, and whether her quiet time holds it."""
    with connection(who.id) as db:
        return [(row["title"], row["held"]) for row in db.execute(
            "SELECT title,lumen_quiet_until(origin) IS NOT NULL AS held FROM notifications WHERE push_pending "
            "AND (source_key LIKE 'meeting:%' OR origin->>'kind'='calendar_event') ORDER BY id").fetchall()]


def test_who_has_the_reminder_of_the_calendar_is_not_told_twice(livekit, people):
    anna, ben, cleo = people
    dora, emil = person("Dora"), person("Emil")
    frida, gerd, hans = person("Frida"), person("Gerd"), person("Hans")
    chat = group(anna, ben, cleo, dora, emil, frida, gerd, hans)
    for who in (ben, cleo, dora, emil, frida, gerd, hans):
        remind(who)
    # Ben leaves the delivery as it is from the factory: his reminder stays in Lumen. The others have theirs on the phone.
    for who in (cleo, dora, emil, frida, gerd):
        delivery(who, reminder="immediate")
    delivery(hans, reminder="immediate", message="inbox")
    # Real time: the reminder is made before the start, as the worker does it.
    begin = soon(seconds=40)
    meeting = planned(anna, chat, starts=begin.isoformat())
    # Emil chose an hour before for this one: that one is not the call of the meeting.
    move(emil, one(meeting, emil), begin, reminder_minutes=60)
    work(ben)
    reminder = "Deine Terminerinnerung"
    assert titles(ben, cleo, dora, emil, frida, gerd, hans) == [[SET, reminder]] * 7
    # A "Ruhe bis" holds the reminder back. Frida lets this chat through, Gerd does not; Hans does, but has no chat
    # message on his phone at all.
    quiet_through(frida, chat)
    quiet_through(gerd)
    quiet_through(hans, chat)
    # Dora takes her Termin out again: her reminder holds no longer, so she is told after all.
    row = one(meeting, dora)
    ok(dora.client.delete(f"/api/calendar/local/{row['calendar_id']}/events/{row['id']}", params=dict(revision=row["revision"])))
    time.sleep(max(0, (begin - datetime.now(timezone.utc)).total_seconds()) + 0.5)
    assert tick() == 1
    assert titles(anna, ben, cleo, dora, emil, frida, gerd, hans) == [
        [BEGUN], [BEGUN, reminder], [SET, reminder], [BEGUN, reminder], [BEGUN, reminder],
        [BEGUN, reminder], [SET, reminder], [SET, reminder]]
    # Nobody is left without a call: the meeting passes where the reminder is held, else the reminder comes later.
    assert [owed(who) for who in (frida, gerd, hans)] == [[(BEGUN, False)], [(reminder, True)], [(reminder, True)]]
    # Who is told hears it on the phone, and of the meeting one card stays open: the reminder is done with.
    for who in (ben, dora, emil, frida):
        called, done = told(who)
        assert (called["push_mode"], called["push_pending"]) == ("immediate", True)
        assert (done["read"], done["resolved"], done["push_pending"]) == (True, True, False)
    _, called = told(cleo)
    assert (called["push_mode"], called["read"], called["resolved"]) == ("immediate", False, False)


def waiting(count, other=None):
    """Until `count` statements wait for a lock, or the other request is through."""
    for _ in range(600):
        with connection() as db:
            if db.execute("SELECT count(*) AS n FROM pg_stat_activity "
                          "WHERE datname=current_database() AND wait_event_type='Lock'").fetchone()["n"] >= count:
                return
        if other and other.done():
            return
        time.sleep(0.05)
    raise AssertionError("nothing waits")


@pytest.mark.parametrize("what", ["end", "leave"])
def test_what_happens_while_it_is_told_is_not_undone_by_the_telling(livekit, people, what):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    meeting = planned(anna, chat)
    # Nothing to see for a statement that began before the telling: Cleo's is done with, Anna has none yet.
    ok(act(cleo, meeting, "join"))
    no_quiet(cleo.client)
    come(meeting)
    with ThreadPoolExecutor(2) as pool:
        # Her delivery settings are held: the telling stops at her, with the meeting in its hand.
        with connection() as db:
            db.execute("SELECT 1 FROM notification_preferences WHERE user_id=%s FOR UPDATE", (cleo.id,))
            ticking = pool.submit(tick)
            waiting(1)
            other = pool.submit((lambda: act(anna, meeting, "end")) if what == "end"
                                else (lambda: cleo.client.delete(f"{CHATS}/{chat}/members/{cleo.id}")))
            waiting(2, other)
        assert ticking.result() == 1
        ok(other.result())
    for who in (people if what == "end" else [cleo]):
        row, = told(who)
        assert (row["read"], row["resolved"], row["push_pending"]) == (True, True, False), who.name


def test_after_a_move_it_is_told_at_the_new_time_only(livekit, people):
    anna, ben, _ = people
    remind(ben)
    begin = soon(seconds=15)
    meeting = planned(anna, group(anna, ben), starts=begin.isoformat())
    work(ben)  # A reminder of the old time, which says nothing about the new one.
    move(anna, one(meeting, anna), soon(hours=3))
    time.sleep(max(0, (begin - datetime.now(timezone.utc)).total_seconds()) + 0.5)
    assert tick() == 0 and not began(meeting)
    come(meeting)
    assert tick() == 1
    assert [row["title"] for row in told(ben) if row["origin"]["kind"] == "chat"] == [BEGUN]
    assert titles(anna) == [[BEGUN]]


def test_not_after_calling_off_muting_or_leaving_and_also_who_came_later(livekit, people):
    anna, ben, cleo = people
    dora, emil = person("Dora"), person("Emil")
    chat = group(anna, ben, cleo, dora)
    off = planned(anna, chat)
    ok(act(anna, off, "end"))
    come(off)
    assert tick() == 0 and BEGUN not in sum(titles(anna, ben, cleo, dora), [])

    meeting = planned(anna, chat, starts=soon(hours=20).isoformat())
    ok(ben.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    # Muted for a while only: what counts is how it is at its time.
    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=False)))
    ok(dora.client.delete(f"{CHATS}/{chat}/members/{dora.id}"))
    # Who goes keeps no open invitation to what is closed to her.
    assert all(row["read"] and row["resolved"] for row in told(dora))
    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[emil.id])))
    # The day before, Cleo tried the room and read the chat.
    ok(act(cleo, meeting, "join"))
    seq = ok(cleo.client.post(f"{CHATS}/{chat}/messages", json=dict(text="Bis morgen", key=str(uuid.uuid4()))))["seq"]
    ok(cleo.client.post(f"{CHATS}/{chat}/read", json=dict(seq=seq)))
    assert told(cleo)[-1]["read"]
    come(meeting)
    assert tick() == 1
    assert [BEGUN in titles_ for titles_ in titles(anna, ben, cleo, dora, emil)] == [True, False, True, False, True]
    assert not told(cleo)[-1]["read"] and not told(cleo)[-1]["resolved"]


@pytest.mark.parametrize("minutes,said", [(29, True), (31, False)])
def test_a_server_that_was_off_tells_while_the_termin_still_lasts(livekit, people, minutes, said):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben))
    come(meeting, timedelta(minutes=minutes))
    assert tick() == 1 and began(meeting)
    assert titles(anna, ben) == ([[BEGUN], [BEGUN]] if said else [[], [SET]])
    assert tick() == 0


@pytest.mark.parametrize("answers", [True, False])
def test_who_is_in_the_room_already_is_not_told(livekit, people, answers):
    anna, ben, cleo = people
    meeting = planned(anna, group(anna, ben, cleo))
    livekit.answers = {"ListParticipants": {"participants": [
        {"identity": ben.id, "state": "ACTIVE"}, {"identity": "guest:" + str(uuid.uuid4())}]}}
    if not answers:
        livekit.status = 500
    come(meeting)
    assert tick() == 1
    room = "lumen-" + uuid.UUID(meeting).hex
    assert ("ListParticipants", dict(room=room), dict(room=room, roomAdmin=True)) in livekit.calls
    assert titles(anna, ben, cleo) == [[BEGUN], [SET] if answers else [BEGUN], [BEGUN]]


def test_between_two_each_reads_the_name_of_the_other(livekit, people):
    anna, ben, _ = people
    pair = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    meeting = planned(anna, pair, title="Morgen")
    come(meeting)
    assert tick() == 1
    for who, other in ((anna, "Ben"), (ben, "Anna")):
        row, = told(who)
        assert (row["title"], row["body"]) == (f"Deine Besprechung mit {other} hat begonnen", "Morgen")
    # The iPhone app on an English device.
    english = {"User-Agent": "Lumen CFNetwork", "Accept-Language": "en"}
    # The meeting's title are the person's words: they are not translated.
    assert [(row["title"], row["body"]) for row in ok(ben.client.get("/api/notifications", headers=english))["items"]] == [
        ("Your meeting with Anna has started", "Morgen")]


def calling(who):
    """How each of her Mitteilungen of meetings goes to the phone."""
    with connection() as db:
        return {row["source_key"].removeprefix("meeting:"): (row["push_mode"], row["push_pending"]) for row in db.execute(
            "SELECT source_key,push_mode,push_pending FROM notifications WHERE user_id=%s AND source_key LIKE 'meeting:%%'",
            (who.id,)).fetchall()}


def test_saving_the_delivery_leaves_the_call_of_a_meeting_on_its_way(livekit, people):
    anna, ben, cleo = people
    hour = datetime.now(timezone.utc).hour
    night = (hour, (hour + 2) % 24)  # Their quiet hours are now: what calls them waits.
    delivery(ben, quiet=night)
    delivery(cleo, quiet=night, message="immediate")
    chat = group(anna, ben, cleo)
    begun = planned(anna, chat)
    ahead = planned(anna, chat, starts=soon(hours=5).isoformat())
    come(begun)
    assert tick() == 1
    started = ok(start(anna, chat))["id"]
    call, stays = ("immediate", True), ("inbox", False)
    assert calling(ben) == {begun: call, started: call, ahead: stays}
    assert calling(cleo) == {begun: call, started: call, ahead: call}
    # Saving the settings while they wait, without a choice for messages: both calls stay. What waited only because
    # she had chosen it, like the invitation, goes by her new choice.
    delivery(ben, quiet=night)
    delivery(cleo, quiet=night)
    assert calling(ben) == calling(cleo) == {begun: call, started: call, ahead: stays}
    delivery(ben, quiet=night, message="inbox")
    assert calling(ben) == {begun: stays, started: stays, ahead: stays}


def test_only_the_server_says_that_a_meeting_has_begun(livekit, people):
    anna, ben, _ = people
    meeting = planned(anna, group(anna, ben))
    with connection(anna.id) as db, pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("UPDATE chat_meetings SET begun=now() WHERE id=%s", (meeting,))


def test_a_cancel_that_breaks_off_leaves_nothing_half(livekit, people):
    anna, ben, _ = people
    meeting = ok(start(anna, group(anna, ben), starts=soon(hours=3).isoformat()))["id"]
    # The commit fails after every write of the cancel: neither the end nor the Termine may hold then.
    with connection() as db:
        db.execute("CREATE FUNCTION break_off() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'broken off'; END $$")
        db.execute("CREATE CONSTRAINT TRIGGER break_off AFTER UPDATE ON inbox_calendar_events "
                   "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION break_off()")
    assert act(anna, meeting, "end").status_code >= 500
    assert not ended(meeting) and len(standing(meeting)) == 2
    with connection() as db:
        db.execute("DROP TRIGGER break_off ON inbox_calendar_events")
    ok(act(anna, meeting, "end"))
    assert ended(meeting) and standing(meeting) == []


def test_one_word_per_moved_occurrence_in_the_readers_zone(livekit, people):
    from test_chat_meeting_series import change_time
    from zoneinfo import ZoneInfo
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    ok(cleo.client.post(f"{CHATS}/{chat}/mute", json=dict(muted=True)))
    prefs = ok(ben.client.get("/api/notifications/delivery"))
    ok(ben.client.put("/api/notifications/delivery", json={**prefs, "timezone": "Pacific/Auckland"}))
    start_at = soon(days=2)
    meeting = ok(start(anna, chat, starts=start_at.isoformat(), repeat="weekly", timezone="UTC"))["id"]
    old = start_at
    for target in [start_at + timedelta(hours=4), start_at]:
        change_time(anna, one(meeting, anna), start_at, target)
        word, = told(ben)
        assert "verschoben" in word["title"]
        for when in (old, target):
            assert when.astimezone(ZoneInfo("Pacific/Auckland")).strftime("%d.%m.%Y um %H:%M") in word["body"]
        assert not told(anna) and not told(cleo)
        old = target


@pytest.mark.parametrize("scope", ["one", "again"])
def test_lumen_waits_for_a_card_to_move_one_occurrence_and_to_take_it_back(livekit, scope):
    from test_calendar_steps import EDIT, held, edit, ended as finish, decide
    from test_chat_lumen import person
    from native_worker import running_task
    anna, ben = person("Anna"), person("Ben")
    begin = soon(days=2)
    meeting = ok(start(anna, group(anna, ben), starts=begin.isoformat(), repeat="weekly", timezone="UTC"))["id"]
    before = begin
    if scope == "again":
        from test_chat_meeting_series import change_time
        before += timedelta(hours=1)
        change_time(anna, one(meeting, anna), begin, before)
    mine = one(meeting, anna)
    target = begin + timedelta(hours=2)
    changes = dict(start=target.isoformat(), end=(target + timedelta(hours=1)).isoformat())
    task = running_task(anna.account)
    step = held(anna, task, EDIT, edit(str(mine["calendar_id"]), mine, changes, occurrence=begin.isoformat()))
    assert step["names"]["appointment"]["moves"] is True
    assert datetime.fromisoformat(meetings(anna)[meeting]["starts"]) == before
    finish(task)
    assert decide(anna, step)["state"] == "done"
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == target
    second = running_task(anna.account)
    back = held(anna, second, "lumen_code_control", dict(action="undo", step=step["id"]))
    card = back["names"]["appointment"]
    assert card["moves"] and card["meeting"] and card["calendar"]
    assert datetime.fromisoformat(card["after"]["start"]) == before
    assert datetime.fromisoformat(card["before"]["start"]) == target
    finish(second)
    assert decide(anna, back)["state"] == "done"
    assert datetime.fromisoformat(meetings(ben)[meeting]["starts"]) == before
    assert meetings(ben)[meeting]["recurrence"]["interval"] == 1
