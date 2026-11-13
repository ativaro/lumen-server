"""Native scheduler: real writer races, source-job atomicity and permission fences."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from threading import Event
from uuid import uuid5

import psycopg
from psycopg import sql
import pytest
from fastapi import HTTPException
from server.db import connection
from native_worker import capture_watch
from test_auth import account
from test_project_automation import setup, schedule
from test_projects import collection
import native_worker
from rust_tool_fixture import (
    native_routines as native_routines,
    drive_tools as drive_tools,
    finish_routine_jobs,
)
from test_rust_api import rust_server as rust_server


def scheduled(client=None):
    if client is None:
        client, _ = account()
    project = collection(client)["id"]
    _, item = setup(client, project)
    schedule(client, project, item)
    now = datetime.now(timezone.utc)
    with connection() as db:
        row = db.execute(
            "UPDATE routines SET next_run=%s,project_error='Previous finding' "
            "WHERE project_item_id=%s RETURNING *",
            (now - timedelta(seconds=1), item["id"]),
        ).fetchone()
    return client, project, item, row, now


def payload():
    with connection() as db:
        rows = {
            name: db.execute(
                "SELECT to_jsonb(r) value FROM " + name + " r ORDER BY to_jsonb(r)::text"
            ).fetchall()
            for name in ("routines", "tasks", "outbox", "project_runs", "events")
        }
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()


def evidence(name, value):
    if directory := os.getenv("SCHEDULER_EVIDENCE"):
        with (Path(directory) / name).open("x") as file:
            file.write(json.dumps(value, indent=2, default=str) + "\n")


def test_actual_configure_collection_before_project_never_blocks_tick(monkeypatch):
    client, project, item, routine, now = scheduled()
    native_worker.routine_tick(now - timedelta(seconds=10))
    ready, release = Event(), Event()
    execute = psycopg.Connection.execute
    query = "SELECT *,lumen_collection_role(id) AS role FROM project_collections WHERE id=%s FOR UPDATE"

    def held(db, statement, *args, **kwargs):
        result = execute(db, statement, *args, **kwargs)
        if statement == query and not ready.is_set():
            ready.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(psycopg.Connection, "execute", held)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(
            client.put,
            f"/api/projects/{project}/items/{item['id']}/automation",
            json=dict(revision=item["revision"], routine_revision=routine["revision"], enabled=True),
        )
        try:
            assert ready.wait(3)
            assert pool.submit(native_worker.routine_tick, now).result(timeout=2) == 1
        finally:
            release.set()
        assert writer.result(timeout=3).status_code == 200
    assert finish_routine_jobs(routine["id"]) == [None]
    with connection() as db:
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()


@pytest.mark.parametrize("fault", ["22012", "55P03"])
def test_failed_project_publication_rolls_back_only_its_own_job(fault):
    client, _, _, first, now = scheduled()
    _, second_project, _, second, later = scheduled(client)
    assert native_worker.routine_tick(later + timedelta(seconds=1)) == 2
    assert finish_routine_jobs(first["id"])[0]
    with connection() as db:
        body = sql.SQL(
            "CREATE FUNCTION test_r19_fail() RETURNS trigger LANGUAGE plpgsql AS $f$ BEGIN IF NEW.project_id={} THEN RAISE EXCEPTION 'Synthetic publication failure' USING ERRCODE={}; END IF; RETURN NEW; END $f$"
        ).format(sql.Literal(second_project), sql.Literal(fault))
        db.execute(body)
        db.execute(
            "CREATE TRIGGER test_r19_fail BEFORE INSERT ON project_runs FOR EACH ROW EXECUTE FUNCTION test_r19_fail()"
        )
    with pytest.raises(HTTPException) as denied:
        finish_routine_jobs(second["id"])
    assert denied.value.status_code == 503
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM outbox").fetchone()["n"] == 1
        assert db.execute("SELECT count(*) n FROM project_runs").fetchone()["n"] == 1
        db.execute("DROP TRIGGER test_r19_fail ON project_runs")
        db.execute("DROP FUNCTION test_r19_fail()")
    assert finish_routine_jobs(second["id"])[0]
    with connection() as db:
        for original in (first, second):
            row = db.execute(
                "SELECT r.request_id,t.actor_id,t.idempotency_key FROM project_runs r JOIN tasks t ON t.id=r.task_id WHERE t.routine_id=%s",
                (original["id"],),
            ).fetchone()
            expected = uuid5(original["id"], original["next_run"].isoformat())
            assert row["request_id"] == expected and row["actor_id"] == original["user_id"]
            assert row["idempotency_key"] == "project:" + str(expected)
        assert db.execute("SELECT count(*) n FROM outbox").fetchone()["n"] == 2
    evidence(
        "native-project-atomic-" + fault + ".json",
        {"healthy_job_retained": True, "failed_job_rolled_back": True, "retry_same_occurrence": True},
    )


def test_successful_occurrence_replays_same_task_without_second_outbox():
    _, _, _, routine, now = scheduled()
    native_worker.routine_tick(now)
    with connection() as db:
        args = db.execute(
            "SELECT args FROM procrastinate_jobs WHERE task_name='lumen.watch.capture' AND status='todo'"
        ).fetchone()["args"]
    identity = finish_routine_jobs(routine["id"])[0]
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (identity,))
    before = payload()
    assert capture_watch(**args) == identity
    assert payload() == before
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM outbox").fetchone()["n"] == 1


def test_busy_project_does_not_drop_following_due_routine():
    client, project, _, first, now = scheduled()
    _, _, _, second, later = scheduled(client)
    with connection() as db:
        db.execute("SELECT id FROM project_collections WHERE id=%s FOR UPDATE", (project,))
        assert native_worker.routine_tick(later + timedelta(seconds=1)) == 2
        values = finish_routine_jobs()
        assert values[0] is None and values[1]
    assert native_worker.routine_tick(later + timedelta(seconds=2)) == 1
    assert finish_routine_jobs(first["id"])[0]
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM tasks").fetchone()["n"] == 2


@pytest.mark.parametrize("role", [None, "reader"])
def test_collection_prefix_does_not_grant_revoked_or_read_only_actor(role):
    owner, project, item, original, now = scheduled()
    editor, actor = account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project, actor["id"]))
    schedule(editor, project, item, version=original["revision"])
    with connection() as db:
        routine = db.execute(
            "UPDATE routines SET next_run=%s WHERE id=%s RETURNING *",
            (now - timedelta(seconds=1), original["id"]),
        ).fetchone()
    assert native_worker.routine_tick(now) == 1
    with connection() as db:
        if role is None:
            db.execute(
                "DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",
                (project, actor["id"]),
            )
        else:
            db.execute(
                "UPDATE project_collection_members SET role=%s WHERE project_id=%s AND user_id=%s",
                (role, project, actor["id"]),
            )
    assert finish_routine_jobs(routine["id"]) == [None]
    with connection() as db:
        row = db.execute(
            "SELECT user_id,revision,enabled FROM routines WHERE id=%s", (routine["id"],)
        ).fetchone()
        assert row["user_id"] == actor["id"] and not row["enabled"]
        assert row["revision"] == routine["revision"] + 1
        assert not db.execute("SELECT id FROM tasks WHERE routine_id=%s", (routine["id"],)).fetchone()
