"""Looking first, without a model (`rust/src/look.rs`): a routine or wake by the clock has a command that runs on
Lumen's computer before it; only what that prints starts a run. Against the real `lumen-backend code-runtime`."""
import json
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch
from accounts import no_quiet, quiet_time
from automation_policy_oracle import LEAST
from database import connection
from native_tool import _run
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_auth import account
from test_own_computer import computer as computer, gone, processes
from test_rust_api import rust_server as rust_server
from test_rust_routine_scheduler import clock as clock, ready
from test_rust_routine_tools import edit, made, stored

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")

# Prints `new` the first time and nothing from then on: what it saw, it keeps itself.
ONCE = "grep -qsx new ~/.lumen-keep/seen || { echo new; echo new > ~/.lumen-keep/seen; }"


@pytest.fixture
def looks(computer, clock):
    """The clock beside a computer; the computer first, so that the server knows where it is."""
    return clock


def person():
    client, user = account()
    no_quiet(client)
    return client, user


def checked(client, command, **changes):
    """A routine every quarter of an hour that looks first, due now."""
    return ready(client, trigger="interval", interval_minutes=15, prompt="Tell her what is new.",
                 check_command=command, **changes)


def due(row):
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 second' WHERE id=%s", (row["id"],))


def settle(clock, row, places=None):
    """Ticks until no look of this routine is under way."""
    for _ in range(100):
        if places:
            _run("routines", {"operation": "tick", "places": places}, mode="routine-jobs")
        else:
            clock()
        now = stored(row["id"])
        if now is None or now["check_pending"] is None:
            return now
        time.sleep(0.1)
    pytest.fail(f"the look never ended: {stored(row['id'])['check_pending']}")


def runs(row):
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE routine_id=%s ORDER BY created,id", (row["id"],)).fetchall()


def finish(task):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (task["id"],))


def notices(user):
    with connection() as db:
        return db.execute("SELECT title,body FROM notifications WHERE user_id=%s AND source_key LIKE 'routine.check%%' ORDER BY created,id",
                          (user["id"],)).fetchall()


def used(client):
    return client.get("/api/automation-budget").json()["used"]


def test_a_start_that_finds_nothing_costs_no_run_and_no_budget(looks):
    client, _ = person()
    row = checked(client, "true")
    after = settle(looks, row)
    assert runs(row) == [] and used(client) == 0
    assert after["check_last"]["outcome"] == "nothing" and after["next_run"] > datetime.now(timezone.utc)
    assert after["enabled"] and after["revision"] == row["revision"]


def test_what_the_command_prints_starts_the_run_and_is_data_like_an_event(looks):
    client, _ = person()
    row = checked(client, ONCE)
    after = settle(looks, row)
    task, = runs(row)
    assert task["prompt"].startswith("Tell her what is new.\n\n") and task["prompt"].endswith('{"data":{"ausgabe":"new"},"event":"nachsehen"}')
    assert task["engine_trace"]["event_from"] == len("Tell her what is new.") and task["engine_trace"]["foreign"]
    assert after["check_last"]["outcome"] == "news" and used(client) > 0
    finish(task)
    due(row)
    assert settle(looks, row)["check_last"]["outcome"] == "nothing" and len(runs(row)) == 1


def test_two_hourly_finds_but_one_daily_start_in_the_repeated_hour(looks):
    client, _ = person()
    common = dict(timezone="Europe/Zurich", check_command="echo found")
    hourly = ready(client, trigger="interval", interval_minutes=60, **common)
    daily = ready(client, trigger="schedule", cron="15 2 * * *", **common)
    first = datetime(2026, 10, 25, 0, 15, tzinfo=timezone.utc)
    with connection() as db:
        db.execute("UPDATE routines SET next_run=%s WHERE id IN (%s,%s)", (first, hourly["id"], daily["id"]))
    for row in (hourly, daily):
        settle(lambda: looks(now=first), row)
        task, = runs(row)
        finish(task)

    # 02:15 again, one hour later. Only the interval is due again today.
    second = first + timedelta(hours=1)
    assert stored(daily["id"])["next_run"] == second + timedelta(days=1)
    assert stored(hourly["id"])["next_run"] == second
    settle(lambda: looks(now=second), hourly)
    looks(now=second)
    assert len(runs(hourly)) == 2 and len(runs(daily)) == 1


def test_the_clock_does_not_wait_for_the_command(looks):
    client, _ = person()
    row = checked(client, "sleep 3; echo late")
    began = time.monotonic()
    looks()
    looks()
    assert time.monotonic() - began < 3 and stored(row["id"])["check_pending"]["sent"] and runs(row) == []
    time.sleep(3)
    settle(looks, row)
    assert runs(row)[0]["prompt"].endswith('{"data":{"ausgabe":"late"},"event":"nachsehen"}')


def test_a_command_that_fails_is_told_once_and_twelve_in_a_row_stop_the_routine(looks):
    client, user = person()
    row = checked(client, "echo no such page >&2; exit 3")
    after = settle(looks, row)
    assert runs(row) == [] and after["check_last"]["failures"] == 1 and "Fehler 3" in after["check_last"]["reason"]
    notice, = notices(user)
    assert "nicht nachsehen" in notice["title"] and "Fehler 3" in notice["body"]
    due(row)
    assert settle(looks, row)["check_last"]["failures"] == 2 and len(notices(user)) == 1
    with connection() as db:
        db.execute("UPDATE routines SET check_last=check_last||'{\"failures\":11}' WHERE id=%s", (row["id"],))
    due(row)
    after = settle(looks, row)
    assert not after["enabled"] and "zwölfmal" in after["project_error"] and len(notices(user)) == 2


def test_a_computer_that_is_not_there_is_asked_again_and_then_told(looks, computer):
    client, user = person()
    row = checked(client, "true")
    computer.stop()
    looks()
    assert stored(row["id"])["check_pending"] and notices(user) == []
    with connection() as db:
        db.execute("UPDATE routines SET check_pending=check_pending||jsonb_build_object('since',(now()-interval '11 minutes')) WHERE id=%s", (row["id"],))
    after = settle(looks, row)
    assert after["check_last"]["outcome"] == "failed" and "nicht erreichbar" in notices(user)[0]["body"]
    assert runs(row) == []


@pytest.mark.parametrize("how", ["pause", "delete", "change"])
def test_pausing_deleting_and_changing_end_a_look_under_way(looks, how):
    client, _ = person()
    mark = f"sleep 61.{uuid4().int % 10**9}"
    row = checked(client, mark)
    looks()
    for _ in range(50):
        if processes(mark):
            break
        time.sleep(0.1)
    assert processes(mark)
    if how == "pause":
        client.patch("/api/routines/" + str(row["id"]), json={"enabled": False, "revision": row["revision"]}).raise_for_status()
    elif how == "delete":
        client.delete("/api/routines/" + str(row["id"])).raise_for_status()
    else:
        body = {"name": "Clock fixture", "kind": "assistant", "prompt": "Tell her what is new.", "trigger": "interval",
                "interval_minutes": 15, "check_command": "true", "revision": row["revision"]}
        client.put("/api/routines/" + str(row["id"]), json=body).raise_for_status()
    looks()
    gone(mark)
    assert runs(row) == []


def test_only_as_many_looks_run_at_once_as_runs_have_places(looks):
    client, user = person()
    first, second = checked(client, "sleep 2"), checked(client, "sleep 2", name="Second")
    _run("routines", {"operation": "tick", "places": 1}, mode="routine-jobs")
    pending = {row["id"]: stored(row["id"])["check_pending"] for row in (first, second)}
    waiting, = [id for id, look in pending.items() if not look.get("sent")]
    # Waiting for a place is no failure, however long it takes: a run waits the same way.
    with connection() as db:
        db.execute("UPDATE routines SET check_pending=check_pending||jsonb_build_object('since',(now()-interval '11 minutes')) WHERE id=%s", (waiting,))
    _run("routines", {"operation": "tick", "places": 1}, mode="routine-jobs")
    assert stored(waiting)["check_pending"] and not stored(waiting)["check_last"] and notices(user) == []
    time.sleep(2)
    settle(looks, first)
    settle(looks, second)
    assert stored(first["id"])["check_last"] and stored(second["id"])["check_last"]


def test_only_a_start_by_the_clock_looks_first():
    client, _ = person()
    body = {"name": "Watch", "kind": "assistant", "trigger": "external", "check_command": "true"}
    refused = client.post("/api/routines", json=body)
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == "Vorher nachsehen geht nur bei einem Start nach der Uhr."
    # A start that changes away from the clock takes the command with it.
    routine = made(client, check_command="true")
    body = {"name": "Watch", "kind": "assistant", "trigger": "external", "revision": routine["revision"]}
    client.put("/api/routines/" + str(routine["id"]), json=body).raise_for_status()
    assert stored(routine["id"])["check_command"] == ""
    # Without the field a saved routine keeps it.
    routine = made(client, check_command="true")
    body = {"name": "Kept", "kind": "assistant", "prompt": "Say what is on today.", "trigger": "schedule",
            "cron": "0 8 * * *", "timezone": "UTC", "revision": routine["revision"]}
    client.put("/api/routines/" + str(routine["id"]), json=body).raise_for_status()
    assert stored(routine["id"])["check_command"] == "true"


def test_by_hand_looks_first_and_starts_without_looking_when_she_says_so(looks):
    client, _ = person()
    row = made(client, enabled=False, check_command="true")
    asked = {"revision": row["revision"], "idempotency_key": str(uuid4())}
    answer = client.post(f"/api/routines/{row['id']}/runs", json=asked)
    assert answer.status_code == 200 and answer.json() == {"looking": True}, answer.text
    listed, = [r for r in client.get("/api/routines").json() if r["id"] == str(row["id"])]
    assert listed["looking"] and "check_pending" not in listed
    after = settle(looks, row)
    assert after["check_last"]["outcome"] == "nothing" and runs(row) == [] and after["next_run"] == row["next_run"]
    anyway = client.post(f"/api/routines/{row['id']}/runs", json={**asked, "idempotency_key": str(uuid4()), "anyway": True})
    assert anyway.status_code == 200, anyway.text
    task, = runs(row)
    assert task["manual_run"] and task["prompt"] == "Say what is on today."


def test_a_click_during_a_look_by_the_clock_leaves_it_one_by_the_clock(looks):
    client, user = person()
    row = checked(client, "sleep 2; exit 3")
    looks()
    assert stored(row["id"])["check_pending"].get("sent")
    asked = {"revision": row["revision"], "idempotency_key": str(uuid4())}
    answer = client.post(f"/api/routines/{row['id']}/runs", json=asked)
    assert answer.status_code == 200 and answer.json() == {"looking": True}, answer.text
    time.sleep(2)
    after = settle(looks, row)
    # Its failure counts and is told, as without the click.
    assert after["check_last"]["outcome"] == "failed" and after["check_last"]["failures"] == 1 and len(notices(user)) == 1


def test_by_hand_what_the_command_prints_starts_the_run(looks):
    client, _ = person()
    row = made(client, enabled=False, check_command="echo found")
    asked = {"revision": row["revision"], "idempotency_key": str(uuid4())}
    client.post(f"/api/routines/{row['id']}/runs", json=asked).raise_for_status()
    after = settle(looks, row)
    task, = runs(row)
    assert task["manual_run"] and task["prompt"].endswith('{"data":{"ausgabe":"found"},"event":"nachsehen"}')
    assert after["next_run"] == row["next_run"] and not after["enabled"]


def test_a_look_remembers_whether_the_person_or_lumen_started_it(looks):
    client, user = person()
    row = made(client, enabled=False, check_command="echo found")
    client.put("/api/automation-budget", json={"revision": 0, "limit": 1}).raise_for_status()
    assert edit(running(client, user), row, run=True)["looking"]
    settle(looks, row)
    task, = runs(row)
    finish(task)
    spent = used(client)
    assert spent > 0
    by_hand(client, row)
    settle(looks, row)
    assert len(runs(row)) == 2 and used(client) == spent


def test_a_wake_for_the_next_time_ends_with_nothing_and_is_told_why_it_could_not_look(looks):
    client, user = person()
    task = running(client, user)
    quiet = invoke(task, "lumen_wake", {"action": "set", "titel": "Price", "auftrag": "Tell her the price.",
                                        "at": soon(), "check_command": "true"})
    broken = invoke(task, "lumen_wake", {"action": "set", "titel": "Stock", "auftrag": "Tell her the stock.",
                                         "at": soon(), "check_command": "exit 1"})
    finish(task)
    due(quiet), due(broken)
    after = settle(looks, quiet)
    assert after["ended"] and runs(quiet) == []
    settle(looks, broken)
    run, = runs(broken)
    assert '"gescheitert":"Der Befehl endete mit Fehler 1."' in run["prompt"]


def soon():
    return (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")


def test_lumen_sets_lists_and_removes_the_command(looks):
    client, user = person()
    task = running(client, user)
    wake = invoke(task, "lumen_wake", {"action": "set", "titel": "Page", "auftrag": "Look.", "every": {"minutes": 60},
                                       "check_command": ONCE})
    assert "wieder nach, alle" in wake["text"] and "meldet sich wieder" not in wake["text"], wake["text"]
    routine = made(client)
    edit(task, routine, check_command="true")
    listed = {row["id"]: row for row in invoke(task, "lumen_routines_list", {})}
    assert listed[wake["id"]]["check_command"] == ONCE and listed[str(routine["id"])]["check_command"] == "true"
    # Reading a history reads what runs answered: a run of its own, so that the changes below are not held for her.
    assert invoke(running(client, user), "lumen_routine_history", {"id": str(routine["id"])})["check_command"] == "true"
    edit(task, stored(routine["id"]), check_command="")
    assert stored(routine["id"])["check_command"] == ""
    invoke(task, "lumen_wake", {"action": "change", "id": wake["id"], "check_command": ""})
    assert stored(wake["id"])["check_command"] == ""
    # The text of a routine written after foreign content stays unlisted, and so does its command.
    with connection() as db:
        db.execute("UPDATE routines SET check_command='curl example.org',after_foreign=true WHERE id=%s", (routine["id"],))
    listed = {row["id"]: row for row in invoke(task, "lumen_routines_list", {})}
    assert "check_command" not in listed[str(routine["id"])]


def answered(client, task, allow):
    """Her answer to the card the run waits for, the way the page sends it; then the run goes on."""
    with connection() as db:
        asked = db.execute("SELECT id,confirmation FROM assistant_tool_calls WHERE task_id=%s AND decision_state='pending'", (task["id"],)).fetchone()
        db.execute("UPDATE tasks SET state='waiting_approval',lease_until=NULL WHERE id=%s", (task["id"],))
    response = client.post(f"/api/tasks/{task['id']}/approvals/tool/{asked['id']}", json={"allow": allow})
    assert response.status_code == 200, response.text
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (task["id"],)).fetchone()


def said(task, arguments, number):
    """What a call of lumen_wake answers the model, under the replay rules of a run."""
    reply = tool_dispatch.call(task, "lumen_wake", arguments, number)
    return json.loads(reply["content"][0]["text"])


def offline(client, user):
    """A run that reaches no network: what is hers was read, then what is not, and nobody watches."""
    task = running(client, user)
    invoke(task, "lumen_routines_list", {})
    with connection() as db:
        return db.execute("UPDATE tasks SET watched=false,asked=false,engine_trace=coalesce(engine_trace,'{}')||'{\"foreign\":true}' WHERE id=%s RETURNING *", (task["id"],)).fetchone()


def test_a_run_without_network_gets_none_through_a_look_without_her_yes():
    client, user = person()
    task = offline(client, user)
    call = {"action": "set", "titel": "Page", "auftrag": "Look.", "every": {"minutes": 60}, "check_command": "curl example.org"}
    assert "allow exactly this command" in json.dumps(said(task, call, 1))
    with connection() as db:
        asked = db.execute("SELECT confirmation,decision_state FROM assistant_tool_calls WHERE task_id=%s AND decision_state IS NOT NULL", (task["id"],)).fetchone()
        assert db.execute("SELECT count(*) n FROM routines WHERE user_id=%s", (user["id"],)).fetchone()["n"] == 0
    assert asked["decision_state"] == "pending" and asked["confirmation"]["body"] == "curl example.org"
    task = answered(client, task, True)
    # Her yes is for exactly this command.
    assert "allow exactly this command" in json.dumps(said(task, call | {"check_command": "curl example.org/other"}, 2))
    task = answered(client, task, False)
    # The same call again, as she was told it would be: now the wake is set.
    wake = said(task, call, 3)
    assert "id" in wake, wake
    assert stored(wake["id"])["check_command"] == "curl example.org"
    assert "nicht erlaubt" in said(task, call | {"check_command": "curl example.org/other"}, 4)["error"]
    # A change of the command is asked the same way, and the yes lets the same call through.
    change = {"action": "change", "id": wake["id"], "check_command": "curl example.org/new"}
    assert "allow exactly this command" in json.dumps(said(task, change, 5))
    assert stored(wake["id"])["check_command"] == "curl example.org"
    task = answered(client, task, True)
    said(task, change, 6)
    assert stored(wake["id"])["check_command"] == "curl example.org/new"


@pytest.mark.parametrize("action", ["set", "change"])
def test_permission_to_look_once_does_not_allow_the_same_command_every_two_hours(action):
    client, user = person()
    quiet_time(user, zone="UTC")
    task = offline(client, user)
    at = soon()
    until = datetime.fromisoformat(at) + timedelta(days=2)
    once = {"action": "set", "titel": "Page", "auftrag": "Look.", "at": at, "bis": until.isoformat(), "check_command": "echo found"}
    assert "allow exactly this command" in json.dumps(said(task, once, 1))
    task = answered(client, task, True)
    # Changing the language after her yes changes no value she agreed to.
    if action == "change":
        assert client.put("/api/sync-preferences", json={"revision": 0, "enabled": False,
                                                         "profile": {"language": "en", "appearance": "glass"}}).status_code == 200
    wake = said(task, once, 2)
    assert stored(wake["id"])["once"]
    if action == "change":
        hourly = {"action": "change", "id": wake["id"], "every": {"minutes": 120}}
    else:
        hourly = {**once, "every": {"minutes": 120}}
        del hourly["at"]
    assert "allow exactly this command" in json.dumps(said(task, hourly, 3))
    assert stored(wake["id"])["once"]
    with connection() as db:
        cards = db.execute("SELECT confirmation FROM assistant_tool_calls WHERE task_id=%s AND decision_state IS NOT NULL ORDER BY created",
                           (task["id"],)).fetchall()
    first, second = [card["confirmation"]["lines"] for card in cards]
    assert datetime.fromisoformat(at).strftime("%H:%M") in first[1]["text"]
    assert second[1]["text"] == ("every 2 hours" if action == "change" else "alle 2 Stunden")
    assert until.strftime("%H:%M") in second[2]["text"]
    task = answered(client, task, True)
    changed = said(task, hourly, 4)
    assert stored(changed["id"])["interval_minutes"] == 120


def test_a_change_without_a_start_keeps_her_yes_when_the_clock_moves():
    client, user = person()
    quiet_time(user, zone="UTC")
    task = offline(client, user)
    at = soon()
    once = dict(action="set", titel="Page", auftrag="Look.", at=at, check_command="echo old")
    assert "allow exactly this command" in json.dumps(said(task, once, 1))
    task = answered(client, task, True)
    identity = said(task, once, 2)["id"]
    change = dict(action="change", id=identity, check_command="echo new")
    assert "allow exactly this command" in json.dumps(said(task, change, 3))
    with connection() as db:
        card = db.execute("SELECT confirmation FROM assistant_tool_calls WHERE task_id=%s AND decision_state='pending'",
                          (task["id"],)).fetchone()["confirmation"]
        # The clock postpones a wake while its conversation is busy.
        db.execute("UPDATE routines SET next_run=next_run+interval '1 minute' WHERE id=%s", (identity,))
    task = answered(client, task, True)
    result = said(task, change, 4)
    assert result.get("id") == identity, result
    assert datetime.fromisoformat(at).strftime("%H:%M") in card["lines"][1]["text"]
    assert stored(identity)["check_command"] == "echo new"


def test_another_wake_with_the_same_name_and_clock_needs_its_own_permission():
    client, user = person()
    task = offline(client, user)
    call = {"action": "set", "titel": "Page", "auftrag": "First.", "every": {"minutes": 120}, "check_command": "echo found"}
    assert "allow exactly this command" in json.dumps(said(task, call, 1))
    task = answered(client, task, True)
    assert "id" in said(task, call, 2)
    assert "allow exactly this command" in json.dumps(said(task, call | {"auftrag": "Second."}, 3))
    task = answered(client, task, False)
    assert "nicht erlaubt" in said(task, call | {"titel": "Another"}, 4)["error"]


def test_the_mark_of_an_unseen_part_stays():
    """Her card shows what a change says: a command she was not shown stays marked, and so does a text."""
    client, user = person()
    routine = made(client, enabled=False, check_command="true")
    with connection() as db:
        db.execute("UPDATE routines SET after_foreign=true WHERE id=%s", (routine["id"],))
    task = running(client, user)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace='{\"foreign\":true}' WHERE id=%s", (task["id"],))
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (task["id"],)).fetchone()
    held = edit(task, stored(routine["id"]), prompt="New text she sees.")
    assert held["done"] is False
    step, = [row for row in client.get("/api/acts").json() if row["task_id"] == str(task["id"])]
    assert client.post(f"/api/acts/{step['id']}/decision", json={"allow": True}).json()["state"] == "done"
    assert stored(routine["id"])["after_foreign"]


def under_way(word):
    for _ in range(50):
        if processes(word):
            return
        time.sleep(0.1)
    pytest.fail(f"never started: {word}")


def backdate(row, field, seconds):
    with connection() as db:
        db.execute("UPDATE routines SET check_pending=check_pending||jsonb_build_object(%s::text,now()+make_interval(secs=>%s)) WHERE id=%s",
                   (field, seconds, row["id"]))


def by_hand(client, row, **more):
    asked = {"revision": stored(row["id"])["revision"], "idempotency_key": str(uuid4()), **more}
    client.post(f"/api/routines/{row['id']}/runs", json=asked).raise_for_status()


def test_a_computer_restarted_mid_look_drops_it_and_the_next_one_works(looks, computer):
    client, user = person()
    mark = f"sleep 63.{uuid4().int % 10**9}"
    row = checked(client, mark)
    looks()
    under_way(mark)
    computer.stop()
    computer.start()
    after = settle(looks, row)
    assert runs(row) == [] and after["check_last"] is None and notices(user) == []
    with connection() as db:
        db.execute("UPDATE routines SET check_command='echo again' WHERE id=%s", (row["id"],))
    due(row)
    settle(looks, row)
    assert len(runs(row)) == 1


def test_a_command_that_runs_too_long_is_ended_and_told(looks):
    client, user = person()
    mark = f"sleep 64.{uuid4().int % 10**9}"
    row = checked(client, mark)
    looks()
    under_way(mark)
    backdate(row, "sent", -660)
    after = settle(looks, row)
    gone(mark)
    assert "zehn Minuten" in after["check_last"]["reason"] and len(notices(user)) == 1 and runs(row) == []


def test_news_while_the_budget_is_full_starts_once_later_and_holds_no_place(looks):
    client, user = person()
    row = checked(client, "sleep 1; echo found")
    _run("routines", {"operation": "tick", "places": 1}, mode="routine-jobs")
    # The budget fills while the command runs: Lumen starts another routine, then the limit comes down.
    filler = made(client, enabled=False)
    edit(running(client, user), filler, run=True)
    client.put("/api/automation-budget", json={"revision": 0, "limit": LEAST + 1}).raise_for_status()
    time.sleep(1.5)
    _run("routines", {"operation": "tick", "places": 1}, mode="routine-jobs")
    waiting = stored(row["id"])["check_pending"]
    assert waiting["after"] and runs(row) == []
    # Its command is over: another person's look gets the one place.
    other, _ = person()
    theirs = checked(other, "echo other")
    settle(looks, theirs, places=1)
    assert len(runs(theirs)) == 1
    # The run that filled it ends having used less than it held: the find waits for a time nobody computes any more.
    finish(runs(filler)[0])
    budget = client.get("/api/automation-budget").json()
    assert budget["resumes_at"] is None
    most = budget["max_limit"]
    client.put("/api/automation-budget", json={"revision": 1, "limit": most}).raise_for_status()
    # At once, not only when the day is over.
    settle(looks, row)
    looks()
    task, = runs(row)
    assert task["prompt"].endswith('{"data":{"ausgabe":"found"},"event":"nachsehen"}')


def test_news_while_a_run_of_the_routine_is_active_starts_soon_after_it(looks):
    client, _ = person()
    row = checked(client, "sleep 1; echo found")
    looks()
    by_hand(client, row, anyway=True)
    active, = runs(row)
    time.sleep(1.5)
    looks()
    # Soon, not at the next regular start a quarter of an hour on.
    after = datetime.fromisoformat(stored(row["id"])["check_pending"]["after"])
    assert after < datetime.now(timezone.utc) + timedelta(minutes=2)
    finish(active)
    backdate(row, "after", -1)
    settle(looks, row)
    assert [task["prompt"].endswith('"event":"nachsehen"}') for task in runs(row)] == [False, True]


def test_a_find_keeps_the_last_event_when_the_news_has_gone(looks):
    client, _ = person()
    client.post("/api/files", files={"file": ("old.txt", b"old", "text/plain")}).raise_for_status()
    row = checked(client, "echo found", only_new=True)
    seen = settle(looks, row)["last_event"]
    assert seen > 0
    finish(runs(row)[0])
    new = client.post("/api/files", files={"file": ("new.txt", b"new", "text/plain")}).json()
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()-interval '1 hour',check_command='sleep 1; echo found' WHERE id=%s",
                   (row["id"],))
    looks()
    assert stored(row["id"])["check_pending"]["sent"]
    with connection() as db:
        db.execute("DELETE FROM events WHERE kind='file.created' AND subject=%s", (new["id"],))
    assert settle(looks, row)["last_event"] == seen
    assert len(runs(row)) == 2
    due(row)
    finish(runs(row)[-1])
    settle(looks, row)
    assert len(runs(row)) == 2


def test_a_wake_whose_start_is_refused_pauses_and_says_why(looks):
    client, user = person()
    task = running(client, user)
    wake = invoke(task, "lumen_wake", {"action": "set", "titel": "Page", "auftrag": "Look.", "every": {"minutes": 60},
                                       "check_command": "echo found"})
    finish(task)
    # A conversation of a code project whose turn before cannot be confirmed: the start is refused.
    with connection() as db:
        db.execute("""INSERT INTO code_native_turns(task_id,entry_id,owner_id,entry_revision,mode,session_id,contract_hash)
                      VALUES(%s,%s,%s,1,'plan','ses_gone',decode(repeat('00',32),'hex'))""",
                   (task["conversation_id"], uuid4(), user["id"]))
    due(wake)
    after = settle(looks, wake)
    assert not after["enabled"] and "nicht mehr bestätigen" in after["project_error"] and runs(wake) == []
    assert after["check_last"]["outcome"] == "failed"
    notice, = notices(user)
    assert "angehalten" in notice["title"] and "nicht mehr bestätigen" in notice["body"]


def test_a_start_that_stays_refused_ends_the_look_and_is_told(looks):
    client, user = person()
    row = checked(client, "echo found")
    with connection() as db:
        db.execute("CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS $$BEGIN RAISE EXCEPTION 'no'; END$$")
        db.execute("CREATE TRIGGER refuse BEFORE INSERT ON tasks FOR EACH ROW WHEN (NEW.routine_id IS NOT NULL) EXECUTE FUNCTION refuse()")
    looks()
    time.sleep(0.5)
    looks()
    # Tried again for as long as a run may stand still.
    assert stored(row["id"])["check_pending"] and stored(row["id"])["enabled"]
    backdate(row, "since", -660)
    after = settle(looks, row)
    assert after["enabled"] and after["check_last"]["outcome"] == "failed" and after["check_last"]["failures"] == 1
    notice, = notices(user)
    assert "nicht nachsehen" in notice["title"]


def test_the_folder_of_a_look_keeps_only_recent_logs(looks, computer):
    computer.stop()
    computer.extra = {"LUMEN_CODE_LOG_RETENTION_DAYS": "0"}
    computer.start()
    client, user = person()
    row = checked(client, "true")
    for _ in range(3):
        due(row)
        settle(looks, row)
    assert len(list((computer.root / ".computer" / str(user["id"]) / str(row["id"]) / "jobs").glob("*.log"))) == 1


def once_wake(client, user, command):
    task = running(client, user)
    wake = invoke(task, "lumen_wake", {"action": "set", "titel": "Price", "auftrag": "Tell her the price.",
                                        "at": soon(), "check_command": command})
    finish(task)
    return task, wake


def again(task):
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (task["id"],)).fetchone()


def until_run(clock, row):
    for _ in range(60):
        clock()
        if runs(row):
            return runs(row)
        time.sleep(0.1)
    pytest.fail(f"it never started: {stored(row['id'])}")


@pytest.mark.parametrize("command", ["echo again", ""])
def test_a_one_time_wake_keeps_its_time_when_its_command_changes_while_it_looks(looks, command):
    client, user = person()
    mark = f"sleep 65.{uuid4().int % 10**9}"
    task, wake = once_wake(client, user, mark)
    due(wake)
    looks()
    under_way(mark)
    task = again(task)
    invoke(task, "lumen_wake", {"action": "change", "id": wake["id"], "check_command": command})
    finish(task)
    run, = until_run(looks, wake)
    gone(mark)
    assert ('"ausgabe":"again"' in run["prompt"]) == bool(command) and stored(wake["id"])["ended"]


@pytest.mark.parametrize("command", ["echo found", ""])
def test_a_one_time_wake_that_was_stopped_and_let_go_on_still_starts(looks, command):
    client, user = person()
    task, wake = once_wake(client, user, command)
    with connection() as db:
        db.execute("""INSERT INTO code_native_turns(task_id,entry_id,owner_id,entry_revision,mode,session_id,contract_hash)
                      VALUES(%s,%s,%s,1,'plan','ses_gone',decode(repeat('00',32),'hex'))""",
                   (task["conversation_id"], uuid4(), user["id"]))
    due(wake)
    assert not settle(looks, wake)["enabled"]
    with connection() as db:
        db.execute("DELETE FROM code_native_turns WHERE task_id=%s", (task["conversation_id"],))
    client.patch(f"/api/routines/{wake['id']}", json={"enabled": True, "revision": stored(wake["id"])["revision"]}).raise_for_status()
    run, = until_run(looks, wake)
    assert stored(wake["id"])["ended"] and "Tell her the price." in run["prompt"]


@pytest.mark.parametrize("what", ["routine", "wake"])
def test_let_go_on_again_the_failures_count_anew(looks, what):
    client, user = person()
    if what == "routine":
        row = checked(client, "exit 3")
    else:
        task = running(client, user)
        row = invoke(task, "lumen_wake", {"action": "set", "titel": "Page", "auftrag": "Look.", "every": {"minutes": 60},
                                          "check_command": "exit 3"})
        finish(task)
    with connection() as db:
        db.execute("""UPDATE routines SET check_last='{"at":"2026-01-01T00:00:00Z","outcome":"failed","reason":"x",
                      "failures":11,"since":"2026-01-01T00:00:00Z"}' WHERE id=%s""", (row["id"],))
    due(row)
    assert not settle(looks, row)["enabled"] and len(notices(user)) == 1
    client.patch(f"/api/routines/{row['id']}", json={"enabled": True, "revision": stored(row["id"])["revision"]}).raise_for_status()
    # What it last did stays to be seen; only the count starts over.
    assert stored(row["id"])["check_last"]["outcome"] == "failed"
    due(row)
    after = settle(looks, row)
    assert after["enabled"] and after["check_last"]["failures"] == 1 and len(notices(user)) == 2


def test_the_one_notice_shows_the_end_of_what_a_failed_command_said(looks):
    client, user = person()
    row = checked(client, "printf 'x%.0s' $(seq 5000); printf '\\na\\0b\\n'; echo 'Could not resolve host' >&2; exit 6")
    after = settle(looks, row)
    notice, = notices(user)
    assert notice["body"].startswith("Der Befehl endete mit Fehler 6.\n"), notice
    assert notice["body"].endswith("Could not resolve host") and len(notice["body"]) <= 2000
    # Only the notice has it: the server keeps no output, and what Lumen lists says the reason alone.
    assert after["check_last"]["reason"] == "Der Befehl endete mit Fehler 6."


def test_the_texts_say_that_nothing_new_ends_with_zero_too():
    for name in ("lumen_wake", "lumen_routine_prepare"):
        assert "exit 0" in json.dumps(tool_dispatch.TOOLS[name]), name


def listed(client, row):
    entry, = [r for r in client.get("/api/routines").json() if r["id"] == str(row["id"])]
    return entry


def test_waiting_for_the_start_is_not_looking_and_a_click_starts_at_once(looks):
    client, user = person()
    row = checked(client, "sleep 1; echo found")
    _run("routines", {"operation": "tick", "places": 1}, mode="routine-jobs")
    edit(running(client, user), made(client, enabled=False), run=True)
    client.put("/api/automation-budget", json={"revision": 0, "limit": 1}).raise_for_status()
    time.sleep(1.5)
    _run("routines", {"operation": "tick", "places": 1}, mode="routine-jobs")
    assert stored(row["id"])["check_pending"]["after"] and runs(row) == []
    shown = listed(client, row)
    assert not shown["looking"] and shown["waiting"] and shown["check_last"]["outcome"] == "news", shown
    by_hand(client, row)
    settle(looks, row)
    task, = runs(row)
    assert task["manual_run"] and task["prompt"].endswith('{"data":{"ausgabe":"found"},"event":"nachsehen"}')
    assert not listed(client, row)["waiting"]


def test_an_open_range_waits_for_the_look_and_goes_along_with_what_it_finds(looks):
    client, user = person()
    # Prints at its first and at its fourth look.
    command = "n=$(cat ~/.lumen-keep/n 2>/dev/null || echo 0); echo $((n+1)) > ~/.lumen-keep/n; case $n in 0|3) echo found-$n;; esac"
    row = checked(client, command, only_new=True)
    with connection() as db:
        db.execute("""INSERT INTO events(data_owner,kind,payload) VALUES(%s,'file.created','{"id":"came"}')""", (user["data_owner"],))
    settle(looks, row)
    first, = runs(row)
    assert "found-0" in first["prompt"] and '"came"' in first["prompt"]
    with connection() as db:
        db.execute("UPDATE tasks SET state='failed',lease_until=NULL WHERE id=%s", (first["id"],))
    for _ in range(2):  # it finds nothing: no run, whatever is still open
        due(row)
        settle(looks, row)
        assert len(runs(row)) == 1
    due(row)
    settle(looks, row)
    second = runs(row)[1]
    assert "found-3" in second["prompt"] and '"came"' in second["prompt"] and second["rerun_of"] == first["id"]
