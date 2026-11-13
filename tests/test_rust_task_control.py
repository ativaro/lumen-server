"""Native controls preserve original jobs and current reader/write authority."""

import pytest
from uuid import UUID, uuid4

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_conversations import create
from rust_tool_fixture import drive_tools as drive_tools


def test_native_cancel_is_terminal_and_idempotent(rust_server):
    owner, user = account()
    outsider, _ = account()
    job = create(owner)
    path = "/api/tasks/" + job["id"] + "/cancel"
    assert rust_server.post(path, headers=auth(outsider)).status_code == 404
    assert rust_server.post(path, headers={"Cookie": auth(owner)["Cookie"]}).status_code == 403
    first = rust_server.post(path, headers=auth(owner))
    assert first.status_code == 200, first.text
    assert first.json() == owner.get("/api/tasks/" + job["id"]).json()
    assert first.json()["state"] == "cancelled"
    count = len(owner.get("/api/tasks/" + job["id"] + "/events").json())
    assert rust_server.post(path, headers=auth(owner)).json() == first.json()
    assert len(owner.get("/api/tasks/" + job["id"] + "/events").json()) == count
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (job["id"],)).fetchone()["state"] == "cancelled"
        )


@pytest.mark.parametrize(
    "state,result",
    [
        ("queued", "paused"),
        ("waiting_device", "paused"),
        ("running", "pause_requested"),
        ("device_running", "pause_requested"),
        ("completed", "completed"),
    ],
)
def test_native_pause_keeps_execution_checkpoint(rust_server, state, result):
    owner, user = account()
    job = create(owner)
    with connection() as db:
        db.execute(
            "UPDATE tasks SET state=%s,checkpoint=%s WHERE id=%s", (state, "Known checkpoint", job["id"])
        )
    response = rust_server.post("/api/tasks/" + job["id"] + "/pause", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json() == owner.get("/api/tasks/" + job["id"]).json()
    assert response.json()["state"] == result and response.json()["checkpoint"] == "Known checkpoint"


def test_native_dismiss_requires_finished_job(rust_server):
    owner, user = account()
    job = create(owner)
    path = "/api/tasks/" + job["id"] + "/dismiss"
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Keep this answer' WHERE id=%s", (job["id"],))
    response = rust_server.post(path, headers=auth(owner))
    assert response.status_code == 200, response.text
    saved = owner.get("/api/tasks/" + job["id"]).json()
    assert saved["dismissed"] and saved["result"] == "Keep this answer"
    assert rust_server.post(path, headers=auth(owner)).json() == {"ok": True}


def test_native_cancel_rechecks_original_code_plan_binding(rust_server):
    from test_desktop_code_delegation import environment
    from test_desktop_code_plan_tasks import prepared

    owner, user, device, native, client, actor = environment()
    task = prepared(user, actor)
    path = "/api/tasks/" + str(task["id"]) + "/cancel"
    with connection() as db:
        db.execute("UPDATE tasks SET tools_enabled=true WHERE id=%s", (task["id"],))
    assert rust_server.post(path, headers=auth(client)).status_code == 403
    with connection() as db:
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "queued"
        )


@pytest.mark.parametrize("changed", [False, True])
def test_native_control_keeps_exact_mobile_routine_revision(rust_server, changed):
    from test_mobile_scopes import paired_mobile

    owner, user, phone, device = paired_mobile()
    created = phone.post(
        "/api/routines",
        json=dict(name="Synthetic routine", kind="summary", prompt="Summarize synthetic input"),
    )
    assert created.status_code == 200, created.text
    routine = created.json()
    run = phone.post(
        "/api/routines/" + routine["id"] + "/runs",
        json=dict(revision=routine["revision"], idempotency_key=str(uuid4())),
    )
    assert run.status_code == 200, run.text
    task = run.json()
    if changed:
        with connection() as db:
            db.execute("UPDATE routines SET revision=revision+1 WHERE id=%s", (routine["id"],))
    response = rust_server.post("/api/tasks/" + task["id"] + "/cancel", headers=auth(phone))
    assert response.status_code == (403 if changed else 200), response.text
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == ("queued" if changed else "cancelled")


@pytest.mark.parametrize("changed", [False, True])
def test_native_control_keeps_code_run_origin(rust_server, changed):
    from test_desktop_code_delegation import environment, stored, begin, next_step
    from test_code_block_v3 import plan, node

    owner, user, device, native, client, actor = environment()
    item = stored(owner, user, plan({"kind": "text", "text": "Synthetic input"}, node("ai", "Summarize")))
    run = next_step(user, item, begin(user, actor, item))
    run = next_step(user, item, run)
    task = run["value"]["steps"][run["cursor"]]["task_id"]
    assert task
    if changed:
        with connection() as db:
            db.execute(
                "UPDATE code_block_runs SET value=jsonb_set(value,'{desktop_code_revision}','null') WHERE id=%s",
                (run["id"],),
            )
    response = rust_server.post("/api/tasks/" + task + "/cancel", headers=auth(owner))
    assert response.status_code == (403 if changed else 200), response.text
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task,)).fetchone()["state"] == (
            "queued" if changed else "cancelled"
        )


@pytest.mark.parametrize("changed", [False, True])
def test_native_control_keeps_inbox_analysis_contract(rust_server, monkeypatch, tmp_path, changed):
    from test_inbox import setup
    from server import mail_transport

    owner, user, cfg = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=3,
            validity="1",
            folder="INBOX",
            subject="Synthetic source",
            sender="Sender",
            to="Owner",
            sent="",
            body="Synthetic content",
        ),
    )
    source = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/3?validity=1").json()
    # The provider is faked at the Python transport; the native route reads real IMAP (test_rust_inbox_calendar).
    from uuid import UUID
    from server import inbox_analysis
    created = inbox_analysis.create(UUID(source["reference_id"]), inbox_analysis.Analysis(operation_id=uuid4(), purpose="steps"), user)
    task = str(created["task_id"])
    if changed:
        with connection() as db:
            db.execute("UPDATE tasks SET kind='assistant' WHERE id=%s", (task,))
    response = rust_server.post("/api/tasks/" + task + "/cancel", headers=auth(owner))
    assert response.status_code == (403 if changed else 200), response.text
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task,)).fetchone()["state"] == (
            "queued" if changed else "cancelled"
        )


@pytest.mark.usefixtures("drive_tools")
def test_native_cancel_prevents_late_model_publication(rust_server, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from server.task_execution import execute
    owner, user = account()
    job = create(owner)
    entered, release = Event(), Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return '{"action":"answer","text":"Must never be published"}'

    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")
    monkeypatch.setattr("server.task_execution.respond", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(execute, UUID(job["id"]))
        try:
            assert entered.wait(3)
            stopped = rust_server.post("/api/tasks/" + job["id"] + "/cancel", headers=auth(owner))
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["state"] == "cancelled"
        finally:
            release.set()
        running.result(timeout=5)
    final = owner.get("/api/tasks/" + job["id"]).json()
    assert final["state"] == "cancelled" and not final["result"] and final["artifact_id"] is None


def test_native_parallel_cancel_has_one_transition(rust_server):
    from concurrent.futures import ThreadPoolExecutor

    owner, user = account()
    job = create(owner)
    path = "/api/tasks/" + job["id"] + "/cancel"
    headers = auth(owner)
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(lambda _: rust_server.post(path, headers=headers), range(3)))
    assert all(r.status_code == 200 for r in responses), [(r.status_code, r.text) for r in responses]
    assert all(r.json()["state"] == "cancelled" for r in responses)
    events = owner.get("/api/tasks/" + job["id"] + "/events").json()
    assert sum(r["kind"] == "task.changed" and r["payload"].get("state") == "cancelled" for r in events) == 1


def test_native_project_reader_reads_shared_tasks_and_gets_403_on_changes(rust_server):
    # A reader sees the shared project's tasks and conversations; every change answers 403, not 404.
    from test_account_tasks import project_conversation

    _, owner = account()
    reader, person = account()
    outsider, _ = account()
    task = project_conversation(owner, person)
    path = "/api/tasks/" + str(task["id"])
    seen = rust_server.get(path, headers=auth(reader))
    assert seen.status_code == 200, seen.text
    assert seen.json()["can_write"] is False
    assert str(task["id"]) in {row["id"] for row in rust_server.get("/api/tasks", headers=auth(reader)).json()}
    listed = rust_server.get("/api/conversations", headers=auth(reader)).json()["items"]
    assert str(task["id"]) in {row["id"] for row in listed}
    assert rust_server.get(path, headers=auth(outsider)).status_code == 404
    for action, body in (("cancel", None), ("rerun", {"revision": seen.json()["revision"], "request_id": str(uuid4())}),
                         ("disable-automation", {"revision": 1})):
        denied = rust_server.post(path + "/" + action, headers=auth(reader), json=body)
        assert denied.status_code == 403, (action, denied.text)
        assert rust_server.post(path + "/" + action, headers=auth(outsider), json=body).status_code == 404
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "completed"
