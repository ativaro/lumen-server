"""An appointment goes the way of every other change (`rust/src/acts.rs`): made at once where she watches and nothing of
others is involved, else a card she answers, rehearsed before and, in Lumen's own calendar, taken back again."""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.types.json import Jsonb

import native_worker
import tool_dispatch
from accounts import no_quiet
from database import connection
from native_worker import running_task
from test_calendar import dav_server as dav_server  # noqa: F401
from test_chat import group, ok
from test_chat_devices import phone_of, rights
from test_chat_lumen import person, people  # noqa: F401  (fixture)
from test_chat_meeting_dates import dates, standing
from test_chat_meetings import livekit as livekit, start  # noqa: F401
from test_held_changes import decide, ended, notes, others_words_read, steps
from test_rust_calendar_remote import calendar_account as calendar_account  # noqa: F401
from test_woken_after_allowed import turns as turns_of

NEW = "lumen_inbox_calendar_propose"
EDIT = "lumen_inbox_calendar_edit"
CONNECTED = "lumen_calendar_propose"
SPAN = dict(start="2026-10-01", end="2026-12-01")


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def calendar(who, title="Verein"):
    return ok(who.client.post("/api/calendar/local", json=dict(id=str(uuid4()), title=title)))["id"]


def made(who, identity, **fields):
    body = dict(id=str(uuid4()), title="Training", start="2026-10-20T18:00:00+02:00", end="2026-10-20T19:00:00+02:00",
                timezone="Europe/Zurich", description="Halle aufschliessen", location="Sporthalle") | fields
    ok(who.client.post(f"/api/calendar/local/{identity}/events", json=body))
    return body


def weekly(who, identity):
    return made(who, identity, repeat="weekly", recurrence=dict(count=4))


def listed(who, identity):
    return ok(who.client.get(f"/api/calendar/local/{identity}/events", params=SPAN))["items"]


def shown(who, identity):
    """What her calendar says, without the counter that every write moves on."""
    keys = ("id", "title", "start", "end", "description", "location", "repeat", "recurrence", "timezone", "occurrence_key")
    return [{key: row.get(key) for key in keys} for row in listed(who, identity)]


def new(identity, **fields):
    return dict(calendar_id=identity, title="Zahnarzt", start="2026-10-22T09:00:00+02:00",
                end="2026-10-22T10:00:00+02:00", **fields)


def edit(identity, event, fields=None, **change):
    return dict(calendar_id=identity, change=dict(
        event=dict(id=str(event["id"]), revision=event.get("revision", 1), **(fields or {})), **change))


def call(task, name, arguments):
    return tool_dispatch.invoke(task, name, arguments)


def cards(who):
    return ok(who.client.get("/api/acts"))


def proposals(who):
    return ok(who.client.get("/api/calendar/proposals"))


def held(who, task, name, arguments):
    answer = call(task, name, arguments)
    assert answer["done"] is False, answer
    return steps(who, task)[-1]


def test_an_unwatched_run_leaves_one_card_and_the_calendar_empty(people):
    anna = people[0]
    identity = calendar(anna)
    task = running_task(anna.account, watched=False)
    step = held(anna, task, NEW, new(identity))
    assert (step["area"], step["state"], step["step"]["tool"]) == ("calendar", "proposed", NEW)
    assert [row["id"] for row in cards(anna)] == [step["id"]]
    assert listed(anna, identity) == [] and proposals(anna) == []
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM notifications WHERE user_id=%s AND source_key=%s",
                          (anna.id, f"act:{step['id']}")).fetchone()["n"] == 1


def test_watched_with_nothing_of_others_it_is_there_at_once(people):
    anna = people[0]
    identity = calendar(anna)
    task = running_task(anna.account)
    one = call(task, NEW, new(identity))
    series = call(task, NEW, new(identity, repeat="weekly", recurrence=dict(count=3)))
    assert one["id"] != series["id"] and one["link"].endswith(f"&event={one['id']}")
    assert [row["title"] for row in listed(anna, identity)] == ["Zahnarzt"] * 4
    assert cards(anna) == [] and proposals(anna) == []


def test_after_others_words_it_waits_and_her_yes_puts_it_in(people):
    anna, ben, _ = people
    identity = calendar(anna)
    task = others_words_read(anna, ben)
    step = held(anna, task, NEW, new(identity))
    assert listed(anna, identity) == []
    ended(task)
    assert decide(anna, step)["state"] == "done"
    assert [row["title"] for row in listed(anna, identity)] == ["Zahnarzt"]


def test_a_calendar_she_may_only_read_gets_no_card(people):
    anna, ben, _ = people
    identity = calendar(anna)
    grant = ok(anna.client.post(f"/api/calendar/local/{identity}/shares",
                                json=dict(email=ben.account["email"], role="reader", revision=1)))
    ok(ben.client.post(f"/api/calendar/local/{identity}/membership", json=dict(grant_id=grant["id"], action="accept")))
    task = running_task(ben.account, watched=False)
    with pytest.raises(HTTPException) as refused:
        call(task, NEW, new(identity))
    assert refused.value.status_code == 403, refused.value.detail
    assert cards(ben) == [] and listed(anna, identity) == []


def changes(who, identity):
    """Every kind of change, each with the calls that make it on a calendar that holds a single time and a series."""
    single = made(who, identity, title="Probe", start="2026-10-21T18:00:00+02:00", end="2026-10-21T19:00:00+02:00")
    series = weekly(who, identity)
    second = [row for row in listed(who, identity) if row["id"] == series["id"]][1]
    one = dict(occurrence=second["occurrence_key"])
    return dict(
        new=(NEW, new(identity)),
        changed=(EDIT, edit(identity, single, dict(title="Hauptprobe", location="Saal"))),
        cancelled=(EDIT, edit(identity, single, cancel=True)),
        series=(EDIT, edit(identity, series, dict(title="Lauftraining"), whole_series=True)),
        moved_day=(EDIT, edit(identity, second, dict(start="2026-10-27T19:00:00+01:00", end="2026-10-27T20:00:00+01:00"), **one)),
        cancelled_day=(EDIT, edit(identity, second, cancel=True, **one)),
    )


@pytest.mark.parametrize("kind", ["new", "changed", "cancelled", "series", "moved_day", "cancelled_day"])
def test_each_change_is_taken_back_to_what_was(people, kind):
    anna = people[0]
    identity = calendar(anna)
    name, arguments = changes(anna, identity)[kind]
    before = shown(anna, identity)
    task = running_task(anna.account, watched=False)
    step = held(anna, task, name, arguments)
    assert shown(anna, identity) == before
    ended(task)
    done = decide(anna, step)
    assert done["state"] == "done", done
    assert shown(anna, identity) != before
    assert ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert shown(anna, identity) == before


def test_two_days_of_one_series_on_one_card_are_both_taken_back(people):
    anna = people[0]
    identity = calendar(anna)
    weekly(anna, identity)
    rows = listed(anna, identity)
    before = shown(anna, identity)
    task = running_task(anna.account, watched=False)
    waiting = [
        held(anna, task, EDIT, edit(identity, rows[1], dict(title="Turnier"), occurrence=rows[1]["occurrence_key"])),
        held(anna, task, EDIT, edit(identity, rows[2], cancel=True, occurrence=rows[2]["occurrence_key"])),
    ]
    ended(task)
    assert [decide(anna, step)["state"] for step in waiting] == ["done", "done"]
    assert [row["title"] for row in listed(anna, identity)] == ["Training", "Turnier", "Training"]
    for step in reversed(waiting):
        assert ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert shown(anna, identity) == before


def test_cards_on_other_times_of_one_series_do_not_stop_each_other(people):
    """The revision counts the whole series; her yes counts the one time she was shown."""
    anna = people[0]
    identity = calendar(anna)
    series = weekly(anna, identity)
    rows = listed(anna, identity)
    runs = [running_task(anna.account, watched=False) for _ in range(3)]
    waiting = [
        held(anna, run, EDIT, edit(identity, row, fields, occurrence=row["occurrence_key"], **more))
        for run, row, fields, more in (
            (runs[0], rows[1], None, dict(cancel=True)),
            (runs[1], rows[2], dict(title="Turnier"), {}),
            (runs[2], rows[3], dict(title="Pokal"), {}),
        )
    ]
    for run in runs:
        ended(run)
    # She changes that third time herself meanwhile.
    hand = dict(id=series["id"], revision=1, title="Selbst", start=rows[3]["start"], end=rows[3]["end"],
                timezone="Europe/Zurich")
    ok(anna.client.patch(f"/api/calendar/local/{identity}/events/{series['id']}/occurrence", json=dict(
        operation_id=str(uuid4()), revision=1, scope="one", occurrence=rows[3]["occurrence_key"], event=hand)))
    assert [decide(anna, step)["state"] for step in waiting] == ["done", "done", "failed"]
    assert [row["title"] for row in listed(anna, identity)] == ["Training", "Turnier", "Selbst"]
    # Taking the first back would undo the second with it.
    assert anna.client.post(f"/api/acts/{waiting[0]['id']}/undo", json={}).status_code == 409
    assert ok(anna.client.post(f"/api/acts/{waiting[1]['id']}/undo", json={}))["state"] == "undone"
    assert [row["title"] for row in listed(anna, identity)] == ["Training", "Training", "Selbst"]


def test_a_change_made_in_between_stops_the_way_back(people):
    anna = people[0]
    identity = calendar(anna)
    event = made(anna, identity)
    task = running_task(anna.account, watched=False)
    step = held(anna, task, EDIT, edit(identity, event, dict(title="Hauptprobe")))
    ended(task)
    assert decide(anna, step)["state"] == "done"
    ok(anna.client.put(f"/api/calendar/local/{identity}/events/{event['id']}",
                       json=event | dict(revision=2, title="Von Hand")))
    assert anna.client.post(f"/api/acts/{step['id']}/undo", json={}).status_code == 409
    assert [row["title"] for row in listed(anna, identity)] == ["Von Hand"]


def test_her_card_names_the_appointment_and_no_ids(people):
    anna = people[0]
    identity = calendar(anna)
    event = weekly(anna, identity)
    second = listed(anna, identity)[1]
    task = running_task(anna.account, watched=False)
    held(anna, task, NEW, new(identity))
    held(anna, task, EDIT, edit(identity, second, dict(title="Turnier"), occurrence=second["occurrence_key"]))
    # A second series: one change of an appointment waits at a time.
    held(anna, task, EDIT, edit(identity, weekly(anna, identity), cancel=True, whole_series=True))
    added, one, off = [row["names"]["appointment"] for row in reversed(cards(anna))]
    assert (added["calendar"], added["shared"], added["before"], added["after"]["title"]) == ("Verein", False, None, "Zahnarzt")
    assert (one["one"], one["before"]["title"], one["after"]["title"]) == (True, "Training", "Turnier")
    assert one["before"]["start"] == second["start"]
    # One time has no rule of its own: nothing of the series' repeating changes, on neither side.
    assert [side.get("repeat", "none") for side in (one["before"], one["after"])] == ["none", "none"], one
    assert (off["series"], off["after"], off["moves"]) == (True, None, False)
    written = json.dumps([added, one, off])
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", written), written


def meeting_of(anna, ben):
    meeting = ok(start(anna, group(anna, ben), title="Planung", starts="2030-03-05T10:00:00+01:00"))["id"]
    mine, = standing(meeting, anna)
    return meeting, mine


def begins(meeting):
    return sorted({row["starts_at"].isoformat() for row in dates(meeting)})


LATER = dict(start="2030-03-05T14:00:00+01:00", end="2030-03-05T15:00:00+01:00")


@pytest.mark.parametrize("on", ["browser", "phone"])
def test_moving_her_meeting_waits_even_while_she_watches(livekit, on):
    if on == "phone":
        hers, anna, _ = phone_of("Anna")
    else:
        anna = hers = person("Anna")
    ben = person("Ben")
    meeting, mine = meeting_of(anna, ben)
    was = begins(meeting)
    task = running_task(anna.account)
    step = held(anna, task, EDIT, edit(str(mine["calendar_id"]), mine, LATER))
    assert step["names"]["appointment"]["moves"] is True and begins(meeting) == was
    assert "Andere bekommen das mit. Darum erst mit deiner Erlaubnis." in step["why"]
    ended(task)
    assert decide(hers, step)["state"] == "done"
    assert len(standing(meeting)) == 2 and begins(meeting) != was and len(begins(meeting)) == 1
    with connection() as db:
        assert db.execute("SELECT starts FROM chat_meetings WHERE id=%s", (meeting,)).fetchone()["starts"].isoformat() == begins(meeting)[0]
    assert ok(hers.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert begins(meeting) == was


@pytest.mark.parametrize("marked", [True, False])
def test_a_run_takes_a_moved_meeting_back_only_with_her_yes(livekit, marked):
    """Taking it back moves the meeting again, for everybody in its chat: the card says so, also in a run she watches."""
    anna, ben = person("Anna"), person("Ben")
    meeting, mine = meeting_of(anna, ben)
    was = begins(meeting)
    task = running_task(anna.account)
    move = held(anna, task, EDIT, edit(str(mine["calendar_id"]), mine, LATER))
    ended(task)
    assert decide(anna, move)["state"] == "done"
    if not marked:
        # A step without the mark: what its way back kept says that the meeting moved along.
        with connection() as db:
            db.execute("UPDATE acts SET step=step-'others' WHERE id=%s", (move["id"],))
    moved = begins(meeting)
    second = running_task(anna.account)
    answer = call(second, "lumen_code_control", dict(action="undo", step=move["id"]))
    assert answer.get("done") is False, answer
    back, = steps(anna, second)
    assert begins(meeting) == moved
    assert back["why"] == ["Andere bekommen das mit. Darum erst mit deiner Erlaubnis."]
    card = back["names"]["appointment"]
    at = datetime.fromisoformat
    assert card["moves"] is True and card["meeting"] is True, card
    assert (at(card["before"]["start"]), at(card["after"]["start"])) == (at(moved[0]), at(was[0])), card
    ended(second)
    assert decide(anna, back)["state"] == "done"
    assert len(standing(meeting)) == 2 and begins(meeting) == was
    assert [row["state"] for row in steps(anna, task)] == ["undone"]
    # What reaches nobody else is taken back at once: a new title leaves the meeting where it is.
    quiet = running_task(anna.account, watched=False)
    mine, = standing(meeting, anna)
    renamed = held(anna, quiet, EDIT, edit(str(mine["calendar_id"]), mine, dict(title="Anders")))
    ended(quiet)
    assert decide(anna, renamed)["state"] == "done"
    third = running_task(anna.account)
    assert call(third, "lumen_code_control", dict(action="undo", step=renamed["id"]))["state"] == "undone"
    assert steps(anna, third) == []


def test_a_waiting_take_back_is_the_one_change_of_its_appointment(livekit):
    """„Take it back and put it at 18:00“: her yes would move the meeting back first, and the change prepared beside
    it would fail."""
    anna, ben = person("Anna"), person("Ben")
    meeting, mine = meeting_of(anna, ben)
    task = running_task(anna.account)
    move = held(anna, task, EDIT, edit(str(mine["calendar_id"]), mine, LATER))
    ended(task)
    assert decide(anna, move)["state"] == "done"
    mine, = standing(meeting, anna)
    evening = edit(str(mine["calendar_id"]), mine,
                   dict(start="2030-03-05T18:00:00+01:00", end="2030-03-05T19:00:00+01:00"))
    second = running_task(anna.account)
    take_back = dict(action="undo", step=move["id"])
    assert call(second, "lumen_code_control", take_back)["done"] is False
    back, = steps(anna, second)
    with pytest.raises(HTTPException) as refused:
        call(second, EDIT, evening)
    assert "wartet schon" in refused.value.detail and back["id"] in refused.value.detail, refused.value.detail
    # What the refusal says to do is open to it, and one change holds both.
    assert call(second, "lumen_code_control", dict(action="undo", step=back["id"]))["state"] == "declined"
    new = held(anna, second, EDIT, evening)
    # Nor does the take-back join a change that waits.
    with pytest.raises(HTTPException) as refused:
        call(second, "lumen_code_control", take_back)
    assert "wartet schon" in refused.value.detail and new["id"] in refused.value.detail, refused.value.detail
    ended(second)
    assert decide(anna, new)["state"] == "done"
    assert [datetime.fromisoformat(at) for at in begins(meeting)] == [datetime.fromisoformat("2030-03-05T18:00:00+01:00")]


def test_a_take_back_of_one_time_waits_beside_a_change_of_another(people):
    anna = people[0]
    identity = calendar(anna)
    weekly(anna, identity)

    def title(row, text):
        return edit(identity, row, dict(title=text), occurrence=row["occurrence_key"])

    task = running_task(anna.account, watched=False)
    step = held(anna, task, EDIT, title(listed(anna, identity)[1], "Turnier"))
    ended(task)
    assert decide(anna, step)["state"] == "done"
    rows = listed(anna, identity)
    second = running_task(anna.account, watched=False)
    assert call(second, "lumen_code_control", dict(action="undo", step=step["id"]))["done"] is False
    with pytest.raises(HTTPException) as refused:
        call(second, EDIT, title(rows[1], "Pokal"))
    assert "wartet schon" in refused.value.detail, refused.value.detail
    held(anna, second, EDIT, title(rows[2], "Pokal"))
    ended(second)
    assert [decide(anna, waiting)["state"] for waiting in steps(anna, second)] == ["done", "done"]
    assert [row["title"] for row in listed(anna, identity)] == ["Training", "Training", "Pokal", "Training"]


def test_cancelling_her_termin_leaves_the_meeting(livekit):
    anna, ben = person("Anna"), person("Ben")
    meeting, mine = meeting_of(anna, ben)
    task = running_task(anna.account)
    assert call(task, EDIT, edit(str(mine["calendar_id"]), mine, cancel=True))["cancelled"] is True
    assert standing(meeting, anna) == [] and len(standing(meeting, ben)) == 1 and cards(anna) == []


def test_a_run_without_the_right_to_chat_moves_only_her_own_appointment(livekit):
    anna, ben = person("Anna"), person("Ben")
    meeting, mine = meeting_of(anna, ben)
    theirs = standing(meeting, ben)[0]["starts_at"]
    device = ok(anna.client.post("/api/devices", json=dict(name="Programm", capabilities=["inbox", "tasks"])))
    task = running_task(anna.account, device["id"])
    answer = call(task, EDIT, edit(str(mine["calendar_id"]), mine, LATER))
    assert "meeting_moved" not in answer and cards(anna) == []
    assert standing(meeting, ben)[0]["starts_at"] == theirs
    assert standing(meeting, anna)[0]["starts_at"] != theirs


def test_her_card_judges_the_move_by_the_device_of_the_run(livekit):
    """Her yes runs with the rights of the run's device (`task_authority`), whoever looks at the card."""
    hers, anna, identity = phone_of("Anna")
    ben = person("Ben")
    meeting, mine = meeting_of(anna, ben)
    areas = ok(anna.client.get(f"/api/devices/{identity}/data-access"))["areas"]
    rights(anna.client, identity, [area for area in areas if area != "chat"])
    program = ok(anna.client.post("/api/devices", json=dict(name="Programm", capabilities=["inbox", "tasks"])))
    ways = (program["id"], None)
    cards_of = [held(anna, running_task(anna.account, device, watched=False), EDIT,
                     edit(str(mine["calendar_id"]), mine, LATER))["id"] for device in ways]
    # Asked again, the same change waits once, but only on a card that reaches as far.
    for device, card in zip(ways, cards_of):
        task = running_task(anna.account, device, watched=False)
        assert call(task, EDIT, edit(str(mine["calendar_id"]), mine, LATER))["act"] == card
    # Newest first: the run of the browser moves the meeting, the one of the program without chat does not.
    for viewer in (anna, hers):
        assert [row["names"]["appointment"]["moves"] for row in cards(viewer)] == [True, False]


def test_the_old_ways_of_lumens_calendar_are_gone(people):
    anna = people[0]
    identity = calendar(anna)
    event = made(anna, identity)
    for path, body in ((f"/api/calendar/local/{identity}/proposals", event | dict(id=str(uuid4()))),
                       (f"/api/calendar/local/{identity}/events/{event['id']}/proposals",
                        dict(request_id=str(uuid4()), event=event))):
        assert anna.client.post(path, json=body).status_code in (404, 405), path
    old = str(uuid4())
    with connection() as db:
        db.execute("INSERT INTO calendar_proposals(id,user_id,data_owner,native_calendar_id,request_hash,payload) "
                   "VALUES(%s,%s,%s,%s,'old',%s)",
                   (old, anna.id, anna.account["data_owner"], identity,
                    Jsonb(dict(before=None, after=event | dict(id=old, title="Alt")))))
    assert proposals(anna) == []
    assert anna.client.post(f"/api/calendar/proposals/{old}/approve", json={}).status_code == 409
    assert [row["title"] for row in listed(anna, identity)] == ["Training"]


def appointment(saved, **fields):
    return dict(account_id=saved["id"], calendar="/cal/", title="Elternabend", start="2026-10-29T19:00:00+01:00",
                end="2026-10-29T21:00:00+01:00", location="Aula") | fields


def test_watched_a_connected_appointment_is_written_at_once(calendar_account):
    owner, user, saved, peer = calendar_account
    task = running_task(user)
    given = (7, CONNECTED, appointment(saved))
    # The engine's call with its replay rules: the same request again is answered from its receipt.
    answer, again = tool_dispatch.calls(task, [given, given])
    assert not answer["isError"] and again == answer, (answer, again)
    assert '"accepted"' in answer["content"][0]["text"] and len(peer["writes"]) == 1, answer
    assert b"SUMMARY:Elternabend" in peer["writes"][0][1]
    assert ok(owner.get("/api/acts")) == [] and ok(owner.get("/api/calendar/proposals")) == []


STOOD = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:new@example.test\r\nDTSTART:20261029T180000Z\r\n"
         "DTEND:20261029T190000Z\r\nSUMMARY:Elternrat\r\nLOCATION:Zimmer 3\r\nDESCRIPTION:Protokoll\r\nEND:VEVENT\r\n"
         "END:VCALENDAR\r\n")


def collection(owner, saved):
    """The connected calendar as her view and Lumen's reading tools name it."""
    ok(owner.post(f"/api/calendar/accounts/{saved['id']}/sync"))
    [one] = [row for row in ok(owner.get("/api/calendar/overview")) if row.get("account_id") == saved["id"]]
    return one["id"]


def test_her_card_says_what_a_connected_change_overwrites(calendar_account):
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    peer["data"]["ics"] = STOOD
    peer["data"]["get_handler"] = lambda path, headers: (200, {"ETag": '"one"'}, STOOD.encode())
    identity, task = collection(owner, saved), running_task(user)
    [event] = call(task, "lumen_inbox_calendar_events", dict(
        calendar_id=identity, start="2026-10-01", end="2026-12-01", timezone="Europe/Zurich"))["items"]
    change = appointment(saved, path=event["external"]["path"], etag=event["external"]["etag"])
    step = held(her, task, CONNECTED, change)
    # What the change names, as it stood: the note is not named, so it stays and is not said.
    stood = dict(title="Elternrat", start=event["start"], end=event["end"], location="Zimmer 3")
    card = step["names"]["appointment"]
    assert card["before"] == stood and sorted(card["after"]) == sorted(stood), card
    # Only the version the write goes over is what it overwrites.
    other = held(her, running_task(user, watched=False), CONNECTED, change | dict(etag='"older"'))
    assert other["names"]["appointment"]["before"] is None, other
    # A card waits for days; the stored reading does not have to.
    with connection() as db:
        db.execute("DELETE FROM calendar_external_ranges")
    # The same change asked twice still waits once, whatever the stored reading holds by then.
    assert call(task, CONNECTED, change)["act"] == step["id"]
    assert [row for row in cards(her) if row["id"] == step["id"]][0]["names"]["appointment"]["before"] == stood
    ended(task)
    assert decide(her, step)["state"] == "done" and len(peer["writes"]) == 1
    assert [row for row in cards(her) if row["id"] == step["id"]][0]["names"]["appointment"]["before"] == stood


def test_a_connected_calendar_she_may_only_read_gets_no_card(calendar_account):
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    collection(owner, saved)
    with connection() as db:
        db.execute("UPDATE calendar_external_collections SET writable=false WHERE account_id=%s", (saved["id"],))
    asked = len(peer["data"]["requests"])
    with pytest.raises(HTTPException) as refused:
        call(running_task(user, watched=False), CONNECTED, appointment(saved))
    assert refused.value.status_code == 403, refused.value.detail
    assert cards(her) == [] and len(peer["data"]["requests"]) == asked


def test_a_connected_calendar_that_fails_before_the_write_has_changed_nothing(calendar_account):
    owner, user, saved, peer = calendar_account

    def looked(path, headers):
        peer["data"]["status"] = 503  # its server breaks down once the appointment has been looked at
        return 200, {"ETag": '"one"'}, STOOD.encode()

    peer["data"]["get_handler"] = looked
    with pytest.raises(HTTPException) as refused:
        call(running_task(user), CONNECTED, appointment(saved, path="/cal/item.ics", etag='"one"'))
    assert refused.value.status_code == 409 and "Nichts wurde geändert." in refused.value.detail, refused.value.detail
    assert peer["writes"] == []


def test_after_others_words_a_connected_write_waits_and_its_server_hears_nothing(calendar_account, people):
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    task = others_words_read(her, people[1])
    native_worker.first_reads()
    asked = len(peer["data"]["requests"])
    step = held(her, task, CONNECTED, appointment(saved))
    assert (step["area"], step["step"]["tool"], step["step"]["back"]) == ("calendar", CONNECTED, False), step
    assert len(peer["data"]["requests"]) == asked and peer["writes"] == []
    card = step["names"]["appointment"]
    assert (card["calendar"], card["change"], card["before"]) == ("Personal", False, None), card
    assert card["after"] == dict(title="Elternabend", start="2026-10-29T19:00:00+01:00",
                                 end="2026-10-29T21:00:00+01:00", location="Aula", description=""), card
    assert saved["id"] not in json.dumps(card) and "/cal/" not in json.dumps(card)
    ended(task)
    assert decide(her, step)["state"] == "done" and len(peer["writes"]) == 1
    owner.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True))
    assert len(peer["writes"]) == 1


@pytest.mark.parametrize("fault,watched_says,held_ends", [
    (dict(drop_put_response=True), "uncertain", "uncertain"), (dict(put_status=500), "uncertain", "uncertain"),
    (dict(put_status=412), None, "failed"), (dict(put_status=401), None, "failed"),
    (dict(put_status=429), None, "failed"), (dict(put_status=507), None, "failed")])
def test_what_a_connected_calendar_does_not_answer_clearly_is_never_sent_again(
        calendar_account, fault, watched_says, held_ends):
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    peer["data"].update(fault)
    watched = running_task(user)
    if watched_says:
        answer = call(watched, CONNECTED, appointment(saved))
        assert (answer["state"], answer["uncertain"]) == (watched_says, True), answer
    else:
        with pytest.raises(HTTPException) as refused:
            call(watched, CONNECTED, appointment(saved))
        assert refused.value.status_code == 409
    assert len(peer["writes"]) == 1
    task = running_task(user, watched=False)
    step = held(her, task, CONNECTED, appointment(saved, title="Sprechstunde"))
    ended(task)
    assert decide(her, step)["state"] == held_ends and len(peer["writes"]) == 2
    owner.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True))
    assert len(peer["writes"]) == 2


def test_a_connected_event_that_changed_meanwhile_is_not_overwritten(calendar_account):
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    original = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:new@example.test\r\nDTSTART:20261029T180000Z\r\n"
                "DTEND:20261029T190000Z\r\nSUMMARY:Anderes\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    peer["data"]["get_handler"] = lambda path, headers: (200, {"ETag": '"newer"'}, original.encode())
    change = appointment(saved, path="/cal/old.ics", etag='"observed"', location="")
    with pytest.raises(HTTPException) as refused:
        call(running_task(user), CONNECTED, change)
    assert refused.value.status_code == 409
    task = running_task(user, watched=False)
    step = held(her, task, CONNECTED, change)
    card = step["names"]["appointment"]
    # A field named as empty is cleared and said so; one not named stays and is not said. Nothing of this calendar was
    # read, so what stood is not known.
    assert card["before"] is None and card["change"] is True and card["after"]["location"] == "" and "description" not in card["after"], card
    ended(task)
    assert decide(her, step)["state"] == "failed" and peer["writes"] == []


def test_her_yes_waits_while_the_connected_account_is_being_read(calendar_account):
    """A read or the sync holds the account for a moment: that must not spend her yes, after which nothing is sent again."""
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    task = running_task(user, watched=False)
    step = held(her, task, CONNECTED, appointment(saved))
    ended(task)
    peer["data"]["blocked"] = True
    with ThreadPoolExecutor(max_workers=2) as pool:
        read = pool.submit(owner.get, f"/api/calendar/accounts/{saved['id']}/events",
                           params=dict(calendar="/cal/", start="2026-10-01", end="2026-11-01"))
        assert peer["data"]["ready"].wait(5)
        yes = pool.submit(decide, her, step)
        time.sleep(1)
        peer["data"]["release"].set()
        assert yes.result()["state"] == "done" and len(peer["writes"]) == 1
        assert read.result().status_code == 200



# A new appointment that still waits is the base of the next steps, as a waiting project or note is (`makes`).
AT_TEN = dict(start="2026-10-22T10:00:00+02:00", end="2026-10-22T11:00:00+02:00")


def next_question(who, first):
    """A later turn of the same conversation, as her next message starts it."""
    return running_task(who.account, tools_enabled=True, conversation_id=first["conversation_id"], parent_id=first["id"])


def waiting_termin(people, **fields):
    anna, ben, _ = people
    identity = calendar(anna)
    first = others_words_read(anna, ben)
    added = call(first, NEW, new(identity, **fields))
    assert (added["done"], added.get("id"), added.get("revision")) == (False, added["act"], 1), added
    ended(first)
    return anna, identity, first, added


@pytest.mark.parametrize("series", [False, True])
def test_later_questions_move_and_cancel_a_waiting_termin_on_one_card(people, series):
    anna, identity, first, added = waiting_termin(
        people, **(dict(repeat="weekly", recurrence=dict(count=3)) if series else {}))
    more = dict(whole_series=True) if series else {}
    pending = dict(id=added["id"], revision=added["revision"])
    second = next_question(anna, first)
    # The id reaches her next question as that of a project or a note does: in the receipts of the conversation.
    [made_by] = [row for row in call(second, "lumen_conversation_read", dict(view="calls"))["items"] if row["name"] == NEW]
    assert added["id"] in json.dumps(call(second, "lumen_conversation_read", dict(view="call", id=made_by["id"])))
    assert call(second, EDIT, edit(identity, pending, AT_TEN, **more))["done"] is False
    ended(second)
    third = next_question(anna, second)
    assert call(third, EDIT, edit(identity, pending, cancel=True, **more))["done"] is False
    ended(third)
    # One card: what a step builds on stands with it.
    assert steps(anna, first) == [] == steps(anna, second)
    add, move, off = waiting = steps(anna, third)
    assert [row["step"]["tool"] for row in waiting] == [NEW, EDIT, EDIT]
    card = move["names"]["appointment"]
    assert (card["calendar"], card["series"], card["cancel"]) == ("Verein", series, False), card
    # No meeting hangs on an appointment that is not there yet, so the card claims to reach nobody else.
    assert (card["moves"], card["meeting"]) == (False, False), card
    assert [card[side]["start"] for side in ("before", "after")] == ["2026-10-22T09:00:00+02:00", AT_TEN["start"]], card
    assert off["names"]["appointment"]["before"]["title"] == "Zahnarzt" and off["names"]["appointment"]["cancel"] is True
    assert listed(anna, identity) == []
    done = ok(anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in waiting], allow=True)))
    assert [row["state"] for row in done] == ["done"] * 3, done
    assert listed(anna, identity) == []
    # One yes, told once.
    assert ["In all: 3 done." in prompt for prompt in told(first)].count(True) == 1, told(first)
    undo = lambda row: anna.client.post(f"/api/acts/{row['id']}/undo", json={})
    # Latest first: the earlier ones alone would undo the later with them.
    assert undo(add).status_code == 409 and undo(move).status_code == 409
    times = lambda: [row["start"][11:16] for row in listed(anna, identity)]
    if series:
        # As the card's own button does it: all of them, the latest first.
        ok(anna.client.post("/api/acts/undo", json=dict(ids=[off["id"], move["id"], add["id"]])))
        assert [row["state"] for row in steps(anna, third)] == ["undone"] * 3 and times() == []
        return
    for row, left in ((off, ["10:00"]), (move, ["09:00"]), (add, [])):
        assert ok(undo(row))["state"] == "undone"
        assert times() == left


@pytest.mark.parametrize("how", ["declined", "failed"])
def test_a_termin_that_is_not_made_takes_its_change_with_it(people, how):
    anna, identity, first, added = waiting_termin(people)
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    ended(second)
    add, change = steps(anna, second)
    if how == "failed":
        with connection() as db:
            db.execute("UPDATE inbox_calendars SET archived=true WHERE id=%s", (identity,))
    assert decide(anna, add, how == "failed")["state"] == how
    change = steps(anna, second)[1]
    assert change["state"] == how and change["error"].startswith("Baut auf"), change
    # Its card still says which appointment it was about.
    card = change["names"]["appointment"]
    assert (card["before"]["title"], card["after"]["start"]) == ("Zahnarzt", AT_TEN["start"]), card


def test_her_yes_to_the_change_alone_waits_for_the_termin(people):
    anna, ben, _ = people
    identity = calendar(anna)
    task = others_words_read(anna, ben)
    added = call(task, NEW, new(identity))
    call(task, EDIT, edit(identity, dict(id=added["id"]), cancel=True))
    ended(task)
    add, off = steps(anna, task)
    refused = anna.client.post(f"/api/acts/{off['id']}/decision", json=dict(allow=True))
    assert refused.status_code == 409 and refused.json()["detail"] == "Erlaube zuerst „Zahnarzt“.", refused.text
    assert off["names"]["appointment"]["before"]["start"] == "2026-10-22T09:00:00+02:00"
    assert [row["state"] for row in steps(anna, task)] == ["proposed", "proposed"]


def told(run):
    """The turns the conversation of this run has had after it."""
    with connection() as db:
        return [row["prompt"] for row in db.execute(
            "SELECT prompt FROM tasks WHERE conversation_id=%s AND id<>%s ORDER BY created,id",
            (run["conversation_id"], run["id"]))]


def both_kinds(calendar_account, task):
    """A card with a new appointment in her Lumen calendar, one in a connected calendar and a change of the first."""
    owner, user, saved, _ = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    identity = calendar(her)
    added = call(task, NEW, new(identity))
    assert "id" not in call(task, CONNECTED, appointment(saved)), "its server gives the id: nothing builds on it"
    call(task, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    ended(task)
    return her, identity, steps(her, task)


@pytest.mark.parametrize("fault,ends,said", [
    ({}, "done", "In all: 3 done."), (dict(put_status=412), "failed", "In all: 1 not done, 2 done."),
    (dict(drop_put_response=True), "uncertain", "In all: 1 unclear, 2 done.")])
def test_a_card_over_both_kinds_of_calendar_goes_in_order_and_is_told_once(calendar_account, fault, ends, said):
    peer = calendar_account[3]
    peer["data"].update(fault)
    task = running_task(calendar_account[1], watched=False)
    her, identity, waiting = both_kinds(calendar_account, task)
    assert peer["writes"] == []
    done = ok(her.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in waiting], allow=True)))
    assert [row["state"] for row in done] == ["done", ends, "done"], done
    assert [row["start"][11:16] for row in listed(her, identity)] == ["10:00"] and len(peer["writes"]) == 1
    [prompt] = told(task)
    assert said in prompt, prompt


def test_a_restart_in_the_connected_step_leaves_it_unclear_and_the_run_hears_once(calendar_account):
    peer = calendar_account[3]
    task = running_task(calendar_account[1], watched=False)
    her, identity, (first, connected, third) = both_kinds(calendar_account, task)
    assert decide(her, first)["state"] == "done"
    # The program ended while this one was made: nobody holds its lock and no outcome is stored.
    with connection() as db:
        db.execute("UPDATE acts SET state='executing',decided=now()-interval '1 hour' WHERE id=%s", (connected["id"],))
    assert decide(her, third)["state"] == "done" and told(task) == []
    native_worker.step("requests")
    native_worker.step("requests")
    assert [row["state"] for row in steps(her, task)] == ["done", "uncertain", "done"] and peer["writes"] == []
    [prompt] = told(task)
    assert "In all: 1 unclear, 2 done." in prompt, prompt


@pytest.mark.parametrize("how", ["declined", "expired"])
def test_a_card_of_appointments_that_is_not_allowed_is_told_once(calendar_account, how):
    peer = calendar_account[3]
    # The clock tells an expired card after her quiet time, whatever the hour of this run.
    no_quiet(calendar_account[1])
    task = running_task(calendar_account[1], watched=False)
    her, identity, waiting = both_kinds(calendar_account, task)
    if how == "declined":
        ok(her.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in waiting], allow=False)))
    else:
        with connection() as db:
            db.execute("UPDATE acts SET expires=now()-interval '1 second' WHERE task_id=%s", (task["id"],))
    for _ in range(2):
        native_worker.step("requests")
        native_worker.routine_tick()
    [prompt] = told(task)
    assert ("In all: 3 declined." if how == "declined" else "In all: 3 not allowed in time.") in prompt, prompt
    assert listed(her, identity) == [] and peer["writes"] == []


@pytest.mark.parametrize("kind", ["new", "cancelled"])
def test_what_she_changed_after_allowing_is_not_taken_back(people, kind):
    anna = people[0]
    identity = calendar(anna)
    name, arguments = changes(anna, identity)[kind]
    task = running_task(anna.account, watched=False)
    step = held(anna, task, name, arguments)
    ended(task)
    assert decide(anna, step)["state"] == "done"
    path = f"/api/calendar/local/{identity}/events"
    if kind == "new":
        [event] = [row for row in listed(anna, identity) if row["id"] == step["id"]]
        ok(anna.client.put(f"{path}/{event['id']}", json=dict(
            id=event["id"], revision=event["revision"], title="Von Hand", start=event["start"], end=event["end"],
            timezone=event["timezone"])))
    else:
        event = arguments["change"]["event"]
        ok(anna.client.post(f"{path}/{event['id']}/restore", json=dict(revision=2)))
    after = shown(anna, identity)
    assert anna.client.post(f"/api/acts/{step['id']}/undo", json={}).status_code == 409
    assert shown(anna, identity) == after


def test_the_same_change_asked_at_once_is_looked_up_one_after_the_other(people):
    """The lock and the lookup name the same step: what a step was asked on (`seen`) is no part of either."""
    anna = people[0]
    identity = calendar(anna)
    weekly(anna, identity)
    second = listed(anna, identity)[1]
    arguments = edit(identity, second, dict(title="Turnier"), occurrence=second["occurrence_key"])
    run = running_task(anna.account, watched=False)
    first = held(anna, run, EDIT, arguments)
    ended(run)
    with connection() as db:
        step = db.execute("SELECT step FROM acts WHERE id=%s", (first["id"],)).fetchone()["step"]
    assert step.pop("seen")
    other = running_task(anna.account, watched=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s::uuid::text || %s::jsonb::text,0))",
                           (anna.id, Jsonb(step)))
            asked = pool.submit(call, other, EDIT, arguments)
            waited = False
            while not waited and not asked.done():
                time.sleep(0.05)
                with connection() as db:
                    waited = db.execute("SELECT count(*) n FROM pg_locks WHERE locktype='advisory' AND NOT granted"
                                        ).fetchone()["n"] > 0
        assert asked.result()["act"] == first["id"]
    assert waited, "the second asker did not wait for the first"


def test_a_change_that_joined_a_waiting_termin_can_be_allowed_only_as_long(people):
    """Each step has seven days from when it was asked; without the first, the later one would be left alone."""
    anna, identity, first, added = waiting_termin(people)
    with connection() as db:
        db.execute("UPDATE acts SET expires=now()+interval '1 hour' WHERE id=%s", (added["act"],))
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    ended(second)
    add, change = steps(anna, second)
    with connection() as db:
        ends = {row["expires"] for row in db.execute("SELECT expires FROM acts WHERE task_id=%s", (second["id"],))}
    assert len(ends) == 1 and add["id"] == added["act"], ends


def test_a_card_she_has_answered_in_part_stays_where_it_is(people):
    """Its run tells her of the whole card once the rest is answered too: a step that left it would take that along."""
    anna, ben, _ = people
    identity = calendar(anna)
    first = others_words_read(anna, ben)
    added = call(first, NEW, new(identity))
    call(first, "lumen_notes_create", dict(title="Merken", body="x"))
    ended(first)
    add, note = steps(anna, first)
    assert decide(anna, note)["state"] == "done"
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    ended(second)
    assert [row["id"] for row in steps(anna, first)] == [add["id"], note["id"]]
    assert decide(anna, add)["state"] == "done"
    assert ["In all: 2 done." in prompt for prompt in told(first)].count(True) == 1, told(first)


def test_a_card_of_a_run_that_may_other_things_stays_where_it_is(livekit):
    """Her yes runs with what the run of a step may: a program without chat moves no meeting, and a later question in
    the browser does not give its card that right."""
    anna, ben = person("Anna"), person("Ben")
    meeting, mine = meeting_of(anna, ben)
    identity = calendar(anna)
    program = ok(anna.client.post("/api/devices", json=dict(name="Programm", capabilities=["inbox", "tasks"])))
    first = running_task(anna.account, program["id"], watched=False)
    added = call(first, NEW, new(identity))
    call(first, EDIT, edit(str(mine["calendar_id"]), mine, LATER))
    ended(first)
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    ended(second)
    add, move = steps(anna, first)
    assert len(steps(anna, second)) == 1
    theirs = standing(meeting, ben)[0]["starts_at"]
    assert decide(anna, move)["state"] == "done" and standing(meeting, ben)[0]["starts_at"] == theirs


@pytest.mark.parametrize("kind", ["lumen", "connected"])
def test_a_read_only_calendar_gets_no_card_also_behind_a_waiting_step(calendar_account, people, kind):
    """The rehearsal's refusals are passed over while something waits on the run; this one no waiting step can cure."""
    anna, ben, _ = people
    if kind == "lumen":
        identity = calendar(anna)
        event = made(anna, identity)
        grant = ok(anna.client.post(f"/api/calendar/local/{identity}/shares",
                                    json=dict(email=ben.account["email"], role="reader", revision=1)))
        ok(ben.client.post(f"/api/calendar/local/{identity}/membership", json=dict(grant_id=grant["id"], action="accept")))
        who, calls = ben, [(NEW, new(identity)), (EDIT, edit(identity, event, dict(title="Neu")))]
    else:
        owner, user, saved, _ = calendar_account
        who = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
        collection(owner, saved)
        with connection() as db:
            db.execute("UPDATE calendar_external_collections SET writable=false WHERE account_id=%s", (saved["id"],))
        calls = [(CONNECTED, appointment(saved))]
    task = running_task(who.account, watched=False)
    note = held(who, task, "lumen_notes_create", dict(title="Merken", body="x"))
    for name, arguments in calls:
        with pytest.raises(HTTPException) as refused:
            call(task, name, arguments)
        assert refused.value.status_code == 403, refused.value.detail
    assert [row["id"] for row in cards(who)] == [note["id"]]


def test_one_change_of_a_connected_appointment_waits_at_a_time(calendar_account):
    """Each names the version it goes over: after her yes to the first, a second would only fail."""
    owner, user, saved, peer = calendar_account
    her = SimpleNamespace(client=owner, id=str(user["id"]), account=user)
    change = appointment(saved, path="/cal/item.ics", etag='"one"')
    first = running_task(user, watched=False)
    step = held(her, first, CONNECTED, change)
    for task in (first, running_task(user, watched=False)):
        with pytest.raises(HTTPException) as refused:
            call(task, CONNECTED, change | dict(location="Turnhalle"))
        assert "wartet schon" in refused.value.detail, refused.value.detail
    assert [row["id"] for row in cards(her)] == [step["id"]]
    # The same change asked again still waits once; after her answer the next one can be asked.
    assert call(first, CONNECTED, change)["act"] == step["id"]
    ended(first)
    decide(her, step, False)
    held(her, running_task(user, watched=False), CONNECTED, change | dict(location="Turnhalle"))


AT_NINE = dict(start="2026-10-22T09:00:00+02:00", end="2026-10-22T10:00:00+02:00")


def test_a_second_change_of_a_waiting_termin_is_refused_and_cancelling_is_not(people):
    """Her card of a third step was built on the first alone and said 9 o'clock while her yes left it at 10."""
    anna, identity, first, added = waiting_termin(people)
    pending = dict(id=added["id"])
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, pending, AT_TEN))
    ended(second)
    third = next_question(anna, second)
    for fields in (AT_NINE | dict(title="Zahnarzt Dr. Meier"), dict(location="Praxis"), dict(end=AT_TEN["end"]), AT_NINE):
        with pytest.raises(HTTPException) as refused:
            call(third, EDIT, edit(identity, pending, fields))
        assert "wartet schon" in refused.value.detail, refused.value.detail
    assert call(third, EDIT, edit(identity, pending, cancel=True))["done"] is False
    ended(third)
    assert [row["step"]["tool"] for row in steps(anna, third)] == [NEW, EDIT, EDIT]

def test_a_termin_that_is_not_made_yet_takes_one_change_also_within_one_run(people):
    anna = people[0]
    identity = calendar(anna)
    task = running_task(anna.account, watched=False)
    pending = dict(id=call(task, NEW, new(identity))["id"])
    call(task, EDIT, edit(identity, pending, AT_TEN))
    with pytest.raises(HTTPException) as refused:
        call(task, EDIT, edit(identity, pending, dict(location="Praxis")))
    assert "wartet schon" in refused.value.detail, refused.value.detail


def test_a_run_of_her_phone_withdraws_what_waits_and_prepares_it_anew(livekit):
    """One change per appointment holds there too, so what the refusal says to do must be open to it."""
    _, anna, identity = phone_of("Anna")
    meeting, mine = meeting_of(anna, person("Ben"))
    task = running_task(anna.account, identity)
    later = dict(start="2030-03-05T16:00:00+01:00", end="2030-03-05T17:00:00+01:00")
    first = held(anna, task, EDIT, edit(str(mine["calendar_id"]), mine, LATER))
    with pytest.raises(HTTPException) as refused:
        call(task, EDIT, edit(str(mine["calendar_id"]), mine, later))
    assert first["id"] in refused.value.detail
    assert "lumen_code_control" in {row["name"] for row in tool_dispatch.catalogue(task)}
    assert call(task, "lumen_code_control", dict(action="undo", step=first["id"]))["state"] == "declined"
    held(anna, task, EDIT, edit(str(mine["calendar_id"]), mine, later))
    assert [row["state"] for row in cards(anna)] == ["proposed", "declined"]


@pytest.mark.parametrize("earlier", ["changed", "cancelled"])
def test_her_card_never_says_another_time_than_her_yes_makes(people, earlier):
    """One change of an appointment waits at a time, also within one run and for one that is already there: a run that
    wants it different withdraws the waiting one and prepares one that holds both."""
    anna = people[0]
    identity = calendar(anna)
    event = made(anna, identity)
    task = running_task(anna.account, watched=False)
    moved_on = dict(start="2026-10-20T20:00:00+02:00", end="2026-10-20T21:00:00+02:00")
    change = dict(cancel=True) if earlier == "cancelled" else {}
    waiting = held(anna, task, EDIT, edit(identity, event, None if change else moved_on, **change))
    again = [(dict(end="2026-10-20T22:00:00+02:00"), {})] + ([] if change else [(None, dict(cancel=True))])
    for fields, more in again:
        with pytest.raises(HTTPException) as refused:
            call(task, EDIT, edit(identity, event, fields, **more))
        assert "wartet schon" in refused.value.detail and waiting["id"] in refused.value.detail, refused.value.detail
    assert len(steps(anna, task)) == 1
    call(task, "lumen_code_control", dict(action="undo", step=waiting["id"]))
    both = dict(start=moved_on["start"], end="2026-10-20T22:00:00+02:00")
    call(task, EDIT, edit(identity, event, both))
    ended(task)
    gone, card = steps(anna, task)
    assert gone["withdrawn"] and card["names"]["appointment"]["after"]["end"] == both["end"], card
    assert decide(anna, card)["state"] == "done"
    [row] = listed(anna, identity)
    assert (row["start"], row["end"]) == (both["start"], both["end"])


@pytest.mark.parametrize("first_asked", ["new", "there"])
def test_a_later_question_adds_no_change_to_an_appointment_whose_change_waits(people, first_asked):
    """On a card it took over, a value set back to what stood was dropped while the card named it."""
    anna, ben, _ = people
    identity = calendar(anna)
    event = made(anna, identity)
    first = others_words_read(anna, ben)
    added = call(first, NEW, new(identity))
    call(first, EDIT, edit(identity, event, dict(start="2026-10-20T20:00:00+02:00", end="2026-10-20T21:00:00+02:00")))
    ended(first)
    second = next_question(anna, first)
    back = edit(identity, event, dict(start=event["start"], end=event["end"], title="Hauptprobe"))
    if first_asked == "new":
        # This brings the whole card over to the later question.
        call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    with pytest.raises(HTTPException) as refused:
        call(second, EDIT, back)
    assert "wartet schon" in refused.value.detail, refused.value.detail
    if first_asked == "there":
        call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))



def open_notices(steps_):
    with connection() as db:
        return db.execute("SELECT count(*) n FROM notifications WHERE kind='decision' AND NOT resolved AND source_key=ANY(%s)",
                          ([f"act:{step['id']}" for step in steps_],)).fetchone()["n"]


@pytest.mark.parametrize("turns", [2, 3])
def test_stopping_a_later_question_leaves_the_card_it_took_over(people, turns):
    """She stops only what she asked last: what an earlier question had prepared waits on as before."""
    anna, ben, _ = people
    identity = calendar(anna)
    first = others_words_read(anna, ben)
    added = call(first, NEW, new(identity))
    call(first, "lumen_notes_create", dict(title="Merken", body="x"))
    ended(first)
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    last = second
    if turns == 3:
        ended(second)
        last = next_question(anna, second)
        call(last, EDIT, edit(identity, dict(id=added["id"]), cancel=True))
    assert len(steps(anna, last)) == turns + 1
    to = first if turns == 2 else second
    with ThreadPoolExecutor(1) as pool, connection() as holder:
        # Whoever answers another step holds the count of its run and then waits for the rows of steps and of the run:
        # the stop, which holds those, must want no count, neither the stopped run's nor that of the run they go back to.
        for run in (last, to):
            holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"acts:{run['id']}",))
        ok(pool.submit(anna.client.post, f"/api/tasks/{last['id']}/cancel").result(timeout=30))
    # What the question before had is one card again, on that question.
    back = steps(anna, to)
    assert [row["state"] for row in back] == ["proposed"] * turns, back
    assert [row["state"] for row in steps(anna, last)] == ["declined"] and open_notices(back) == turns
    done = ok(anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in back], allow=True)))
    assert [row["state"] for row in done] == ["done"] * turns, done
    assert [row["start"][11:16] for row in listed(anna, identity)] == ["09:00" if turns == 2 else "10:00"]


def test_a_stop_counts_only_what_ends_with_the_run(people):
    """What goes back to the question before is not among the waiting cards her stop ends."""
    anna, identity, first, added = waiting_termin(people)
    second = next_question(anna, first)
    call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    other = running_task(anna.account, tools_enabled=True)
    stopped = call(other, "lumen_code_control", dict(action="cancel", task=str(second["id"])))
    assert stopped["ended"]["waiting_cards"] == 1, stopped
    assert [row["state"] for row in steps(anna, first)] == ["proposed"]


@pytest.mark.parametrize("how", ["declined", "expired"])
def test_a_change_of_a_termin_that_will_not_be_made_asks_nothing(people, how):
    """Also while something else of the conversation waits: the card would name a time her yes cannot make."""
    anna, identity, first, added = waiting_termin(people)
    if how == "declined":
        decide(anna, steps(anna, first)[0], False)
    else:
        with connection() as db:
            db.execute("UPDATE acts SET expires=now()-interval '1 minute' WHERE id=%s", (added["act"],))
    # Her „Nicht jetzt“ wakes the conversation: her question comes after that turn.
    second = next_question(anna, turns_of(first)[-1])
    assert call(second, "lumen_notes_create", dict(title="Merken", body="x"))["done"] is False
    with pytest.raises(HTTPException) as refused:
        call(second, EDIT, edit(identity, dict(id=added["id"]), AT_TEN))
    assert refused.value.status_code == 404, refused.value.detail
    assert [row["step"]["tool"] for row in steps(anna, second)] == ["lumen_notes_create"]


def test_a_new_termin_she_deleted_herself_is_taken_back(people):
    anna = people[0]
    identity = calendar(anna)
    task = running_task(anna.account, watched=False)
    step = held(anna, task, NEW, new(identity))
    ended(task)
    assert decide(anna, step)["state"] == "done"
    [row] = listed(anna, identity)
    ok(anna.client.delete(f"/api/calendar/local/{identity}/events/{row['id']}", params=dict(revision=row["revision"])))
    assert ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert listed(anna, identity) == []


def test_a_new_termin_is_not_taken_back_before_its_cancellation(people):
    anna = people[0]
    identity = calendar(anna)
    task = running_task(anna.account, watched=False)
    added = call(task, NEW, new(identity))
    call(task, EDIT, edit(identity, dict(id=added["id"]), cancel=True))
    ended(task)
    add, off = steps(anna, task)
    done = ok(anna.client.post("/api/acts/decision", json=dict(ids=[add["id"], off["id"]], allow=True)))
    assert [row["state"] for row in done] == ["done"] * 2 and listed(anna, identity) == [], done
    undo = lambda row: anna.client.post(f"/api/acts/{row['id']}/undo", json={})
    assert undo(add).status_code == 409
    assert ok(undo(off))["state"] == "undone" and ok(undo(add))["state"] == "undone"
    assert listed(anna, identity) == []


def test_what_is_asked_again_after_a_waiting_step_took_it_away_is_made(people):
    """A creation that a waiting step cancels or bins again is not the change she asks for now."""
    anna, ben, _ = people
    identity = calendar(anna)
    task = others_words_read(anna, ben)
    added = call(task, NEW, new(identity))
    call(task, EDIT, edit(identity, dict(id=added["id"]), cancel=True))
    again = call(task, NEW, new(identity))
    assert again["act"] != added["act"], again
    assert call(task, NEW, new(identity))["act"] == again["act"]
    note = call(task, "lumen_notes_create", dict(title="Merken", body="x"))
    call(task, "lumen_trash", dict(action="trash", items=[dict(kind="note", id=note["id"], revision=1)]))
    assert call(task, "lumen_notes_create", dict(title="Merken", body="x"))["act"] != note["act"]
    ended(task)
    waiting = steps(anna, task)
    done = ok(anna.client.post("/api/acts/decision", json=dict(ids=[row["id"] for row in waiting], allow=True)))
    assert [row["state"] for row in done] == ["done"] * 6, done
    assert [row["title"] for row in listed(anna, identity)] == ["Zahnarzt"]
    assert notes(anna) == ["Merken"]
