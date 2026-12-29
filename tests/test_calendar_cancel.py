"""Lumen cancels an appointment and changes one time of a series; in a run nobody watches only her permission does it."""

from urllib.parse import quote
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

import paired_mcp as mcp
from accounts import quiet_time
from database import DataOwner, connection
from native_worker import running_task
from paired_mcp import token_user
from rust_tool_fixture import drive_tools as drive_tools, receipt
from test_auth import account
from test_calendar import dav_server as dav_server
from test_chat import group, ok, person
from test_chat_meeting_dates import dates, standing
from test_chat_meetings import livekit as livekit, meetings, start
from test_rust_calendar_remote import calendar_account as calendar_account
import tool_dispatch

EDIT = "lumen_inbox_calendar_edit"
SPAN = dict(start="2026-10-01", end="2026-12-01")


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def invoke(task, name, arguments):
    return tool_dispatch.invoke(task, name, arguments, receipt(task, name, arguments))


def calendar(client):
    return ok(client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Verein")))["id"]


def made(client, identity, **fields):
    body = dict(id=str(uuid4()), title="Training", start="2026-10-20T18:00:00+02:00", end="2026-10-20T19:00:00+02:00",
                timezone="Europe/Zurich", description="Sporthalle aufschliessen", location="Sporthalle", **fields)
    ok(client.post(f"/api/calendar/local/{identity}/events", json=body))
    return body


def weekly(client, identity):
    return made(client, identity, repeat="weekly", recurrence=dict(count=4))


def listed(client, identity):
    return ok(client.get(f"/api/calendar/local/{identity}/events", params=SPAN))["items"]


def times(client, identity):
    return [(row["start"][5:16], row["title"]) for row in listed(client, identity)]


def unwatched(user):
    return running_task(user, watched=False)


def edit(task, identity, event, **change):
    return invoke(task, EDIT, dict(calendar_id=identity, change=dict(
        event=dict(id=event["id"], revision=event.get("revision", 1), **change.pop("fields", {})), **change)))


def waiting(client, task):
    """The newest card of this run."""
    return [row for row in ok(client.get("/api/acts")) if row["task_id"] == str(task["id"])][0]


def propose(client, task, identity, event, **change):
    """A change in a run nobody watches: the card that waits for her."""
    answer = edit(task, identity, event, **change)
    assert answer["done"] is False, answer
    return waiting(client, task)


def card(step):
    return step["names"]["appointment"]


def allow(client, step):
    return ok(client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)))


def test_a_cancellation_waits_for_her_and_goes_to_the_bin():
    client, user = account()
    identity = calendar(client)
    event = made(client, identity)
    step = propose(client, unwatched(user), identity, event, cancel=True)
    assert step["state"] == "proposed" and card(step)["cancel"] is True and card(step)["after"] is None
    assert card(step)["before"]["title"] == "Training"
    assert len(listed(client, identity)) == 1
    assert allow(client, step)["state"] == "done"
    assert listed(client, identity) == []
    gone, = ok(client.get(f"/api/calendar/local/{identity}/trash"))["items"]
    ok(client.post(f"/api/calendar/local/{identity}/events/{event['id']}/restore", json=dict(revision=gone["revision"])))
    assert len(listed(client, identity)) == 1


def test_a_cancellation_does_not_need_the_mail_it_came_from():
    client, user = account()
    identity = calendar(client)
    event = made(client, identity)
    with connection() as db:  # the mail it was made from has been deleted since
        db.execute("UPDATE inbox_calendar_events SET payload=jsonb_set(payload,'{source_id}',to_jsonb(%s::text)) WHERE id=%s",
                   (str(uuid4()), event["id"]))
    step = propose(client, unwatched(user), identity, event, cancel=True)
    assert allow(client, step)["state"] == "done"
    assert listed(client, identity) == []


def test_reading_names_each_time_and_one_of_them_is_cancelled():
    client, user = account()
    identity = calendar(client)
    event = weekly(client, identity)
    task = unwatched(user)
    rows = invoke(task, "lumen_inbox_calendar_events", dict(calendar_id=identity, **SPAN))["items"]
    found = invoke(task, "lumen_inbox_calendar_search", dict(filters=dict(calendars=[identity], **SPAN)))["items"]
    keys = [row["occurrence_key"] for row in rows]
    assert [row["occurrence_key"] for row in found] == keys and len(keys) == 4
    second = rows[1]
    assert second["link"] == f"/?app=inbox&calendar={identity}&event={event['id']}&occurrence={quote(keys[1], safe='')}"
    step = propose(client, task, identity, second, occurrence=keys[1], cancel=True)
    assert card(step)["one"] is True and card(step)["before"]["start"] == second["start"]
    assert len(listed(client, identity)) == 4
    assert allow(client, step)["state"] == "done"
    assert [row["occurrence_key"] for row in listed(client, identity)] == [keys[0], keys[2], keys[3]]
    gone, = ok(client.get(f"/api/calendar/local/{identity}/trash"))["items"]
    assert gone["occurrence_key"] == keys[1]


def test_one_time_moves_and_a_second_date_of_the_same_series_is_allowed_too():
    client, user = account()
    identity = calendar(client)
    weekly(client, identity)
    task = unwatched(user)
    rows = listed(client, identity)
    later = propose(client, task, identity, rows[1], occurrence=rows[1]["occurrence_key"],
                    fields=dict(start="2026-10-27T19:00:00+01:00", end="2026-10-27T20:00:00+01:00"))
    off = propose(client, task, identity, rows[2], occurrence=rows[2]["occurrence_key"], cancel=True)
    assert allow(client, later)["state"] == "done"
    assert allow(client, off)["state"] == "done", "another date of the series changed, not this one"
    after = listed(client, identity)
    assert times(client, identity) == [("10-20T18:00", "Training"), ("10-27T19:00", "Training"), ("11-10T18:00", "Training")]
    assert {(row["location"], row["description"]) for row in after} == {("Sporthalle", "Sporthalle aufschliessen")}


def test_a_time_changed_in_the_meantime_is_not_overwritten():
    client, user = account()
    identity = calendar(client)
    event = weekly(client, identity)
    second = listed(client, identity)[1]
    step = propose(client, unwatched(user), identity, second, occurrence=second["occurrence_key"], cancel=True)
    ok(client.patch(f"/api/calendar/local/{identity}/events/{event['id']}/occurrence", json=dict(
        operation_id=str(uuid4()), revision=1, scope="one", occurrence=second["occurrence_key"], action="save",
        event={**event, "title": "Turnier", "repeat": "none", "recurrence": {}, "start": second["start"], "end": second["end"]})))
    assert allow(client, step)["state"] == "failed"
    assert [title for _, title in times(client, identity)] == ["Training", "Turnier", "Training", "Training"]


def test_what_a_change_does_not_name_stays():
    client, user = account()
    identity = calendar(client)
    event = weekly(client, identity)
    task = unwatched(user)
    with pytest.raises(HTTPException) as failure:
        edit(task, identity, event, fields=dict(title="Lauftraining"))
    assert failure.value.status_code == 422
    step = propose(client, task, identity, event, whole_series=True, fields=dict(title="Lauftraining", location=None))
    after = card(step)["after"]
    assert (after["repeat"], after["recurrence"]["count"], after["timezone"]) == ("weekly", 4, "Europe/Zurich")
    assert (after["description"], after["location"], after["start"]) == ("Sporthalle aufschliessen", "", event["start"])
    assert allow(client, step)["state"] == "done"
    assert [title for _, title in times(client, identity)] == ["Lauftraining"] * 4


def test_naming_one_part_of_the_rule_keeps_the_rest():
    client, user = account()
    identity = calendar(client)
    event = made(client, identity, repeat="weekly", recurrence=dict(interval=2, weekdays=[1], count=6))
    step = propose(client, unwatched(user), identity, event, whole_series=True,
                   fields=dict(recurrence=dict(until="2026-11-30")))  # it ends by a date now, not by a count
    assert card(step)["after"]["recurrence"] == dict(interval=2, weekdays=[1], count=None, until="2026-11-30")
    assert allow(client, step)["state"] == "done"
    assert [day for day, _ in times(client, identity)] == ["10-20T18:00", "11-03T18:00", "11-17T18:00"]


def test_a_connected_calendar_says_what_it_cannot(calendar_account):
    owner, user, saved, peer = calendar_account
    ok(owner.post(f"/api/calendar/accounts/{saved['id']}/sync"))
    identity = next(row["id"] for row in ok(owner.get("/api/calendar/overview")) if row.get("account_id") == saved["id"])
    with pytest.raises(HTTPException) as failure:
        edit(unwatched(user), identity, dict(id=str(uuid4())), cancel=True)
    assert failure.value.status_code == 422 and "ursprünglichen Kalender" in failure.value.detail
    assert not peer["writes"]


def test_the_termin_of_a_meeting_goes_from_her_calendar_alone(livekit):
    anna, ben = person("Anna"), person("Ben")
    meeting = ok(start(anna, group(anna, ben), title="Planung", starts="2030-03-05T10:00:00+01:00"))["id"]
    mine, = standing(meeting, ben)
    task = unwatched(dict(id=ben.id, data_owner=DataOwner(UUID(ben.id))))
    step = propose(ben.client, task, str(mine["calendar_id"]), dict(id=str(mine["id"]), revision=mine["revision"]), cancel=True)
    assert card(step)["meeting"] is True and card(step)["moves"] is False
    assert allow(ben.client, step)["state"] == "done"
    assert standing(meeting, ben) == [] and len(standing(meeting, anna)) == 1 and len(dates(meeting)) == 2
    assert meeting in meetings(anna)


def test_a_series_without_a_zone_keeps_her_wall_time():
    client, user = account()
    quiet_time(user, zone="Europe/Zurich")
    identity = calendar(client)
    series = dict(calendar_id=identity, title="Chor", start="2026-10-20T19:00:00+02:00", end="2026-10-20T20:00:00+02:00",
                  repeat="weekly", recurrence=dict(count=3))
    task = unwatched(user)
    assert invoke(task, "lumen_inbox_calendar_propose", series)["done"] is False
    assert allow(client, waiting(client, task))["state"] == "done"
    assert {row["timezone"] for row in listed(client, identity)} == {"Europe/Zurich"}
    assert sorted({row["start"][11:] for row in listed(client, identity)}) == ["19:00:00+01:00", "19:00:00+02:00"]


def test_a_single_appointment_is_cancelled_with_the_key_a_read_gives_it():
    client, user = account()
    identity = calendar(client)
    made(client, identity)
    task = unwatched(user)
    row, = invoke(task, "lumen_inbox_calendar_events", dict(calendar_id=identity, **SPAN))["items"]
    assert row["occurrence_key"] and row["repeat"] == "none"
    for more in (dict(), dict(whole_series=True)):
        moved = propose(client, task, identity, row, occurrence=row["occurrence_key"], fields=dict(title="Zahnarzt"), **more)
        assert card(moved)["after"]["title"] == "Zahnarzt" and card(moved)["one"] is False
        # One change of an appointment waits at a time: it is withdrawn before the next.
        invoke(task, "lumen_code_control", dict(action="undo", step=moved["id"]))
    off = propose(client, task, identity, row, occurrence=row["occurrence_key"], cancel=True)
    assert card(off)["one"] is False and card(off)["series"] is False
    assert allow(client, off)["state"] == "done"
    assert listed(client, identity) == []
    assert [gone["id"] for gone in ok(client.get(f"/api/calendar/local/{identity}/trash"))["items"]] == [row["id"]]


def test_a_change_that_changes_nothing_is_not_made():
    client, user = account()
    identity = calendar(client)
    weekly(client, identity)
    single = made(client, identity)
    task = unwatched(user)
    second = [row for row in listed(client, identity) if row["repeat"] == "weekly"][1]
    one = dict(occurrence=second["occurrence_key"])
    echoed = dict(title="Training", location="Sporthalle", start="2026-10-27T17:00:00Z", end=second["end"])
    for event, change in ((second, one), (second, {**one, "fields": echoed}), (second, dict(whole_series=True)),
                          (second, dict(whole_series=True, fields=dict(recurrence={}))), (single, dict()),
                          (single, dict(fields=dict(title=" Training ", reminder_minutes=None)))):
        with pytest.raises(HTTPException) as failure:
            edit(task, identity, event, **dict(change))
        assert failure.value.status_code == 422 and "cancel=true" in failure.value.detail, change
        assert "zieh es zurück (lumen_code_control, action undo)" in failure.value.detail, change
    assert ok(client.get("/api/acts")) == []


def test_what_an_appointment_must_have_cannot_be_taken_away():
    client, user = account()
    identity = calendar(client)
    event = weekly(client, identity)
    task = unwatched(user)
    for field, value in ((field, value) for field in ("title", "start", "end", "repeat", "timezone") for value in (None, "")):
        with pytest.raises(HTTPException) as failure:
            edit(task, identity, event, whole_series=True, fields={field: value})
        assert failure.value.status_code == 422, (field, value)
    assert ok(client.get("/api/acts")) == []


def test_a_paired_program_changes_no_appointment_without_a_run():
    client, user = account()
    identity = calendar(client)
    event = made(client, identity)
    device = ok(client.post("/api/devices", json=dict(name="Fixture", capabilities=["inbox"])))
    context = mcp.caller.set(token_user(device["token"]))
    try:
        for attempt in (lambda: mcp.lumen_inbox_calendar_propose(str(uuid4()), identity, "Probe", event["start"], event["end"]),
                        lambda: mcp.lumen_inbox_calendar_edit(calendar_id=identity, change=dict(event=dict(id=event["id"], revision=1, title="Neu")))):
            with pytest.raises(HTTPException) as failure:
                attempt()
            assert failure.value.status_code == 403, failure.value.detail
    finally:
        mcp.caller.reset(context)
    assert times(client, identity) == [("10-20T18:00", "Training")]


def test_the_link_of_a_read_names_one_time_only_in_a_series():
    client, user = account()
    identity = calendar(client)
    series, single = weekly(client, identity), made(client, identity)
    task = unwatched(user)
    rows = listed(client, identity)
    for event, nth, expected in ((series, 1, "&occurrence=" + quote("2026-10-27T17:00:00+00:00", safe="")), (single, 0, "")):
        key = [row["occurrence_key"] for row in rows if row["id"] == event["id"]][nth]
        read = invoke(task, "lumen_inbox_read", dict(area="calendar", calendar=identity, resource=event["id"], occurrence=key))
        assert read["link"] == f"/?app=inbox&calendar={identity}&event={event['id']}{expected}"


def test_her_own_earlier_time_comes_back_after_she_allowed_another_one():
    client, user = account()
    identity = calendar(client)
    event = weekly(client, identity)
    key = listed(client, identity)[1]["occurrence_key"]
    ok(client.patch(f"/api/calendar/local/{identity}/events/{event['id']}/occurrence", json=dict(
        operation_id=str(uuid4()), revision=1, scope="one", occurrence=key, action="save",
        event={**event, "repeat": "none", "recurrence": {},
               "start": "2026-10-27T17:00:00+01:00", "end": "2026-10-27T18:00:00+01:00"})))
    second = listed(client, identity)[1]
    step = propose(client, unwatched(user), identity, second, occurrence=key,
                   fields=dict(start="2026-10-27T19:00:00+01:00", end="2026-10-27T20:00:00+01:00"))
    assert allow(client, step)["state"] == "done"
    assert times(client, identity)[1][0] == "10-27T19:00"
    ok(client.post(f"/api/acts/{step['id']}/undo", json={}))
    assert times(client, identity)[1][0] == "10-27T17:00"


def test_the_overview_says_which_calendars_others_see_too():
    owner, _ = account()
    other, recipient = account()
    private, shared = calendar(owner), calendar(owner)
    grant = ok(owner.post(f"/api/calendar/local/{shared}/shares",
                          json=dict(email=recipient["email"], role="editor", revision=1)))
    flags = lambda client: {row["id"]: row["shared"] for row in ok(client.get("/api/calendar/overview"))}
    assert flags(owner) == {private: False, shared: False}  # an open invitation shows nobody anything yet
    ok(other.post(f"/api/calendar/local/{shared}/membership", json=dict(grant_id=grant["id"], action="accept")))
    assert flags(owner) == {private: False, shared: True}
    assert flags(other) == {shared: True}


def test_no_leave_it_at_six_in_the_same_run_withdraws_the_waiting_change():
    client, user = account()
    identity = calendar(client)
    event = made(client, identity)
    task = unwatched(user)
    first = propose(client, task, identity, event, fields=dict(start="2026-10-20T18:30:00+02:00"))
    with pytest.raises(HTTPException) as refused:
        edit(task, identity, event, fields=dict(start=event["start"]))
    assert "wartet schon" in refused.value.detail, refused.value.detail
    invoke(task, "lumen_code_control", dict(action="undo", step=first["id"]))
    assert allow(client, first)["state"] == "declined" and times(client, identity)[0][0] == "10-20T18:00"


def test_a_change_does_not_need_the_mail_it_came_from():
    client, user = account()
    identity = calendar(client)
    event = made(client, identity)
    series = weekly(client, identity)
    gone = str(uuid4())
    with connection() as db:  # the mail they were made from has been deleted or moved since
        db.execute("UPDATE inbox_calendar_events SET payload=jsonb_set(payload,'{source_id}',to_jsonb(%s::text)) WHERE calendar_id=%s",
                   (gone, identity))
    task = unwatched(user)
    step = propose(client, task, identity, event, fields=dict(title="Lauftraining"))
    assert allow(client, step)["state"] == "done", step
    # One time of the series and then all of it, as Lumen asks for them.
    second = [row for row in listed(client, identity) if row["id"] == series["id"]][1]
    one = propose(client, task, identity, second, occurrence=second["occurrence_key"], fields=dict(title="Turnier"))
    assert allow(client, one)["state"] == "done", one
    revision = next(row["revision"] for row in listed(client, identity) if row["id"] == series["id"])
    whole = propose(client, task, identity, {**series, "revision": revision}, whole_series=True, fields=dict(location="Halle B"))
    assert allow(client, whole)["state"] == "done", whole
    # The app sends the link it read along, for the event and for one time of the series.
    row = next(row for row in listed(client, identity) if row["id"] == event["id"])
    assert row["source_id"] == gone
    saved = {**event, "revision": row["revision"], "title": "Schwimmen", "source_id": gone}
    ok(client.put(f"/api/calendar/local/{identity}/events/{event['id']}", json=saved))
    third = [row for row in listed(client, identity) if row["id"] == series["id"]][2]
    ok(client.patch(f"/api/calendar/local/{identity}/events/{series['id']}/occurrence", json=dict(
        operation_id=str(uuid4()), revision=third["revision"], scope="one", occurrence=third["occurrence_key"], action="save",
        event={**series, "revision": third["revision"], "title": "Lauf", "repeat": "none", "recurrence": {}, "source_id": gone,
               "start": third["start"], "end": third["end"]})))
    # A link named anew must still lead to a mail.
    row = next(row for row in listed(client, identity) if row["id"] == event["id"])
    refused = client.put(f"/api/calendar/local/{identity}/events/{event['id']}",
                         json={**event, "revision": row["revision"], "source_id": str(uuid4())})
    assert refused.status_code == 404 and refused.json()["detail"] == "Originalnachricht nicht gefunden.", refused.text
    with pytest.raises(HTTPException) as named:
        edit(unwatched(user), identity, event | dict(revision=row["revision"]), fields=dict(source_id=str(uuid4())))
    assert named.value.status_code == 404
