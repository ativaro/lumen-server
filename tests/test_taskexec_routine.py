"""Routine runs of the native task body: findings, one proactive notice, quiet repeats."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import native_worker
from database import connection
from test_auth import account
from test_devices_routines import tick
from accounts import no_quiet


def due(client, body):
    no_quiet(client)
    created = client.post("/api/routines", json=dict(**body))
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


def test_audio_studio_script_is_a_plain_model_run(monkeypatch, isolated_database, rust_server):
    from uuid import uuid4

    seen = []

    def respond(task, context, check, progress):
        check()
        seen.append((task["prompt"], "_native" in task))
        return "Synthetic radio script"

    monkeypatch.setattr(native_worker, "respond", respond)
    client, user = account()
    queued = client.post("/api/media/script", json=dict(mode="radio", text="Selected words", idempotency_key=str(uuid4())))
    assert queued.status_code == 200, queued.text
    identity = queued.json()["id"]
    assert native_worker.step(f"execute:{identity}:1") == {"ran": "native"}
    with connection() as db:
        task = db.execute("SELECT state,result,kind FROM tasks WHERE id=%s", (identity,)).fetchone()
    assert task == dict(state="completed", result="Synthetic radio script", kind="radio_script")
    ((prompt, tools),) = seen
    assert "Selected words" in prompt and not tools
