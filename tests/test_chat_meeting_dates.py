"""A meeting set for a time is a Termin in the calendar of everyone in the chat, with a reminder and a way back
(`rust/src/chat_meeting_dates.rs`, called from `chat_meetings.rs` and `chat.rs`). No table, no migration: the Termin is
an ordinary event of the person's own calendar, its id derived from meeting and person, and it points back through the
payload key `_meeting`.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import native_worker
from accounts import no_quiet
from database import connection
from test_chat import CHATS, cursor, group, ok, person
from test_chat_devices import desktop_of
from test_chat_guests import invite as add_guest
from test_chat_meetings import act, livekit as livekit, meetings, start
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
    meeting = ok(start(anna, chat, starts=soon(days=1).isoformat()))["id"]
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
