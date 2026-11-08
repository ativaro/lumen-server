"""Atomic native observation completion through the signed worker entry point."""

import json

import pytest
from fastapi import HTTPException

from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from test_rust_watch_jobs import probe as probe
from test_project_watch import setup_watch, output
from server.db import connection
from server.rust_tools import _run


def pending(probe):
    client, user, project, _, note, routine = setup_watch()
    identity = probe(routine)
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",
            (identity,),
        ).fetchone()
    return client, user, project, note, routine, task


def complete(task, result):
    return _run(
        "routines",
        dict(operation="complete", task=str(task["id"]), generation=task["generation"], result=result),
        mode="routine-jobs",
    )


def test_native_completion_commits_one_result_finding_and_notice(probe):
    client, _, _, note, routine, task = pending(probe)
    value = output(note)
    assert complete(task, value) == {"completed": True}
    with connection() as db:
        saved = db.execute("SELECT state,artifact_id FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert saved["state"] == "completed" and saved["artifact_id"]
        assert (
            db.execute(
                "SELECT count(*) n FROM routine_findings WHERE routine_id=%s", (routine["id"],)
            ).fetchone()["n"]
            == 1
        )
        assert (
            db.execute("SELECT count(*) n FROM notifications WHERE task_id=%s", (task["id"],)).fetchone()["n"]
            == 1
        )
        events = db.execute("SELECT count(*) n FROM events").fetchone()["n"]
    assert complete(task, value) == {"completed": True}
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events").fetchone()["n"] == events
        assert db.execute("SELECT count(*) n FROM files WHERE purpose='task_result'").fetchone()["n"] == 1
    feed = client.get("/api/notifications/feed?view=proactive").json()["items"]
    assert len(feed) == 1 and feed[0]["evidence"][0]["quote"] == note["body"]


@pytest.mark.parametrize("fault", ["quote", "source", "routine", "lease"])
def test_rejected_completion_publishes_nothing(probe, fault):
    _, _, _, note, routine, task = pending(probe)
    value = json.loads(output(note))
    if fault == "quote":
        value["findings"][0]["evidence"][0]["quote"] = "Invented source statement."
    else:
        with connection() as db:
            if fault == "source":
                db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
            elif fault == "routine":
                db.execute("UPDATE routines SET revision=revision+1 WHERE id=%s", (routine["id"],))
            else:
                db.execute(
                    "UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],)
                )
    with pytest.raises(HTTPException):
        complete(task, json.dumps(value))
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "running"
        )
        for table in ("routine_findings", "notifications", "files"):
            assert db.execute("SELECT count(*) n FROM " + table).fetchone()["n"] == 0


def test_concurrent_delivery_and_conflicting_replay(probe):
    from concurrent.futures import ThreadPoolExecutor

    _, _, _, note, _, task = pending(probe)
    value = output(note)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: complete(task, value), range(2)))
    assert results == [{"completed": True}] * 2
    with pytest.raises(HTTPException) as denied:
        complete(task, json.dumps({**json.loads(value), "summary": "A different completion"}))
    assert denied.value.status_code == 409
    with connection() as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM events WHERE kind='task.completed' AND payload->>'id'=%s",
                (str(task["id"]),),
            ).fetchone()["n"]
            == 1
        )
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 1


@pytest.mark.parametrize("alter", ["body", "missing_hash", "expired", "extra_field"])
def test_completion_body_is_bound_to_the_worker_ticket(probe, rust_server, alter):
    from hashlib import sha256
    import time
    from server.service_access import service_cipher

    _, _, _, note, _, task = pending(probe)
    body = json.dumps({"result": output(note)}).encode()
    metadata = dict(
        purpose="routine-job",
        operation="complete",
        task=str(task["id"]),
        generation=task["generation"],
        content_sha256=sha256(body).hexdigest(),
    )
    if alter == "missing_hash":
        metadata.pop("content_sha256")
    if alter == "extra_field":
        metadata["actor_id"] = str(task["actor_id"])
    cipher = service_cipher()
    ticket = (
        cipher.encrypt_at_time(json.dumps(metadata).encode(), int(time.time()) - 120)
        if alter == "expired"
        else cipher.encrypt(json.dumps(metadata).encode())
    ).decode()
    response = rust_server.post(
        "/api/internal/routine-job",
        headers={"Authorization": "Bearer " + ticket},
        content=body + b" " if alter == "body" else body,
    )
    assert response.status_code == 403
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "running"
        )
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 0


def test_progress_fingerprint_preserves_existing_loop_evidence(probe, drive_tools):
    from hashlib import sha256
    from server.project_watch import parse

    _, _, _, note, _, task = pending(probe)
    raw = output(note)
    value = json.loads(raw)
    value["findings"][0]["due"] = "2026-12-09T12:00:00.123456+01:00"
    evaluation = parse(json.dumps(value), [dict(note, kind="note")])
    expected = sorted(
        (f.key, str(f.due), sorted((str(e.id), e.revision) for e in f.evidence)) for f in evaluation.findings
    )
    complete(task, json.dumps(value))
    with connection() as db:
        trace = db.execute("SELECT engine_trace FROM tasks WHERE id=%s", (task["id"],)).fetchone()[
            "engine_trace"
        ]
    assert trace["watch_progress"] == sha256(json.dumps([expected, []]).encode()).hexdigest()


def test_late_database_failure_rolls_back_and_retry_reuses_artifact(probe):
    _, _, _, note, _, task = pending(probe)
    with connection() as db:
        db.execute(
            "CREATE FUNCTION test_completion_failure() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN RAISE EXCEPTION 'Synthetic notification failure' USING ERRCODE='22012'; END $f$"
        )
        db.execute(
            "CREATE TRIGGER test_completion_failure BEFORE INSERT ON notifications FOR EACH ROW EXECUTE FUNCTION test_completion_failure()"
        )
    try:
        with pytest.raises(HTTPException) as failure:
            complete(task, output(note))
        assert failure.value.status_code == 503
        with connection() as db:
            assert (
                db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]
                == "running"
            )
            for name in ("files", "routine_findings", "notifications"):
                assert db.execute("SELECT count(*) n FROM " + name).fetchone()["n"] == 0
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER test_completion_failure ON notifications")
            db.execute("DROP FUNCTION test_completion_failure()")
    assert complete(task, output(note)) == {"completed": True}
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files WHERE purpose='task_result'").fetchone()["n"] == 1


@pytest.mark.parametrize("role", [None, "reader"])
def test_completion_cannot_outlive_project_membership(probe, role):
    from test_auth import account

    owner, _ = account()
    client, user, project, _, note, routine = setup_watch(owner=owner)
    identity = probe(routine)
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",
            (identity,),
        ).fetchone()
        if role is None:
            db.execute(
                "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
                (project, user["id"]),
            )
        else:
            db.execute(
                "UPDATE project_collection_members SET role=%s WHERE project_id=%s AND user_id=%s",
                (role, project, user["id"]),
            )
    with pytest.raises(HTTPException):
        complete(task, output(note))
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (identity,)).fetchone()["state"] == "running"
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 0


def fail(task, message):
    return _run(
        "routines",
        dict(operation="fail", task=str(task["id"]), generation=task["generation"], error=message),
        mode="routine-jobs",
    )


def test_native_failure_commits_once_and_does_not_reopen_read_problem(probe):
    _, _, _, _, routine, task = pending(probe)
    assert fail(task, "Synthetic source failure.") == {"failed": True}
    with connection() as db:
        row = db.execute("SELECT id FROM notifications").fetchone()
        assert row
        db.execute("UPDATE notifications SET read=true WHERE id=%s", (row["id"],))
        assert db.execute("SELECT state,error FROM tasks WHERE id=%s", (task["id"],)).fetchone() == dict(
            state="failed", error="Synthetic source failure."
        )
    assert fail(task, "Synthetic source failure.") == {"failed": True}
    retry = probe(routine)
    with connection() as db:
        next_task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",
            (retry,),
        ).fetchone()
    assert fail(next_task, "Synthetic source failure.") == {"failed": True}
    with connection() as db:
        rows = db.execute("SELECT id,read,task_id FROM notifications").fetchall()
        assert len(rows) == 1 and rows[0]["read"] and rows[0]["task_id"] == next_task["id"]


def test_failure_cannot_overwrite_completed_or_new_generation(probe):
    _, _, _, note, _, task = pending(probe)
    complete(task, output(note))
    assert fail(task, "Late error.") == {"failed": False}
    with connection() as db:
        assert (
            db.execute("SELECT state,error FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"]
            == "completed"
        )


def test_failure_with_old_generation_cannot_touch_new_run(probe):
    _, _, _, _, _, task = pending(probe)
    with connection() as db:
        db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
    assert fail(task, "Old generation failure.") == {"failed": False}
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "running"
        )
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 0


def test_disabled_account_stops_failed_job_without_notifying(probe):
    _, user, _, _, _, task = pending(probe)
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    assert fail(task, "Account stopped.") == {"failed": True}
    assert fail(task, "Account stopped.") == {"failed": True}
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "failed"
        )
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 0


def test_failure_entry_does_not_change_an_ordinary_running_task(probe):
    from test_auth import account
    from uuid import uuid4

    client, _ = account()
    task = client.post(
        "/api/tasks", json={"prompt": "Ordinary request", "idempotency_key": str(uuid4())}
    ).json()
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",
            (task["id"],),
        ).fetchone()
    assert fail(task, "Not an observation.") == {"failed": False}
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "running"
        )
        assert db.execute("SELECT count(*) n FROM notifications").fetchone()["n"] == 0
