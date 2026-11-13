from uuid import uuid4
from server import inbox_analysis, mail_transport
from server.db import connection
from test_inbox import setup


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
    job = inbox_analysis.create(__import__("uuid").UUID(source["reference_id"]),
                                inbox_analysis.Analysis(operation_id=uuid4(), purpose="reply"), user)
    job["task_id"] = str(job["task_id"])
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
