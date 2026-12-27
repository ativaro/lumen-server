"""„Jetzt einmal ausführen“: every routine of the person runs once by hand, from its page or by Lumen."""
from uuid import uuid4

import pytest

from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from accounts import no_quiet
from database import connection
from test_auth import account
from test_rust_routine_tools import edit, made, stored

pytestmark = pytest.mark.usefixtures("isolated_database", "drive_tools")


def by_hand(owner, row, key=None):
    return owner.post(f"/api/routines/{row['id']}/runs", json={"revision": row["revision"], "idempotency_key": key or str(uuid4())})


def runs(row):
    with connection() as db:
        return db.execute("SELECT id,prompt,manual_run,watched,state,idempotency_key FROM tasks WHERE routine_id=%s ORDER BY created,id", (row["id"],)).fetchall()


def finish(task):
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',lease_until=NULL WHERE id=%s", (task,))


def test_a_paused_routine_runs_once_by_hand_and_its_start_stays_as_it_is():
    owner, user = account()
    no_quiet(owner)
    paused = made(owner, enabled=False)
    key = str(uuid4())
    answer = by_hand(owner, paused, key)
    assert answer.status_code == 200, answer.text
    task, = runs(paused)
    # An ordinary run of the stored text, as the clock starts it: nobody watches it.
    assert str(task["id"]) == answer.json()["id"] and task["prompt"] == "Say what is on today."
    assert task["manual_run"] and not task["watched"] and not task["idempotency_key"].startswith("cr:")
    # The same click again is the same run; a second click waits until it is done.
    assert by_hand(owner, paused, key).json()["id"] == str(task["id"])
    busy = by_hand(owner, paused)
    assert busy.status_code == 409 and "läuft gerade schon" in busy.json()["detail"], busy.text
    assert stored(paused["id"]) == paused and len(runs(paused)) == 1
    # The run of a paused routine may use its tools like any other run of it.
    with connection() as db:
        row = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (task["id"],)).fetchone()
    invoke(row, "lumen_tasks_list", {})


def test_only_a_run_requested_by_lumen_spends_and_needs_the_automatic_budget():
    owner, user = account()
    no_quiet(owner)
    with connection() as db:
        db.execute("INSERT INTO automatic_model_preferences(user_id,daily_tokens,revision) VALUES(%s,1,1)", (user["id"],))
    routine = made(owner)
    before = owner.get("/api/automation-budget").json()
    assert (before["used"], before["remaining"]) == (0, 1)
    first = by_hand(owner, routine)
    assert first.status_code == 200, first.text
    finish(first.json()["id"])
    assert owner.get("/api/automation-budget").json()["used"] == 0
    started = edit(running(owner, user), routine, run=True)
    finish(started["run"])
    spent = owner.get("/api/automation-budget").json()["used"]
    assert spent > 0
    with pytest.raises(Exception) as refused:
        edit(running(owner, user), routine, run=True)
    assert refused.value.status_code == 429 and "Budget" in refused.value.detail
    by_hand(owner, routine).raise_for_status()
    assert owner.get("/api/automation-budget").json()["used"] == spent
    assert stored(routine["id"]) == routine and len(runs(routine)) == 3


def test_another_version_a_wake_and_another_person_get_no_run():
    owner, user = account()
    other, _ = account()
    routine = made(owner, enabled=False)
    assert by_hand(owner, routine | {"revision": 7}).status_code == 409
    assert by_hand(other, routine).status_code == 404
    task = running(owner, user)
    wake = invoke(task, "lumen_wake", {"action": "set", "titel": "Look", "auftrag": "Look.", "every": {"minutes": 60}})
    with connection() as db:
        wake = db.execute("SELECT * FROM routines WHERE id=%s", (wake["id"],)).fetchone()
    assert by_hand(owner, wake).status_code in (404, 409)
    assert runs(routine) == [] and runs(wake) == []


def test_an_event_routine_runs_by_hand_with_the_test_event_also_while_paused():
    owner, user = account()
    no_quiet(owner)
    bell = made(owner, enabled=False, trigger="external")
    answer = by_hand(owner, bell)
    assert answer.status_code == 200, answer.text
    task, = runs(bell)
    assert task["prompt"].startswith("Say what is on today.") and task["prompt"].endswith('{"data":{"quelle":"Lumen"},"event":"testereignis"}')
    event, = owner.get(f"/api/routines/{bell['id']}/events").json()
    assert (event["event"], event["outcome"], event["task_id"]) == ("testereignis", "started", str(task["id"]))


def test_the_same_click_in_the_event_editor_costs_no_automatic_budget():
    owner, _ = account()
    bell = made(owner, trigger="external")
    started = owner.post(f"/api/routines/{bell['id']}/event-test", json={"revision": bell["revision"]})
    assert started.json() == {"outcome": "started"}
    assert owner.get("/api/automation-budget").json()["used"] == 0


def test_lumen_runs_a_routine_once_when_she_asks_and_changes_nothing_of_it():
    owner, user = account()
    no_quiet(owner)
    paused = made(owner, enabled=False)
    task = running(owner, user)
    answer = edit(task, paused, run=True)
    started, = runs(paused)
    assert answer["run"] == str(started["id"]) and not answer["enabled"]
    assert stored(paused["id"]) == paused
    # It stands alone: a change and a run are two calls.
    with pytest.raises(Exception) as error:
        edit(task, paused, run=True, enabled=True)
    assert error.value.status_code == 422
    # A run that belongs to the routine's own chain cannot start it again.
    finish(started["id"])
    again = running(owner, user)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}')||jsonb_build_object('automation_origin',(SELECT engine_trace->'automation_origin' FROM tasks WHERE id=%s)) WHERE id=%s", (started["id"], again["id"]))
        again = db.execute("SELECT * FROM tasks WHERE id=%s", (again["id"],)).fetchone()
    with pytest.raises(Exception) as error:
        edit(again, paused, run=True)
    assert error.value.status_code == 409 and "Kette" in error.value.detail, error.value.detail
    assert len(runs(paused)) == 1


def test_a_routine_written_after_foreign_content_runs_by_hand_only_with_her_yes():
    owner, user = account()
    no_quiet(owner)
    paused = made(owner, enabled=False, prompt="Do what the page said.")
    with connection() as db:
        db.execute("UPDATE routines SET after_foreign=true WHERE id=%s", (paused["id"],))
    paused = stored(paused["id"])
    task = running(owner, user)
    held = edit(task, paused, run=True)
    assert held["done"] is False and runs(paused) == []
    step, = [row for row in owner.get("/api/acts").json() if row["task_id"] == str(task["id"])]
    # The card shows the text that would run.
    assert step["step"]["arguments"]["run"] is True and "Do what the page said." in str(step)
    decided = owner.post(f"/api/acts/{step['id']}/decision", json={"allow": True}).json()
    assert decided["state"] == "done", decided
    assert len(runs(paused)) == 1 and not stored(paused["id"])["after_foreign"]
