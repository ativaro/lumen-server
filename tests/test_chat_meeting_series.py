"""A meeting that repeats („jeden Montag um neun“, `rust/src/chat_meetings.rs`, migration 491): one row for each time, the
rule of the calendar on the row ahead, and one guest link. The next time is made as one begins. In every calendar it is a
series in the zone of the rule, and each time has its own answers, call, transcript and recording. One time or all that
are still to come are called off in the chat; a change of the series in a calendar stays that person's own.
"""
import json
import uuid
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta, timezone

import pytest

import native_worker
import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import CHATS, group, ok
from test_chat_lumen import decide, parked, person, refused, waiting
from test_chat_meeting_answers import answer, stands
from test_chat_meeting_dates import BEGUN, move, one, remind, soon, standing, tick, told, work
from test_chat_meetings import (MEETINGS, act, delivery, ended, enter, invited, livekit as livekit, meetings, report,
                                start)

pytestmark = pytest.mark.usefixtures("isolated_database")

WEEK = timedelta(days=7)
OFF = "Besprechung in „Gartenhaus“ fällt aus"
NEVER = "Besprechung in „Gartenhaus“ fällt künftig aus"


@pytest.fixture
def people():
    return person("Anna"), person("Ben"), person("Cleo")


def weekly(who, chat, begin=None, **body):
    begin = begin or soon(days=1)
    return ok(start(who, chat, **dict(starts=begin.isoformat(), repeat="weekly", timezone="UTC") | body))["id"]


def rows(series):
    with connection() as db:
        return db.execute("SELECT id::text,series::text,starts,begun,ended,rule,link,script FROM chat_meetings "
                          "WHERE series=%s ORDER BY starts,created", (series,)).fetchall()


def ahead(series):
    """The one time that is yet to begin; `None` once the series has ended."""
    found = [row for row in rows(series) if row["begun"] is None and row["ended"] is None]
    assert len(found) <= 1
    return found[0] if found else None


def passes(series, span=WEEK):
    """`span` goes by for a series: its times, its rule and the calendar series of everyone lie that much earlier."""
    def back(text):
        return (datetime.fromisoformat(text) - span).isoformat()

    def earlier(payload):
        payload = dict(payload, start=back(payload["start"]), end=back(payload["end"]))
        if "_exceptions" in payload:
            payload["_exceptions"] = {back(key): value for key, value in payload["_exceptions"].items()}
        return payload

    with connection() as db:
        for row in db.execute("SELECT id,rule FROM chat_meetings WHERE series=%s", (series,)).fetchall():
            db.execute("UPDATE chat_meetings SET starts=starts-%s,rule=%s WHERE id=%s",
                       (span, json.dumps(earlier(row["rule"])) if row["rule"] else None, row["id"]))
        for row in db.execute("SELECT id,source_key FROM notifications WHERE source_key LIKE %s",
                              (f"meeting:{series}:2%",)).fetchall():
            day = date.fromisoformat(row["source_key"].rsplit(":", 1)[1]) - timedelta(days=span.days)
            db.execute("UPDATE notifications SET source_key=%s WHERE id=%s", (f"meeting:{series}:{day}", row["id"]))
        for row in db.execute("SELECT id,payload FROM inbox_calendar_events WHERE payload->'_meeting'->>'id'=%s",
                              (series,)).fetchall():
            db.execute("UPDATE inbox_calendar_events SET payload=%s,starts_at=starts_at-%s,ends_at=ends_at-%s WHERE id=%s",
                       (json.dumps(earlier(row["payload"])), span, span, row["id"]))


def due(series):
    """The time ahead of a series has just come."""
    passes(series, ahead(series)["starts"] - datetime.now(timezone.utc) + timedelta(seconds=30))


def listed(who, chat):
    return [row for row in meetings(who).values() if row["chat"] == chat]


def days(who, meeting, first, weeks=6, zone="UTC"):
    """The days on which her calendar page shows a time of this meeting, with the start of each."""
    with connection() as db:
        found = db.execute("SELECT DISTINCT calendar_id::text AS calendar FROM inbox_calendar_events "
                           "WHERE creator_id=%s AND payload->'_meeting'->>'id'=%s", (who.id, meeting)).fetchall()
    shown = []
    for row in found:
        page = ok(who.client.get(f"/api/calendar/local/{row['calendar']}/events", params=dict(
            start=str(first), end=str(first + timedelta(weeks=weeks)), timezone=zone)))
        shown += [item["start"] for item in page["items"] if item.get("meeting", {}).get("id") == meeting]
    return sorted(shown)


def on(who, meeting, first, weeks=6):
    return [start_[:10] for start_ in days(who, meeting, first, weeks)]


def said(who, series):
    """Her Mitteilungen that a time of the series, or all of them, will not be."""
    with connection() as db:
        return db.execute("SELECT source_key,title,body,read,resolved,origin FROM notifications WHERE user_id=%s "
                          "AND source_key LIKE %s ORDER BY id", (who.id, f"meeting:{series}:%")).fetchall()


def test_every_week_is_one_card_one_series_in_each_calendar_and_one_word(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    begin = soon(days=1)
    meeting = weekly(anna, chat, begin, title="Wochenstart", timezone="Europe/Berlin")

    row, = listed(ben, chat)
    assert (row["id"], row["series"], row["repeat"], row["recurrence"]["interval"], row["zone"]) == (meeting, meeting, "weekly", 1, "Europe/Berlin")
    assert datetime.fromisoformat(row["starts"]) == begin and row["answers"]["open"] == [ben.id]
    for who in (anna, ben):
        copy = one(meeting, who)
        payload = copy["payload"]
        assert (payload["title"], payload["repeat"], payload["timezone"], payload["reminder_minutes"]) == (
            "Wochenstart", "weekly", "Europe/Berlin", 1)
        assert payload["_meeting"] == dict(chat=chat, id=meeting) and copy["starts_at"] == begin
        assert on(who, meeting, begin.date(), 3) == [str((begin + i * WEEK).date()) for i in range(3)]
        assert meetings(who)[meeting]["date"] == dict(calendar=str(copy["calendar_id"]), event=str(copy["id"]))
    assert standing(meeting, cleo) == []
    assert [one_["title"] for one_ in told(ben)] == ["Besprechung in „Gartenhaus“ angesetzt"] and told(anna) == []

    # The first time is the first of the rule from what she entered, not the entry itself.
    monday = soon(days=1)
    monday += timedelta(days=(1 - monday.weekday()) % 7)  # a Tuesday
    other = weekly(anna, chat, monday, recurrence=dict(weekdays=[0]))
    assert datetime.fromisoformat(listed(ben, chat)[-1]["starts"]) == monday + timedelta(days=6)
    assert rows(other)[0]["starts"] == monday + timedelta(days=6)
    # Every second week counts from the week of the entry, as the dialog names it: Wednesday entered, twelve days on.
    third = weekly(anna, chat, monday + timedelta(days=1), recurrence=dict(weekdays=[0], interval=2))
    assert rows(third)[0]["starts"] == monday + timedelta(days=13)

    # Nothing that has no time: no repeating call at once, no unknown kind, no rule without a time in it.
    for body in (dict(repeat="weekly"), dict(starts=soon(days=1).isoformat(), repeat="hourly"),
                 dict(starts=soon(days=1).isoformat(), repeat="weekly", timezone="Nirgendwo/Nie"),
                 dict(starts=soon(days=1).isoformat(), repeat="daily", recurrence=dict(until="2000-01-01"))):
        assert start(anna, chat, **body).status_code in (400, 422), body


def test_the_next_time_stands_as_one_begins_and_an_outage_leaves_one(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    ok(answer(ben, meeting, True))
    link = listed(anna, chat)[0]["key"]
    due(meeting)
    assert tick() == 1 and tick() == 0
    first, second = rows(meeting)
    assert first["begun"] and second["starts"] - first["starts"] == WEEK and second["link"] == first["link"]
    assert [row["title"] for row in told(ben)][-1] == BEGUN and sum(row["title"] == BEGUN for row in told(ben)) == 1
    # While it is on, the card is that of the one that began; afterwards that of the next, with all answers open.
    row, = listed(ben, chat)
    assert (row["id"], row["on"]) == (meeting, True)
    passes(meeting, timedelta(days=2))
    row, = listed(ben, chat)
    assert (row["id"], row["on"], row["answers"]["open"], row["key"]) == (second["id"], False, [ben.id], link)

    # Off for three weeks: afterwards one time is ahead, not three, and nobody is called for what passed.
    before = len(told(ben))
    passes(meeting, 4 * WEEK)
    assert tick() == 1 and tick() == 0
    assert len(rows(meeting)) == 3 and len(told(ben)) == before
    now = datetime.now(timezone.utc)
    assert now < ahead(meeting)["starts"] <= now + WEEK
    assert [row["id"] for row in listed(ben, chat)] == [ahead(meeting)["id"]]
    # What told of the time before is done with as the next begins.
    due(meeting)
    assert tick() == 1
    with connection() as db:
        old = db.execute("SELECT resolved,read FROM notifications WHERE user_id=%s AND source_key=%s",
                         (ben.id, f"meeting:{meeting}")).fetchone()
    assert old["resolved"] and old["read"]


def test_a_rule_that_ends_makes_no_time_beyond_it(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat, recurrence=dict(count=2))
    for _ in range(2):
        due(meeting)
        assert tick() == 1
    assert len(rows(meeting)) == 2 and ahead(meeting) is None


def test_a_room_that_empties_before_the_clock_was_there_keeps_the_series(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    due(meeting)
    ok(act(anna, meeting, "end"))  # its time has come, nobody has been told yet
    assert ended(meeting) and ahead(meeting)["starts"] > datetime.now(timezone.utc)


def test_nine_stays_nine_across_both_changes_of_the_clock(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    year = datetime.now(timezone.utc).year + 1
    spring = max(date(year, 3, day) for day in range(25, 32) if date(year, 3, day).weekday() == 6) - timedelta(days=6)
    autumn = max(date(year, 10, day) for day in range(25, 32) if date(year, 10, day).weekday() == 6) - timedelta(days=6)
    meeting = weekly(anna, chat, datetime.fromisoformat(f"{spring}T09:00:00+01:00"), timezone="Europe/Berlin")
    assert days(ben, meeting, spring, 2, "Europe/Berlin") == [f"{spring}T09:00:00+01:00", f"{spring + WEEK}T09:00:00+02:00"]
    assert days(ben, meeting, autumn, 2, "Europe/Berlin") == [f"{autumn}T09:00:00+02:00", f"{autumn + WEEK}T09:00:00+01:00"]
    # Somebody elsewhere sees the same instant.
    assert days(ben, meeting, spring, 1, "America/New_York")[0].endswith("09:00:00+01:00")


def test_one_guest_link_for_every_time(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    key = listed(anna, chat)[0]["key"]
    assert ok(invited(key))["starts"]
    assert ok(enter(key))["meeting"] == meeting
    due(meeting)
    assert tick() == 1
    passes(meeting, timedelta(days=2))
    second = ahead(meeting)["id"]
    assert listed(anna, chat)[0]["key"] == key
    assert ok(enter(key))["meeting"] == second

    fresh = ok(act(anna, second, "link"))["key"]
    assert invited(key).status_code == 404 and ok(enter(fresh))["meeting"] == second
    due(meeting)
    assert tick() == 1
    assert listed(anna, chat)[0]["key"] == fresh and ok(invited(fresh))
    passes(meeting, timedelta(days=2))
    ok(act(anna, ahead(meeting)["id"], "end", scope="all"))
    assert invited(fresh).status_code == 404


def test_one_time_is_called_off_and_the_series_goes_on(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    begin = soon(days=1)
    meeting = weekly(anna, chat, begin)
    stand = rows(meeting)

    # What „Für alle beenden“ sends calls nothing off before its time: only the room closes, with whoever is in it.
    livekit.answers = {"ListParticipants": dict(participants=[dict(identity=anna.id)])}
    for body in ({}, None):
        answer_ = anna.client.post(f"{MEETINGS}/{meeting}/end", **({} if body is None else dict(json=body)))
        assert answer_.status_code == 200, answer_.text
        assert answer_.json()["stays"] is True  # the page says that the room closed, not that the meeting is over
    assert rows(meeting) == stand and len(standing(meeting)) == 3 and on(ben, meeting, begin.date(), 2)[0] == str(begin.date())
    assert [name for name, *_ in livekit.calls].count("DeleteRoom") == 2
    # Only who set it or manages the group calls off.
    assert act(ben, meeting, "end", scope="once").status_code == 403

    ok(act(anna, meeting, "end", scope="once"))
    assert ended(meeting) and ahead(meeting)["starts"] == begin + WEEK
    for who in (anna, ben, cleo):
        assert on(who, meeting, begin.date(), 3) == [str((begin + i * WEEK).date()) for i in (1, 2)]
    word, = said(ben, meeting)
    assert (word["title"], word["resolved"], word["origin"]["skipped"], word["origin"]["id"]) == (
        OFF, False, str(begin.date()), chat)
    assert word["body"].startswith("Am ")
    assert said(anna, meeting) == []

    # A later time, by its day: the one ahead stays, and each day has its own word.
    second = ahead(meeting)["id"]
    later = (begin + 3 * WEEK).date()
    ok(act(anna, second, "end", scope="once", day=str(later)))
    assert ahead(meeting)["id"] == second
    assert on(ben, meeting, begin.date(), 4) == [str((begin + i * WEEK).date()) for i in (1, 2)]
    assert [row["origin"]["skipped"] for row in said(ben, meeting) if not row["resolved"]] == [str(begin.date()), str(later)]

    # A day without a time, one that passed and one already called off are refused, and nothing happens.
    for day in (later + timedelta(days=1), date.today() - timedelta(days=30), later):
        assert act(anna, second, "end", scope="once", day=str(day)).status_code == 400, day
    # As the next begins, the word about an earlier day is done with and the one about a later day stays.
    passes(meeting, 2 * WEEK)
    assert tick() == 1
    assert [row["resolved"] for row in said(ben, meeting)] == [True, False]


def test_all_still_to_come_are_called_off_and_the_one_on_stays(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    due(meeting)
    assert tick() == 1
    first = (datetime.now(timezone.utc) - timedelta(seconds=30)).date()
    second = ahead(meeting)["id"]
    ok(act(anna, meeting, "end", scope="all"))  # from the card of the one that is on
    assert not ended(meeting) and ended(second) and ahead(meeting) is None
    for who in (anna, ben):
        assert on(who, meeting, first - timedelta(days=1), 4) == [str(first)]
    word = said(ben, meeting)[-1]
    assert (word["title"], word["resolved"]) == (NEVER, False)
    # Its room empties and ends it: nothing new is made of it.
    with connection() as db:
        db.execute("INSERT INTO meeting_lines(chat_id,meeting_id,speaker,said,words) VALUES(%s,%s,'Anna',now(),'Hallo')",
                   (chat, meeting))
    assert report(meeting).status_code == 200
    assert ended(meeting) and len(rows(meeting)) == 2 and listed(ben, chat) == []


def test_all_called_off_before_the_first_leaves_no_termin(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    ok(act(anna, meeting, "end", scope="all"))
    assert ended(meeting) and ahead(meeting) is None and standing(meeting) == []


def test_who_is_not_coming_loses_that_day_alone_and_no_foreign_calendar_is_touched(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben, cleo)
    begin = soon(days=1)
    meeting = weekly(anna, chat, begin)
    anna_copy = one(meeting, anna)
    # Ben may write in Anna's calendar: what he sees of hers is not his.
    with connection() as db:
        db.execute("INSERT INTO inbox_calendar_members(id,calendar_id,recipient_id,role,state) VALUES(%s,%s,%s,'editor','accepted')",
                   (uuid.uuid4(), anna_copy["calendar_id"], ben.id))
    every = [str((begin + i * WEEK).date()) for i in range(3)]

    ok(answer(ben, meeting, False))
    assert on(ben, meeting, begin.date(), 3) == every[1:]
    assert own_days(ben, meeting) == every[1:] and own_days(anna, meeting) == every
    assert meetings(ben)[meeting]["date"] is None and meetings(anna)[meeting]["date"]
    ok(answer(ben, meeting, False))
    ok(answer(ben, meeting, True))
    assert own_days(ben, meeting) == every and meetings(ben)[meeting]["date"]
    assert len(own_copies(ben, meeting)) == 1

    # The whole series taken out of his calendar stays out; „Ich komme“ puts that one day there.
    copy, = own_copies(ben, meeting)
    ok(ben.client.delete(f"/api/calendar/local/{copy['calendar_id']}/events/{copy['id']}", params=dict(revision=copy["revision"])))
    ok(answer(ben, meeting, False))
    ok(answer(ben, meeting, True))
    assert own_days(ben, meeting) == every[:1] and meetings(ben)[meeting]["date"]
    ok(answer(ben, meeting, False))
    assert own_days(ben, meeting) == []

    # Out of the chat, nothing of the series is left ahead for him; hers stays as it is.
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert own_days(ben, meeting) == [] and own_days(anna, meeting) == every


def test_coming_after_she_cut_her_series_short_puts_that_time_there(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    begin = soon(days=1)
    meeting = weekly(anna, chat, begin)
    copy, = own_copies(ben, meeting)
    # „Diesen und folgende löschen“ in her calendar, from the second time on: the series stays, without that time.
    second = days(ben, meeting, begin.date())[1]
    ok(ben.client.patch(f"/api/calendar/local/{copy['calendar_id']}/events/{copy['id']}/occurrence", json=dict(
        operation_id=str(uuid.uuid4()), revision=copy["revision"], scope="following", occurrence=second, action="cancel")))
    due(meeting)
    assert tick() == 1
    passes(meeting, timedelta(days=4))  # the second time is now the one that counts
    later = ahead(meeting)
    assert [row["starts_at"] for row in own_copies(ben, meeting)] != [later["starts"]]
    ok(answer(ben, later["id"], True))
    assert later["starts"] in [row["starts_at"] for row in own_copies(ben, meeting)], own_copies(ben, meeting)
    assert meetings(ben)[later["id"]]["date"]
    ok(answer(ben, later["id"], True))
    assert len(own_copies(ben, meeting)) == 2


def own_copies(who, meeting):
    return [row for row in standing(meeting) if str(row["creator_id"]) == who.id]


def own_days(who, meeting, weeks=2):
    """The days still ahead on which a Termin of her own of this meeting takes place, as the calendar page lists them."""
    first = datetime.now(timezone.utc).date()
    shown = []
    for row in own_copies(who, meeting):
        page = ok(who.client.get(f"/api/calendar/local/{row['calendar_id']}/events",
                                 params=dict(start=str(first), end=str(first + timedelta(weeks=weeks, days=2)))))
        shown += [item["start"][:10] for item in page["items"] if item["id"] == str(row["id"])]
    return sorted(shown)


def test_who_comes_later_gets_the_times_from_the_next_on_and_who_goes_loses_them(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    begin = soon(days=1)
    meeting = weekly(anna, chat, begin, recurrence=dict(count=5))
    once = ok(start(anna, chat, starts=soon(days=2).isoformat()))["id"]
    due(meeting)
    assert tick() == 1
    passes(meeting, timedelta(hours=1))
    every = sorted(set(on(anna, meeting, begin.date() - WEEK, 8)))[1:]
    assert len(every) == 4

    def add():
        ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))

    add()
    assert own_days(cleo, meeting, 4) == every
    assert [str(row["creator_id"]) for row in standing(once)].count(cleo.id) == 1
    ok(anna.client.delete(f"{CHATS}/{chat}/members/{cleo.id}"))
    assert own_days(cleo, meeting, 4) == [] and [str(row["creator_id"]) for row in standing(once)].count(cleo.id) == 0
    add()
    assert own_days(cleo, meeting, 4) == every and [str(row["creator_id"]) for row in standing(once)].count(cleo.id) == 1
    # What had happened stays with who goes later.
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert len(on(ben, meeting, begin.date() - WEEK, 8)) == 1


def test_a_reminder_on_the_phone_leaves_one_word_from_the_second_week_on(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    delivery(ben, message="immediate")
    remind(ben)
    meeting = weekly(anna, chat)

    def week():
        due(meeting)
        work(ben)  # his reminder is due a minute before: the time has just come
        assert tick() == 1
        found = [(row["title"], row["origin"].get("item_id")) for row in told(ben) if not row["resolved"]]
        passes(meeting, timedelta(hours=1))
        return found

    week()
    assert len(week()) == 1
    # After he split his series, the reminder of the later half still counts as the meeting's.
    copy, = own_copies(ben, meeting)
    first = datetime.now(timezone.utc).date()
    at = days(ben, meeting, first)[0]
    change = dict(id=str(uuid.uuid4()), title="Mein Montag", start=at,
                  end=(datetime.fromisoformat(at) + timedelta(minutes=30)).isoformat(), timezone="UTC", repeat="weekly",
                  reminder_minutes=1)
    ok(ben.client.patch(f"/api/calendar/local/{copy['calendar_id']}/events/{copy['id']}/occurrence", json=dict(
        operation_id=str(uuid.uuid4()), revision=copy["revision"], scope="following", occurrence=at, event=change)))
    last = week()
    assert len(last) == 1, last


def test_a_series_nobody_can_call_off_ends(livekit, people):
    anna, ben, cleo = people
    pair = ok(anna.client.post(CHATS, json=dict(person=ben.id)))["id"]
    meeting = weekly(anna, pair)
    chat = group(anna, ben, cleo)
    ok(anna.client.post(f"{CHATS}/{chat}/members/{ben.id}/admin"))
    held = weekly(anna, chat)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (anna.id,))
    for series in (meeting, held):
        due(series)
    assert tick() == 2
    assert ahead(meeting) is None and ahead(held)
    began = rows(meeting)[0]["starts"].astimezone(timezone.utc).date()
    assert own_days(ben, meeting) == [str(began)]  # what has begun stays, nothing after it
    word, = said(ben, meeting)  # nobody left to name: the word comes all the same
    assert word["title"] == "Deine Besprechung fällt künftig aus"
    assert from_when(word) > datetime.now() + timedelta(days=5)  # the time it is about, not the clock's step
    assert len(own_days(ben, held)) > 1


def test_a_change_of_the_series_in_her_calendar_stays_hers(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    begin = soon(days=1)
    meeting = weekly(anna, chat, begin)
    stand = rows(meeting)
    copy = one(meeting, anna)
    assert "can_move_meeting" not in days_items(anna, copy, begin.date())[0]
    # Turned into one appointment and then moved: still hers alone.
    once = move(anna, copy, begin + timedelta(hours=2), repeat="none")
    assert not once.get("meeting_moved")
    again = move(anna, one(meeting, anna), begin + timedelta(hours=4))
    assert not again.get("meeting_moved") and rows(meeting) == stand
    assert one(meeting, ben)["starts_at"] == begin


def days_items(who, copy, first):
    page = ok(who.client.get(f"/api/calendar/local/{copy['calendar_id']}/events",
                             params=dict(start=str(first), end=str(first + WEEK * 2))))
    return [item for item in page["items"] if item["id"] == str(copy["id"])]


def test_each_time_has_its_own_answers_and_transcript(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    ok(answer(ben, meeting, False))
    with connection() as db:  # her transcript, without the speech recognition a test has not
        db.execute("UPDATE chat_meetings SET script=true WHERE id=%s", (meeting,))
    due(meeting)
    assert tick() == 1
    second = ahead(meeting)
    assert not second["script"]
    passes(meeting, timedelta(days=2))
    assert stands(ben, second["id"])[2] == {ben.id}
    assert invited(listed(anna, chat)[0]["key"]).json()["script"] is False


def test_the_new_member_and_the_page_of_an_old_app_see_a_meeting_like_any_other(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    once = ok(start(anna, chat, starts=soon(days=2).isoformat()))["id"]
    meeting = weekly(anna, chat)
    one_off, repeating = meetings(ben)[once], meetings(ben)[meeting]
    assert set(repeating) == set(one_off) and (one_off["series"], one_off["repeat"]) == (None, None)
    # Starting now leads into nothing that is still to come.
    assert ok(start(ben, chat))["id"] not in (once, meeting)


def test_the_id_of_a_row_of_nobody_is_gone(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    assert act(anna, str(uuid.uuid4()), "end", scope="all").status_code == 404
    assert act(anna, meeting, "end", scope="some").status_code in (400, 422)
    assert ahead(meeting)


def test_lumen_sets_and_calls_off_only_with_her_yes(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    begin = datetime(datetime.now().year + 1, 3, 5, 10, 0, tzinfo=timezone.utc)

    def put(who, **meeting):
        task = running_task(who.account, tools_enabled=True)
        asked = tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, meeting=meeting))
        parked(task)
        row, = waiting(who, task)
        return asked, task, row

    def shown(row):
        return {line["label"]: line["text"] for line in row["lines"]}

    asked, task, row = put(anna, title="Wochenstart", starts=begin.isoformat(), repeat="weekly", recurrence=dict(interval=2))
    assert asked["set"] is False and listed(anna, chat) == []
    assert shown(row)["Wiederholung"] == "alle 2 Wochen (UTC)" and shown(row)["Beginn"].startswith(f"05.03.{begin.year}")
    ok(decide(anna, task, row["id"], True))
    meeting, = [one_["id"] for one_ in listed(anna, chat)]
    assert (listed(anna, chat)[0]["repeat"], listed(anna, chat)[0]["recurrence"]["interval"]) == ("weekly", 2)
    found, = tool_dispatch.invoke(running_task(ben.account, tools_enabled=True), "lumen_chat_read", dict(chat=chat))["meetings"]
    assert (found["id"], found["repeat"]) == (meeting, "weekly")

    # Ben neither set it nor manages the group; a day without a time is refused and nobody is asked.
    for who, wanted in ((ben, dict(id=meeting, cancel="all")), (anna, dict(id=meeting, cancel=str((begin + WEEK).date()))),
                        (anna, dict(id=meeting, cancel="morgen")), (anna, dict(id=meeting, cancel="all", title="x"))):
        assert refused(running_task(who.account, tools_enabled=True), "lumen_chat_write", dict(chat=chat, meeting=wanted)), wanted

    day = (begin + 2 * WEEK).date()
    asked, task, row = put(anna, id=meeting, cancel=str(day))
    assert asked["cancelled"] is False and said(ben, meeting) == []
    assert shown(row)["Fällt aus"].startswith(f"{day:%d.%m.%Y}")
    ok(decide(anna, task, row["id"], True))
    assert [one_["origin"]["skipped"] for one_ in said(ben, meeting)] == [str(day)]
    assert str(day) not in on(ben, meeting, begin.date(), 5) and ahead(meeting)["id"] == meeting

    asked, task, row = put(anna, id=meeting, cancel="all")
    assert shown(row)["Fällt aus"] == "Alle künftigen" and ahead(meeting)
    ok(decide(anna, task, row["id"], True))
    assert ahead(meeting) is None and standing(meeting) == []


def test_all_called_off_as_the_clock_comes_leaves_no_next_time(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    due(meeting)
    with ThreadPoolExecutor(2) as pool:
        clock = pool.submit(tick)
        off = pool.submit(act, anna, meeting, "end", scope="all")
        clock.result()
        ok(off.result())
    assert ahead(meeting) is None and tick() == 0


def test_lumen_calls_off_a_meeting_held_once_with_her_yes(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = ok(start(anna, chat, starts=soon(days=2).isoformat()))["id"]
    task = running_task(anna.account, tools_enabled=True)
    asked = tool_dispatch.invoke(task, "lumen_chat_write", dict(chat=chat, meeting=dict(id=meeting, cancel="all")))
    parked(task)
    row, = waiting(anna, task)
    assert asked["cancelled"] is False and not ended(meeting) and standing(meeting)
    ok(decide(anna, task, row["id"], True))
    assert ended(meeting) and standing(meeting) == []



def test_who_starts_late_is_still_in_todays_time(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    key = listed(anna, chat)[0]["key"]
    due(meeting)
    assert tick() == 1
    passes(meeting, timedelta(minutes=31))  # nobody has come yet, and the 30 minutes are over
    row, = listed(ben, chat)
    assert (row["id"], row["on"]) == (meeting, False)
    assert ok(enter(key))["meeting"] == meeting
    read = tool_dispatch.invoke(running_task(ben.account, tools_enabled=True), "lumen_chat_read", dict(chat=chat))
    assert [one_["id"] for one_ in read["meetings"]] == [meeting]
    # A day after its time it has fallen away, and the next one counts.
    passes(meeting, timedelta(days=1))
    assert [row["id"] for row in listed(ben, chat)] == [ahead(meeting)["id"]]

    # Of a daily one the next counts from halfway on.
    other = group(anna, ben)
    daily = weekly(anna, other, repeat="daily")
    due(daily)
    assert tick() == 1
    passes(daily, timedelta(hours=11))
    assert [row["id"] for row in listed(ben, other)] == [daily]
    passes(daily, timedelta(hours=2))
    assert [row["id"] for row in listed(ben, other)] == [ahead(daily)["id"]]


def from_when(word):
    """The time from which the word about a series says it will not be, as written in her zone."""
    return datetime.strptime(word["body"], "Ab %d.%m.%Y um %H:%M findet sie nicht mehr statt.")


def test_all_called_off_twice_is_told_once_and_names_the_next_time(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    due(meeting)
    assert tick() == 1
    ok(act(anna, meeting, "end", scope="all"))  # while this one is on
    word = said(ben, meeting)[-1]
    # It names the first time that will not be, not the moment of calling off: this one still goes on.
    assert from_when(word) > datetime.now() + timedelta(days=5)
    with connection() as db:
        db.execute("UPDATE notifications SET read=true WHERE user_id=%s AND source_key LIKE %s",
                   (ben.id, f"meeting:{meeting}:%"))
    ok(act(anna, meeting, "end", scope="all"))  # a second person who manages, or the last time of a series that ends
    assert [row["read"] for row in said(ben, meeting)] == [True]


def test_reading_the_list_holds_no_termin(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    with ThreadPoolExecutor(1) as pool:
        with connection() as db:  # somebody is writing his Termin
            db.execute("SELECT id FROM inbox_calendar_events WHERE creator_id=%s AND payload->'_meeting'->>'id'=%s FOR UPDATE",
                       (ben.id, meeting))
            done, _ = wait([pool.submit(meetings, ben)], timeout=10)
        # The app gives up on a locked row after two seconds: the answer counts, not only that it came.
        assert done and done.pop().result()[meeting]["date"]


def test_her_termine_are_found_through_the_index_under_row_security(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    with connection(ben.id) as db:  # as the program asks: with her rights, where an expression index is of no use
        db.execute("SET LOCAL enable_seqscan=off")
        plan = db.execute("EXPLAIN SELECT id FROM inbox_calendar_events WHERE creator_id=lumen_uid() "
                          f"AND payload->'_meeting'->>'id'='{uuid.UUID(meeting)}'").fetchall()
    text = "\n".join(row["QUERY PLAN"] for row in plan)
    assert "inbox_calendar_events_meeting" in text and "Index Cond: (creator_id" in text, text


def test_lumen_calls_off_no_time_that_has_begun(livekit, people):
    anna, ben, _ = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat, soon(seconds=30))
    day = str(ahead(meeting)["starts"].astimezone(timezone.utc).date())
    wanted = dict(chat=chat, meeting=dict(id=meeting, cancel=day))
    task = running_task(anna.account, tools_enabled=True)
    tool_dispatch.invoke(task, "lumen_chat_write", wanted)
    parked(task)
    row, = waiting(anna, task)
    due(meeting)  # she allows it only once this time is on
    answer_ = decide(anna, task, row["id"], True)
    assert answer_.status_code != 200 and "begonnen" in answer_.text, answer_.text
    assert not ended(meeting)
    assert tick() == 1
    assert "begonnen" in refused(running_task(anna.account, tools_enabled=True), "lumen_chat_write", wanted)
    assert not ended(meeting)


def test_who_comes_or_goes_as_a_time_begins(livekit, people):
    anna, ben, cleo = people
    chat = group(anna, ben)
    meeting = weekly(anna, chat)
    due(meeting)  # its time has come, the clock has not been there yet
    today = str(ahead(meeting)["starts"].astimezone(timezone.utc).date())

    def later(who):
        return [day for day in own_days(who, meeting) if day > today]

    ok(anna.client.post(f"{CHATS}/{chat}/members", json=dict(people=[cleo.id])))
    ok(ben.client.delete(f"{CHATS}/{chat}/members/{ben.id}"))
    assert later(anna) and later(cleo) == later(anna) and later(ben) == []

    # After a server that was off, who comes gets what is still to come, not what has passed.
    other = group(anna, ben)
    missed = weekly(anna, other)
    passes(missed, 3 * WEEK)
    ok(anna.client.post(f"{CHATS}/{other}/members", json=dict(people=[cleo.id])))
    first = datetime.now(timezone.utc).date()
    shown = on(cleo, missed, first - 4 * WEEK, 8)
    assert shown and min(shown) > str(first), shown


def test_a_time_long_over_is_not_called_off_again(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    due(meeting)
    assert tick() == 1  # nobody ended it
    passes(meeting, timedelta(days=3))
    day = str(rows(meeting)[0]["starts"].astimezone(timezone.utc).date())
    second = ahead(meeting)["id"]
    assert act(anna, second, "end", scope="once", day=day).status_code == 400
    assert not ended(meeting) and said(ben, meeting) == []


def test_an_old_page_is_told_that_it_cannot_call_off_a_series(livekit, people):
    anna, ben, _ = people
    meeting = weekly(anna, group(anna, ben))
    stand = rows(meeting)
    # Its „Absagen“ says nothing of the series, and nobody is in the room: there is nothing this could do.
    answer_ = anna.client.post(f"{MEETINGS}/{meeting}/end", json={})
    assert answer_.status_code == 409 and "wiederholt sich" in answer_.json()["detail"], answer_.text
    assert rows(meeting) == stand and "DeleteRoom" not in [name for name, *_ in livekit.calls]
