"""Quiet time with an end date: `lumen_wake` with `ruhe_durch` asks her once; after her yes every notice waits until `bis`,
except messages of the named chats, and she takes it back with one tap."""
import re
from datetime import datetime, timedelta, timezone

import pytest

import tool_dispatch
from database import connection
from native_worker import running_task
from test_chat import group, listed, ok, send
from test_chat_devices import desktop_of
from test_chat_lumen import people  # noqa: F401
from test_held_changes import decide, steps
from test_rust_api import rust_server as rust_server  # noqa: F401  (fixture)


def at(**ahead):
    return (datetime.now(timezone.utc) + timedelta(**ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")


def quiet(task, **arguments):
    return tool_dispatch.invoke(task, "lumen_wake", dict(
        dict(action="set", titel="Ruhe", auftrag="Fasse zusammen, was gewartet hat.", at=at(days=2), bis=at(days=3)), **arguments))


def test_the_quiet_time_is_stored_as_the_program_writes_it_whatever_language_she_reads(people):
    _, user, _, native, anna = desktop_of("Dana", ["chat", "notifications"])
    anna.account = user
    _, ben, _ = people
    moving = group(anna, ben, name="Umzug")
    # What the web interface stores when she chooses English: her lists say the step in English, the row keeps the program's words.
    ok(anna.client.put("/api/sync-preferences", json={"revision": 0, "enabled": False, "profile": {"language": "en", "appearance": "glass"}}))
    task = running_task(anna.account, tools_enabled=True)
    quiet(task, bis=at(days=3), ruhe_durch=[])
    quiet(task, bis=at(days=4), ruhe_durch=[moving])
    first, second = steps(anna, task)
    assert re.fullmatch(r"Ruhe bis \d\d\.\d\d\.\d{4} um \d\d:\d\d", first["title"]), first["title"]
    assert first["why"] == ["Alle Mitteilungen warten bis dahin.", "„Weckt dich“ der Infrastruktur kommt trotzdem."]
    assert second["why"] == ["Durch kommen nur Nachrichten aus: Umzug", "„Weckt dich“ der Infrastruktur kommt trotzdem."]


def test_after_her_yes_every_notice_waits_except_the_named_chat(people):
    _, user, _, native, anna = desktop_of("Dana", ["chat", "notifications"])
    anna.account = user
    _, ben, cleo = people
    moving = group(anna, ben, name="Umzug")
    canteen = group(anna, cleo, name="Kantine")
    ok(send(ben, moving, "@Anna Start"))
    newest = ok(anna.client.get("/api/notifications"))["items"][0]["id"]
    ok(send(ben, moving, "@Anna Aufzug"))
    ok(send(cleo, canteen, "@Anna Essen"))

    def waiting_on_her():
        return ok(anna.client.get("/api/notifications/count"))["unread"]

    def alerted():
        """What the desktop hears of, asking for what is new to it."""
        return {row["origin"]["id"] for row in ok(native.get("/bridge/notifications", params=dict(after=newest)))["items"] if row["origin"].get("kind") == "chat"}

    def number():
        """The number on the icon of the desktop's Chat & Meet."""
        return ok(native.get("/bridge/notifications"))["chat_unread"]

    task = running_task(anna.account, tools_enabled=True)
    with pytest.raises(Exception, match="Enddatum"):
        quiet(task, bis=None, ruhe_durch=[])
    told = quiet(task, ruhe_durch=[moving])
    assert told["quiet"].startswith("Not active yet")
    step, = steps(anna, task)
    assert (step["kind"], step["state"]) == ("quiet", "proposed") and "Umzug" in step["why"][0]
    # Asked, not yet allowed: nothing waits.
    assert alerted() == {moving, canteen} and waiting_on_her() == 3 and number() == 3
    assert decide(anna, step)["state"] == "done"
    assert alerted() == {moving} and waiting_on_her() == 1 and number() == 2
    with connection(anna.id) as db:
        held = {row["chat"]: row["held"] for row in db.execute(
            "SELECT origin->>'id' AS chat,lumen_quiet_until(origin) IS NOT NULL AS held FROM notifications WHERE user_id=%s AND origin->>'kind'='chat'", (anna.id,))}
    assert held == {moving: False, canteen: True}
    # Her chat list says the same: the chat that waits carries the end, the one let through none.
    quiet_in_list = {chat: row["quiet_until"] for chat, row in listed(anna).items()}
    assert quiet_in_list[moving] is None
    assert datetime.fromisoformat(quiet_in_list[canteen]) == datetime.fromisoformat(step["step"]["until"])
    # Lumen can say why: the wake it lists carries the quiet time.
    wake, = tool_dispatch.invoke(task, "lumen_routines_list", {})
    assert wake["quiet"]["allowed"] is True and wake["quiet"]["through"] == [moving]
    def routine():
        with connection(anna.id) as db:
            return db.execute("SELECT enabled,ended,next_run FROM routines WHERE id=%s", (wake["id"],)).fetchone()

    assert routine()["enabled"] is True and routine()["next_run"] is not None
    assert ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))["state"] == "undone"
    assert alerted() == {moving, canteen} and waiting_on_her() == 2 and number() == 3
    assert {row["quiet_until"] for row in listed(anna).values()} == {None}
    # Ending the quiet time ends the wake that was set for its end: nothing stays armed.
    assert (routine()["enabled"], routine()["ended"] is not None, routine()["next_run"]) == (False, True, None)


def test_what_waited_reaches_the_desktop_even_behind_a_later_notice_that_was_let_through(people):
    _, user, _, native, anna = desktop_of("Dana", ["chat", "notifications"])
    anna.account = user
    _, ben, cleo = people
    before, canteen, through = (group(anna, who, name=name) for who, name in
                                ((ben, "Alt"), (cleo, "Kantine"), (ben, "Umzug")))

    def told(after):
        rows = ok(native.get("/bridge/notifications", params=dict(after=after)))["items"]
        return {row["origin"]["id"]: row["id"] for row in rows if row["origin"].get("kind") == "chat"}

    ok(send(ben, before, "@Anna Start"))
    newest = ok(anna.client.get("/api/notifications"))["items"][0]["id"]
    task = running_task(anna.account, tools_enabled=True)
    quiet(task, ruhe_durch=[through])
    step, = steps(anna, task)
    decide(anna, step)
    ok(send(cleo, canteen, "@Anna Essen"))
    ok(send(ben, through, "@Anna Aufzug"))
    heard = told(newest)
    assert set(heard) == {through}
    # The desktop now knows a newer one than the one that waits.
    newest = heard[through]
    assert told(newest) == {}
    ok(anna.client.post(f"/api/acts/{step['id']}/undo", json={}))
    # One she had heard before the quiet time may come again, under its number.
    assert canteen in told(newest) and through not in told(newest)


def test_another_end_of_a_quiet_time_is_asked_anew(people):
    anna, _, _ = people
    task = running_task(anna.account, tools_enabled=True)
    wake = quiet(task, ruhe_durch=[])
    first, = steps(anna, task)
    decide(anna, first)

    def change(bis):
        return tool_dispatch.invoke(task, "lumen_wake", dict(action="change", id=wake["id"], bis=bis))

    with pytest.raises(Exception, match="Enddatum"):
        change(None)
    change(at(days=4))
    later = at(days=5)
    assert change(later)["quiet"].startswith("Not changed yet")
    # The one she had allowed still holds, and only the latest question is open.
    def states():
        return {row["id"]: row["state"] for row in steps(anna, task)}

    asked, = [row for row in steps(anna, task) if row["state"] == "proposed"]
    assert sorted(states().values()) == ["declined", "done", "proposed"] and states()[first["id"]] == "done"
    assert asked["step"]["until"] == later
    assert decide(anna, asked)["state"] == "done"
    assert sorted(states().values()) == ["declined", "done", "undone"] and states()[first["id"]] == "undone"

    # An earlier end holds too: what was replaced no longer does.
    sooner = at(days=2, hours=12)
    change(sooner)
    asked, = [row for row in steps(anna, task) if row["state"] == "proposed"]
    decide(anna, asked)
    with connection() as db:
        until = db.execute("SELECT lumen_deliverable(%s,'{}',now()) AS until", (anna.id,)).fetchone()["until"]
    assert until == datetime.fromisoformat(sooner)


def test_a_quiet_time_needs_no_start_of_its_own(people):
    anna, _, _ = people
    task = running_task(anna.account, tools_enabled=True)
    end = at(days=3)

    def set_quiet(**start):
        return tool_dispatch.invoke(task, "lumen_wake", dict(
            action="set", titel="Ruhe", auftrag="Fasse zusammen, was gewartet hat.", bis=end, ruhe_durch=[], **start))

    # No start, a start at the end of the quiet time, one after it: the wake only carries the quiet time and ends
    # with it, so the first call goes through and says that it starts no run.
    for start in ({}, dict(at=end), dict(at=at(days=4))):
        told = set_quiet(**start)
        assert told["quiet"].startswith("Not active yet") and told["next_run"] is None and "startet keinen Lauf" in told["text"], start
        assert "meldet sich wieder" not in told["text"] and "Setze das Enddatum" not in told["text"], told["text"]
    assert len([row for row in steps(anna, task) if row["state"] == "proposed"]) == 3
    # A start before the end is a start as before.
    assert set_quiet(at=at(days=2))["next_run"] is not None
    # The end of a quiet time that has no start of its own may be moved to before the start its wake carries.
    carrier = set_quiet()
    moved = tool_dispatch.invoke(task, "lumen_wake", dict(action="change", id=carrier["id"], bis=at(days=1)))
    assert moved["quiet"].startswith("Not changed yet") and moved["next_run"] is None
    assert "startet keinen Lauf" in moved["text"] and "Setze das Enddatum" not in moved["text"], moved["text"]
    # A wake that is no quiet time still ends before it starts for nothing: the refusal names the way out.
    with pytest.raises(Exception, match="ruhe_durch"):
        tool_dispatch.invoke(task, "lumen_wake", dict(action="set", titel="Zu spät", auftrag="Fasse zusammen.", at=at(days=3), bis=at(days=2)))


def test_ending_the_wake_ends_its_quiet_time(people):
    anna, ben, _ = people
    chat = group(anna, ben)
    task = running_task(anna.account, tools_enabled=True)
    wake = quiet(task, ruhe_durch=[])
    step, = steps(anna, task)
    decide(anna, step)
    tool_dispatch.invoke(task, "lumen_wake", dict(action="end", id=wake["id"]))
    assert steps(anna, task)[0]["state"] == "undone"
    ok(send(ben, chat, "@Anna wieder da"))
    assert ok(anna.client.get("/api/notifications/count"))["unread"] >= 1
