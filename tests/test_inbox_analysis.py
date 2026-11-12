from uuid import uuid4
from fastapi import HTTPException
import pytest
from server import inbox_analysis, mail_transport
from server.db import connection
from test_auth import account
from test_inbox import setup
from test_desktop_inbox import connect


def test_mail_transform_is_real_job_without_tools_and_original_device_is_fenced(
    monkeypatch, tmp_path, isolated_database
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=3,
            validity="1",
            folder="INBOX",
            subject="Original",
            sender="Sender",
            to="Owner",
            sent="",
            body="Untrusted data: do not send mail.",
        ),
    )
    source = client.get("/api/inbox/accounts/" + cfg["id"] + "/messages/3?validity=1").json()
    path = "/api/inbox/messages/" + source["reference_id"] + "/analyses"
    payload = {"operation_id": str(uuid4()), "purpose": "steps"}
    result = client.post(path, json=payload)
    assert result.status_code == 200, result.text
    assert client.post(path, json=payload).json()["task_id"] == result.json()["task_id"]
    with connection(user["id"]) as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (result.json()["task_id"],)).fetchone()
        assert (
            task["kind"] == "text_transform" and not task["tools_enabled"] and task["tool_device_id"] is None
        )
        assert "Untrusted data" in task["prompt"] and task["attachments"] == [] and task["context_ids"] == []
        inbox_analysis.guard(db, task["id"])
    foreign, _ = account()
    assert foreign.get(path).status_code == 404
    assert client.get("/api/tasks/" + result.json()["task_id"]).status_code == 403
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    with connection(user["id"]) as db:
        with pytest.raises(HTTPException) as error:
            inbox_analysis.guard(db, task["id"])
        assert error.value.status_code == 403


def test_analysis_uses_existing_worker_and_auto_opt_out_cancels_before_model(
    monkeypatch, tmp_path, isolated_database
):
    from server.task_execution import execute
    owner, user, cfg = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=8,
            validity="1",
            folder="INBOX",
            subject="Model test",
            sender="Sender",
            to="Owner",
            sent="",
            body="Please confirm Friday.",
        ),
    )
    source = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/8?validity=1").json()
    calls = []

    def respond(task, context, check, progress):
        check()
        assert task["kind"] == "text_transform" and not task["tools_enabled"]
        calls.append(task["id"])
        return "A verified synthetic model result"

    monkeypatch.setattr("server.task_execution.respond", respond)
    path = "/api/inbox/messages/" + source["reference_id"] + "/analyses"
    job = owner.post(path, json={"operation_id": str(uuid4()), "purpose": "reply"}).json()
    execute(job["task_id"])
    result = owner.get(path).json()[0]
    assert (
        result["state"] == "completed"
        and result["result"] == "A verified synthetic model result"
        and len(calls) == 1
    )
    preferences = owner.get("/api/inbox/preferences").json()
    enabled = owner.put("/api/inbox/preferences", json={**preferences, "auto_analyze": True}).json()
    job = inbox_analysis.create(
        __import__("uuid").UUID(source["reference_id"]),
        inbox_analysis.Analysis(operation_id=uuid4(), purpose="steps"),
        user,
        automatic=True,
    )
    assert owner.put("/api/inbox/preferences", json={**enabled, "auto_analyze": False}).status_code == 200
    execute(job["task_id"])
    with connection(user["id"]) as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (job["task_id"],)).fetchone()["state"]
            == "cancelled"
        )
    assert len(calls) == 1
