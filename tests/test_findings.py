from uuid import uuid4
from datetime import datetime, timezone, timedelta
import json
import pytest
from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_auth import account
from server.db import connection
from server.findings import parse, record


def test_semantic_findings_survive_rephrasing_clock_and_missing_sources(isolated_database):
    client, user = account()
    owner = user["data_owner"]
    note = client.post(
        "/api/documents", json=dict(title="期限", body="日本語", ai_allowed=True)
    ).json()
    body = dict(name="Review", kind="assistant", source_ids=[note["id"]])
    routine = client.post("/api/routines", json=body).json()
    task = dict(routine_id=routine["id"], data_owner=owner)
    now = datetime(2026, 10, 6, 12, tzinfo=timezone.utc)

    def result(title="期限", detail="明日", due=now + timedelta(days=1)):
        return parse(
            json.dumps(
                dict(
                    summary="Summary",
                    findings=[
                        dict(key=note["id"] + ":deadline", title=title, detail=detail, due=due.isoformat())
                    ],
                )
            )
        )

    with connection(user["id"]) as db:
        assert record(db, task, result(), now) == ["期限"]
    with connection(user["id"]) as db:
        assert record(db, task, result("Deadline", "Tomorrow"), now) == []
        assert record(db, task, result(), now + timedelta(days=1)) == ["期限"]
        assert record(db, task, result(), now + timedelta(days=2)) == []
        assert record(db, task, parse('{"summary":"clear","findings":[]}'), now) == []
        assert record(db, task, result(), now) == ["期限"]
    for invalid in (
        "null",
        '{"summary":"bad","findings":[{"key":"a","title":"x","detail":"y","due":"2026-01-01"}]}',
        '{"summary":"x","findings":[],"command":"run"}',
    ):
        with pytest.raises(RuntimeError):
            parse(invalid)
    other, person = account()
    assert (
        other.post(
            "/api/routines/preview", json=body
        ).status_code
        == 403
    )
    assert other.get("/api/routines/" + routine["id"] + "/findings").json() == []
    client.delete("/api/documents/" + note["id"], params={"revision": 1})
    assert client.post("/api/routines/preview", json=body).status_code == 403


def test_quiet_notifications_do_not_skip_cursor(isolated_database):
    from fastapi.testclient import TestClient
    from server.app import app

    client, user = account()
    device = client.post("/api/devices", json={"name": "Quiet client"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    with connection() as db:
        later = db.execute(
            "INSERT INTO notifications(user_id,data_owner,title,visible_after) VALUES(%s,%s,'Quiet',now()+interval '1 hour') RETURNING id",
            (user["id"], user["data_owner"]),
        ).fetchone()["id"]
        db.execute(
            "INSERT INTO notifications(user_id,data_owner,title) VALUES(%s,%s,'Following')",
            (user["id"], user["data_owner"]),
        )
    assert native.get("/bridge/sync").json()["notifications"] == []
    with connection() as db:
        db.execute("UPDATE notifications SET visible_after=now()-interval '1 second' WHERE id=%s", (later,))
    assert [n["title"] for n in native.get("/bridge/sync").json()["notifications"]] == ["Quiet", "Following"]


def test_proactive_worker_emits_one_finding_and_reports_invalid_output(
    isolated_database, monkeypatch, tmp_path
):
    from server.task_execution import execute
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    routine = client.post(
        "/api/routines",
        json=dict(
            name="Proactive",
            kind="assistant",
            quiet_start=0,
            quiet_end=0,
        ),
    ).json()
    client.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": 1})
    for output in (
        '{"summary":"Neue Frist","findings":[{"key":"stable-deadline","title":"Frist","detail":"morgen"}]}',
        '{"summary":"A deadline exists","findings":[{"key":"stable-deadline","title":"Deadline","detail":"tomorrow"}]}',
        "invalid model output",
    ):
        task = client.post(
            "/api/tasks",
            json=dict(
                prompt="Proactive", idempotency_key=str(uuid4())
            ),
        ).json()
        with connection() as db:
            db.execute(
                "UPDATE tasks SET routine_id=%s,routine_revision=2 WHERE id=%s", (routine["id"], task["id"])
            )
        monkeypatch.setattr("server.task_execution.respond", lambda *args: output)
        execute(task["id"])
        if output != "invalid model output":
            with connection() as db:
                result = db.execute('SELECT state,error FROM tasks WHERE id=%s', (task['id'],)).fetchone()
                assert result['state'] == 'completed', result
    with connection() as db:
        notices = db.execute("SELECT kind,task_id FROM notifications WHERE user_id=%s ORDER BY kind", (user['id'],)).fetchall()
        assert [row['kind'] for row in notices] == ['problem','suggestion']
        assert str(notices[0]['task_id']) == task['id']
        failed = db.execute('SELECT state,result FROM tasks WHERE id=%s',(task['id'],)).fetchone()
        assert failed['state']=='failed' and not failed['result']
        assert (
            db.execute(
                "SELECT count(*) AS n FROM tasks WHERE routine_id=%s AND dismissed", (routine["id"],)
            ).fetchone()["n"]
            == 1
        )
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "failed"
        )
