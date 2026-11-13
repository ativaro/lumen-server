"""Routine runs of the native task body: findings, one proactive notice, quiet repeats."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import native_worker
from server.db import connection
from test_auth import account
from test_devices_routines import tick


def due(client, body):
    created = client.post("/api/routines", json=dict(quiet_start=0, quiet_end=0, **body))
    assert created.status_code == 200, created.text
    routine = created.json()
    client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": routine["revision"]}).raise_for_status()
    return routine["id"]


def run(routine, later=0):
    with connection() as db:
        db.execute("UPDATE routines SET next_run=now()+make_interval(mins => %s) WHERE id=%s", (later - 1, routine))
    tick(datetime.now(timezone.utc) + timedelta(minutes=later))
    with connection() as db:
        task = db.execute("SELECT id,generation FROM tasks WHERE routine_id=%s AND state='queued'", (routine,)).fetchone()
    assert task, "The clock did not queue a run"
    assert native_worker.step(f"execute:{task['id']}:{task['generation']}") == {"ran": "native"}
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (task["id"],)).fetchone()


def notices(user):
    with connection() as db:
        return db.execute("SELECT title,body,kind,proactive,task_id FROM notifications WHERE user_id=%s ORDER BY id",
                          (user["id"],)).fetchall()


def test_summary_routine_tells_once_and_hides_an_unchanged_repeat(monkeypatch, isolated_database, rust_server):
    def respond(*_):
        raise AssertionError("A summary uses the note reader, not a model.")

    monkeypatch.setattr(native_worker, "respond", respond)
    client, user = account()
    routine = due(client, dict(name="Digest", kind="summary"))
    first = run(routine)
    assert first["state"] == "completed" and not first["dismissed"]
    assert [(row["kind"], row["proactive"], row["task_id"]) for row in notices(user)] == [("suggestion", True, first["id"])]
    second = run(routine, later=20)
    assert second["state"] == "completed" and second["dismissed"] and len(notices(user)) == 1


def test_findings_are_recorded_and_told_once(monkeypatch, isolated_database, rust_server):
    client, user = account()
    note = client.post("/api/documents", json=dict(kind="note", title="Frist", body="Vertrag endet bald", ai_allowed=True)).json()
    answers = []

    def respond(task, context, check, *_):
        check()
        return answers.pop(0)

    monkeypatch.setattr(native_worker, "respond", respond)
    routine = due(client, dict(name="Review", kind="assistant", source_ids=[note["id"]]))
    finding = dict(key=note["id"] + ":deadline", title="Vertrag kündigen", detail="Bis Monatsende", due=None)
    answers.append(json.dumps(dict(summary="Ein offener Punkt.", findings=[finding])))
    first = run(routine)
    assert first["state"] == "completed", first["error"]
    assert first["result"] == "Ein offener Punkt."
    (notice,) = notices(user)
    assert notice["title"] == "Vertrag kündigen" and notice["body"] == "Vertrag kündigen\nBis Monatsende"
    with connection() as db:
        rows = db.execute("SELECT key,title,active FROM routine_findings WHERE routine_id=%s", (routine,)).fetchall()
    assert rows == [dict(key=finding["key"], title="Vertrag kündigen", active=True)]
    # The same finding in other words is not news.
    answers.append(json.dumps(dict(summary="Unverändert.", findings=[{**finding, "title": "Kündigung offen"}])))
    second = run(routine, later=20)
    assert second["state"] == "completed" and second["dismissed"] and len(notices(user)) == 1
    answers.append("not a structured result")
    third = run(routine, later=40)
    assert third["state"] == "failed"
    assert third["error"] == "Die proaktive Prüfung hat kein gültiges Ergebnis geliefert. Es wurde keine Meldung verschickt."
