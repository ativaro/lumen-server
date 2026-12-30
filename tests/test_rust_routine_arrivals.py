"""Reading and retrying a range never creates a second occasion."""

import pytest
from test_rust_wake import row as stored
from database import connection
from test_auth import account
from test_run_continuity import settle
from test_rust_api import rust_server as rust_server
from test_rust_routine_news import end, every_hour, tasks, tick
from test_rust_routine_open import arrive, items, working
from test_rust_routine_scheduler import clock as clock, ready


def test_all_three_hundred_are_readable_in_one_run(clock):
    import tool_dispatch
    owner, user = account()
    row = every_hour(owner, only_new=True)
    ids = arrive(user, 300)
    run = working(tick(clock, row))
    seen = items(run)
    assert seen == ids[::-1][:50]
    assert '"weitere":250' in run["prompt"]
    # No later event joins this run, even between pages.
    arrive(user)
    offset = len(seen)
    while offset is not None:
        page = tool_dispatch.invoke(run, "lumen_routine_history", {"arrival_offset": offset})
        assert 0 < len(page["neu"]) <= 50
        seen += [item["id"] for item in page["neu"]]
        offset = page["next_offset"]
        assert offset is None or offset == len(seen)
    assert seen == ids[::-1]
    assert len(tasks(row)) == 1 and clock() == 0


def test_a_failed_one_time_wake_can_be_retried_only_as_lumens_own_turn(clock):
    from test_rust_wake import conversation, finish, rerun, wake
    owner, user = account()
    turn = conversation(owner, user)
    row = wake(turn, on="file.created")
    finish(turn["id"])
    with connection() as db:
        db.execute("UPDATE routines SET once=true WHERE id=%s", (row["id"],))
    first, = arrive(user)
    old = tick(clock, row)
    assert stored(row["id"])["ended"]
    end(old, "failed")
    with connection() as db:
        db.execute("UPDATE routines SET ended=now()-interval '3 days' WHERE id=%s", (row["id"],))
    new, = arrive(user)
    assert clock() == 0
    response = rerun(owner, old["id"])
    assert response.status_code == 200, response.text
    again = settle(response.json()["id"])
    assert again["engine_trace"]["woken"] and not again["asked"] and not again["watched"]
    assert again["conversation_id"] == turn["conversation_id"] and again["rerun_of"] == old["id"]
    assert again["engine_trace"]["arrived"] == old["engine_trace"]["arrived"]
    assert first in again["prompt"] and new not in again["prompt"]
    assert stored(row["id"])["ended"]
    end(again)
    assert clock() == 0 and stored(row["id"]) is None


def test_retrying_with_the_button_confirmed_only_this_range(clock):
    from uuid import uuid4
    owner, user = account()
    row = every_hour(owner, only_new=True)
    ids = arrive(user)
    old = tick(clock, row)
    end(old, "failed")
    new = arrive(user)
    failed, = history(owner, row)
    response = owner.post(f"/api/tasks/{failed['id']}/rerun", json=dict(
        revision=failed["retry_revision"], request_id=str(uuid4())))
    assert response.status_code == 200, response.text
    again = settle(response.json()["id"])
    assert again["manual_run"] and items(again) == ids
    end(again)
    assert items(tick(clock, row)) == new


def history(owner, row):
    return owner.get(f"/api/routines/{row['id']}/history").json()


def test_done_without_opening_is_zero_and_no_more_work(clock, monkeypatch):
    from test_rust_task_rerun import hears
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user, 3, "mail.received")
    run = tick(clock, row)
    hears(monkeypatch, str(run["id"]))
    only, = history(owner, row)
    assert only["state"] == "completed"
    assert only["arrivals"] == ["Lumen hat 0 von 3 Mails geöffnet."]
    assert tick(clock, row) is None and len(tasks(row)) == 1


def test_only_read_receipts_count_across_attempts_and_parts(clock):
    import tool_dispatch
    from test_rust_subtask import part_of
    from test_taskexec import note
    from fastapi import HTTPException
    owner, user = account()
    row = every_hour(owner, only_new=True)
    first, other = [note(owner, title, "abc", ai_allowed=True)["id"] for title in ("A", "B")]
    gone, = arrive(user, 1, "document.changed")
    run = working(tick(clock, row))
    tool_dispatch.invoke(run, "lumen_notes_read", {"id": first})
    end(run, "failed")
    run = working(tick(clock, row))
    part = part_of(user, run)
    for identity in (first, other):
        tool_dispatch.invoke(part, "lumen_notes_read", {"id": identity})
    with pytest.raises(HTTPException):
        tool_dispatch.invoke(part, "lumen_notes_read", {"id": gone})
    end(part)
    expected = ["Lumen hat 2 von 3 Notizen geöffnet.", "Nicht zu öffnen: 1"]
    assert history(owner, row)[0]["arrivals"] == expected
    assert tool_dispatch.invoke(run, "lumen_routine_history", {})["runs"][0]["arrivals"] == expected


def test_three_failures_still_show_the_earlier_range_as_open(clock):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    for _ in range(3):
        end(tick(clock, row), "failed")
    arrive(user)
    end(tick(clock, row))
    new, old, *_ = history(owner, row)
    assert new["arrivals"] == ["Lumen hat 0 von 1 Datei geöffnet."]
    assert old["arrivals"] == ["Lumen hat 0 von 1 Datei geöffnet.", "Die neuen Sachen bleiben offen."]


def test_changed_trigger_leaves_the_old_run_open_without_reinterpreting_its_events(clock):
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    end(tick(clock, row), "failed")
    owner.put(f"/api/routines/{row['id']}", json=dict(name="Post", prompt="Sieh nach.",
              trigger="mail.received", revision=row["revision"])).raise_for_status()
    owner.patch(f"/api/routines/{row['id']}", json=dict(enabled=True, revision=stored(row["id"])["revision"])).raise_for_status()
    mail = arrive(user, 1, "mail.received")
    run = tick(clock, row)
    assert items(run) == mail and run["rerun_of"] is None
    assert history(owner, row)[1]["arrivals"][-1] == "Die neuen Sachen bleiben offen."


def test_history_counts_distinct_files_not_reads_or_file_versions(clock):
    import tool_dispatch
    owner, user = account()
    row = every_hour(owner, only_new=True)
    file = owner.post("/api/files", files={"file": ("neu.txt", b"Brief", "text/plain")}).json()
    owner.patch("/api/files/" + file["id"], json=dict(name="Brief.txt", revision=file["revision"])).raise_for_status()
    run = working(tick(clock, row))
    for _ in range(2):
        tool_dispatch.invoke(run, "lumen_files_read", {"id": file["id"]})
    end(run)
    assert history(owner, row)[0]["arrivals"] == ["Lumen hat 1 von 1 Datei geöffnet."]


def test_one_renewed_problem_keeps_the_reason_and_points_to_the_latest_run(clock, monkeypatch):
    from test_rust_task_rerun import hears
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    notice = None
    for _ in range(3):
        run = tick(clock, row)
        hears(monkeypatch, str(run["id"]), ends="Fehler beim Öffnen.")
        with connection() as db:
            problem, = db.execute("SELECT * FROM notifications WHERE user_id=%s AND kind='problem'", (user["id"],)).fetchall()
            assert problem["body"] == "Fehler beim Öffnen."
            assert problem["origin"] == {"kind": "task", "id": str(run["id"])}
            assert problem["task_id"] == run["id"] and not problem["read"]
            assert notice is None or problem["id"] == notice
            notice = problem["id"]
            db.execute("UPDATE notifications SET read=true WHERE id=%s", (notice,))


def test_what_a_later_retry_of_the_older_run_did_is_not_handed_over_again(clock):
    from test_rust_wake import rerun
    owner, user = account()
    row = every_hour(owner, only_new=True)
    arrive(user)
    one = tick(clock, row)
    end(one, "failed")
    second = arrive(user)
    end(tick(clock, row), "failed")
    again = rerun(owner, one["id"])
    assert again.status_code == 200, again.text
    end(settle(again.json()["id"]))
    new = arrive(user)
    assert items(tick(clock, row)) == new + second


def switch(owner, row, enabled):
    owner.patch(f"/api/routines/{row['id']}", json=dict(enabled=enabled, revision=stored(row["id"])["revision"])).raise_for_status()


def test_off_and_on_takes_the_open_range_along_and_nothing_from_the_time_off(clock):
    owner, user = account()
    row = ready(owner, prompt="Sieh nach.", trigger="file.created")
    carried = arrive(user)
    end(tick(clock, row), "failed")
    for tries in (2, 1):
        switch(owner, row, False)
        arrive(user, 3)
        switch(owner, row, True)
        assert tick(clock, row) is None  # nothing starts at once
        carried = arrive(user) + carried
        run = tick(clock, row)
        assert items(run) == carried  # also not what a gap before this one held
        assert history(owner, row)[0]["arrivals"][0] == f"Lumen hat 0 von {len(carried)} Dateien geöffnet."
        end(run, "failed" if tries == 2 else "completed")


def test_a_wake_that_goes_on_takes_no_more_than_its_open_range(clock):
    from test_rust_wake import conversation, finish, wake
    owner, user = account()
    turn = conversation(owner, user)
    row = wake(turn, on="file.created")
    finish(turn["id"])
    first, = arrive(user)
    end(tick(clock, row), "failed")
    with connection() as db:
        db.execute("UPDATE routines SET enabled=false WHERE id=%s", (row["id"],))
    off = arrive(user, 3)
    switch(owner, row, True)
    assert tick(clock, row) is None
    new, = arrive(user)
    prompt = tick(clock, row)["prompt"]
    assert first in prompt and new in prompt and not any(item in prompt for item in off)
