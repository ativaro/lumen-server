"""An ordinary start carries unconfirmed arrivals, never another model run of its own."""
from uuid import uuid4

import pytest

import native_worker
from database import connection
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import rust_server as rust_server
from test_rust_routine_news import end, every_hour, news, tasks, tick
from test_rust_routine_scheduler import clock as clock, ready
from test_rust_wake import row as stored
from test_run_continuity import settle


def arrive(user, count=1, kind="file.created"):
    ids = [str(uuid4()) for _ in range(count)]
    with connection() as db:
        db.execute("INSERT INTO events(data_owner,kind,payload) SELECT %s,%s,jsonb_build_object('id',i) FROM unnest(%s::text[]) i",
                   (user["data_owner"], kind, ids))
    return ids


def items(run):
    return [item["id"] for item in news(run)]


@pytest.mark.parametrize("scheduled", [True, False])
def test_only_the_next_ordinary_start_carries_the_unfinished_range(clock, scheduled):
    owner, user = account()
    row = every_hour(owner, only_new=True) if scheduled else ready(owner, prompt="Sieh nach.", trigger="file.created")
    first = arrive(user)
    one = tick(clock, row)
    end(one, "failed")
    assert clock() == 0
    more = arrive(user)
    two = tick(clock, row)
    assert items(two) == more + first
    assert two["rerun_of"] == one["id"]
    assert two["engine_trace"]["arrived"] == {"from": row["last_event"], "until": stored(row["id"])["last_event"]}
    end(two)
    assert tick(clock, row) is None
    last = arrive(user)
    assert items(tick(clock, row)) == last


def test_a_fourth_start_leaves_three_failures_behind(clock):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    seen = []
    for _ in range(3):
        seen = arrive(user) + seen
        run = tick(clock, row)
        assert items(run) == seen
        end(run, "failed")
    # The fourth start is the ordinary one after a failure and leaves the three tries behind.
    fourth = tick(clock, row)
    assert fourth["rerun_of"] is None and "arrived" not in fourth["engine_trace"]
    end(fourth)
    fresh = arrive(user)
    assert items(tick(clock, row)) == fresh
    assert tasks(row)[2]["engine_trace"]["arrived"]["from"] == row["last_event"]


@pytest.mark.parametrize("reason", ["auth", "quota", "busy", "model", "setup", "over", "revoked", "steps", "tokens"])
def test_failure_class_not_the_display_text_decides_what_moves_on(clock, reason):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    first = arrive(user)
    for _ in range(1 if reason in ("steps", "tokens") else 3):
        run = tick(clock, row)
        end(run, "failed")
        with connection() as db:
            db.execute("UPDATE tasks SET engine_trace=engine_trace||jsonb_build_object('failure',%s::text),error='X' WHERE id=%s", (reason, run["id"]))
    new = arrive(user)
    run = tick(clock, row)
    assert items(run) == (new if reason in ("steps", "tokens") else new + first)
    assert "arrived" in run["engine_trace"]


@pytest.mark.parametrize("edit", [True, False])
def test_a_change_during_execution_does_not_count(clock, monkeypatch, edit):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    first = arrive(user)
    run = tick(clock, row)
    path = "/api/routines/" + str(row["id"])

    def script(task, context, check, progress):
        if edit:
            owner.put(path, json=dict(name="Edited", prompt="Sieh nach.", trigger="interval", interval_minutes=60,
                                      only_new=True, revision=row["revision"])).raise_for_status()
        else:
            owner.patch(path, json=dict(enabled=False, revision=row["revision"])).raise_for_status()
        check()
        return "Done"

    monkeypatch.setattr(native_worker, "run", script)
    native_worker.execute(str(run["id"]))
    after = settle(run["id"])
    assert after["state"] in ("failed", "cancelled")
    assert after["engine_trace"]["failure"] == "revoked"
    arrive(user)  # while it is off: an edit and a pause both switch it off
    current = stored(row["id"])
    assert not current["enabled"]
    owner.patch(path, json=dict(enabled=True, revision=current["revision"])).raise_for_status()
    new = arrive(user)
    assert items(tick(clock, row)) == new + first


def test_a_legacy_start_is_a_boundary_even_after_a_rollback(clock):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    old = tick(clock, row)
    end(old, "failed")
    assert old["engine_trace"]["arrived"]["until"] == stored(row["id"])["last_event"]
    native_worker.running_task(user, routine_id=row["id"], routine_revision=row["revision"], state="completed", watched=False)
    new = arrive(user)
    assert items(tick(clock, row)) == new


def working(run):
    with connection() as db:
        return db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",
                          (run["id"],)).fetchone()


def propose(run):
    import tool_dispatch
    return tool_dispatch.invoke(run, "lumen_inbox_task_create", {"title": "Zähler ablesen"})


def allow(owner, offer):
    response = owner.post("/api/acts/" + offer["act"] + "/decision", json={"allow": True})
    assert response.json()["state"] == "done", response.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM inbox_tasks").fetchone()["n"] == 1


def test_an_open_card_keeps_its_own_range(clock, inbox_target):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    run = working(tick(clock, row))
    offer = propose(run)
    end(run, "failed")
    # The ordinary start after a failure takes nothing of the card's range.
    empty = tick(clock, row)
    assert empty["rerun_of"] is None and "arrived" not in empty["engine_trace"]
    end(empty)
    more = arrive(user)
    next_run = tick(clock, row)
    assert items(next_run) == more and next_run["rerun_of"] is None
    allow(owner, offer)


@pytest.mark.parametrize("state", ["waiting_device", "paused", "cancelled"])
def test_a_device_wait_holds_the_routine_but_a_pause_or_a_stop_only_its_run(clock, state):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    run = tick(clock, row)
    end(run, state)
    new = arrive(user)
    next_run = tick(clock, row)
    if state == "waiting_device":
        assert next_run is None
    else:
        assert items(next_run) == new
        assert next_run["engine_trace"]["arrived"]["from"] == run["engine_trace"]["arrived"]["until"]


def test_an_open_card_of_her_own_retry_keeps_the_range(clock, inbox_target):
    from test_rust_wake import rerun
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    first = tick(clock, row)
    end(first, "failed")
    again = working(rerun(owner, first["id"]).json())
    propose(again)
    end(again, "failed")
    new = arrive(user)
    run = tick(clock, row)
    assert items(run) == new and run["rerun_of"] is None


def test_a_range_too_slow_to_read_stays_open_and_the_routine_still_starts(clock):
    owner, user = account()
    row = ready(owner, prompt="Sieh nach.", trigger="file.created")
    old, = arrive(user)
    one = tick(clock, row)
    end(one, "failed")
    with connection() as db:
        # Reading that one old event now takes longer than the server gives a statement.
        db.execute(f"CREATE POLICY slow_to_read ON events AS RESTRICTIVE FOR SELECT TO lumen_app USING (payload->>'id' IS DISTINCT FROM '{old}' OR pg_sleep(8)::text='x')")
    new = arrive(user)
    run = tick(clock, row)
    assert run and items(run) == new and run["rerun_of"] is None
    with connection() as db:
        before = db.execute("SELECT state,engine_trace FROM tasks WHERE id=%s", (one["id"],)).fetchone()
    assert before["state"] == "failed" and before["engine_trace"]["arrived"] == one["engine_trace"]["arrived"]
    # Her page of the routine still loads: the run is there, to try again, without its numbers.
    seen = owner.get(f"/api/routines/{row['id']}/history")
    assert seen.status_code == 200, seen.text
    past = {entry["id"]: entry for entry in seen.json()}
    assert past[str(one["id"])]["arrivals"] == ["Die neuen Sachen bleiben offen."]
    assert "retry_revision" in past[str(one["id"])] and str(run["id"]) in past


@pytest.mark.parametrize("gone", [False, True])
def test_a_note_taken_off_the_routine_stays_out_of_the_run_that_takes_over(clock, monkeypatch, gone):
    owner, user = account()
    note = owner.post("/api/documents", json=dict(title="Zettel", body="Die Zahl ist 4711.", ai_allowed=True)).json()
    row = every_hour(owner, only_new=True, source_ids=[note["id"]])
    told = []

    def model(task, context, check, progress):
        check()
        told.append(context)
        return "Nichts zu tun."

    monkeypatch.setattr(native_worker, "run", model)
    first = arrive(user)
    one = tick(clock, row)
    native_worker.execute(str(one["id"]))
    assert "4711" in told[0]
    end(one, "failed")
    # She takes the note off the routine, in one case also deletes it, and switches the routine on again.
    path = "/api/routines/" + str(row["id"])
    owner.put(path, json=dict(name="Clock fixture", prompt="Sieh nach.", trigger="interval", interval_minutes=60,
                              only_new=True, source_ids=[], revision=stored(row["id"])["revision"])).raise_for_status()
    owner.patch(path, json=dict(enabled=True, revision=stored(row["id"])["revision"])).raise_for_status()
    if gone:
        owner.delete(f"/api/documents/{note['id']}", params=dict(revision=note["revision"])).raise_for_status()
    new = arrive(user)
    two = tick(clock, row)
    assert two["rerun_of"] == one["id"] and items(two) == new + first
    native_worker.execute(str(two["id"]))
    after = settle(two["id"])
    assert after["state"] == "completed", after["error"]
    assert "4711" not in told[1]
