from uuid import uuid4
from server import mail_transport
from server.db import connection
from test_auth import account
from test_inbox import setup
from test_desktop_inbox import connect


def test_handoffs_require_each_target_grant_and_preserve_copy_source(
    monkeypatch, tmp_path, isolated_database
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=23,
            validity="1",
            folder="INBOX",
            subject="A source mail",
            sender="sender@example.test",
            to="Owner",
            sent="",
            body="Original mail text",
        ),
    )
    source = client.get("/api/inbox/accounts/" + cfg["id"] + "/messages/23?validity=1").json()
    path = "/api/inbox/messages/" + source["reference_id"] + "/handoff"
    operation = {"operation_id": str(uuid4()), "target": "note"}
    assert client.get("/api/inbox/destinations").json() == {"notes": False, "projects": False, "tasks": False}
    assert client.post(path, json=operation).status_code == 403
    owner.put(
        "/api/devices/" + device["id"] + "/permissions",
        json={"capabilities": ["inbox", "notes", "projects", "tasks"]},
    )
    # An updated grant invalidates the old cookie; get a fresh app-scoped session.
    device, client = connect(owner, user, ["inbox", "notes", "projects", "tasks"])
    note = client.post(path, json=operation)
    assert note.status_code == 200, note.text
    assert note.json()["mode"] == "copy"
    assert client.post(path, json=operation).json()["id"] == note.json()["id"]
    with connection(user["id"]) as db:
        saved = db.execute("SELECT * FROM documents WHERE id=%s", (note.json()["id"],)).fetchone()
        assert "Original mail text" in saved["body"] and source["reference_id"] in saved["body"]
        assert saved["ai_override"] is False
    foreign, _ = account()
    assert foreign.post(path, json={**operation, "operation_id": str(uuid4())}).status_code == 404
    assert owner.post(path, json={**operation, "target": "conversation"}).status_code == 409


def test_project_link_task_and_read_only_conversation_reuse_canonical_models(
    monkeypatch, tmp_path, isolated_database
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        mail_transport,
        "inbox",
        lambda *a: dict(
            uid=18,
            validity="1",
            folder="INBOX",
            subject="Project source",
            sender="Sender",
            to="Owner",
            sent="",
            body="Copied project task",
        ),
    )
    source = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/18?validity=1").json()
    project = owner.post(
        "/api/project-collections", json={"id": str(uuid4()), "title": "Inbox project"}
    ).json()
    path = "/api/inbox/messages/" + source["reference_id"] + "/handoff"
    payload = {
        "operation_id": str(uuid4()),
        "target": "project",
        "project_id": project["id"],
        "project_revision": project["revision"],
    }
    linked = owner.post(path, json=payload)
    assert linked.status_code == 200 and linked.json()["mode"] == "link", linked.text
    assert owner.post(path, json=payload).json() == linked.json()
    payload = dict(operation_id=str(uuid4()), target="project_task", project_id=project["id"])
    task = owner.post(path, json=payload)
    assert task.status_code == 200, task.text
    with connection(user["id"]) as db:
        item = db.execute("SELECT * FROM project_items WHERE id=%s", (task.json()["id"],)).fetchone()
        assert (
            item["kind"] == "manual"
            and "Copied project task" in item["notes"]
            and source["reference_id"] in item["notes"]
        )
        assert db.execute("SELECT count(*) n FROM inbox_tasks").fetchone()["n"] == 0
    conversation = owner.post(path, json={"operation_id": str(uuid4()), "target": "conversation"})
    assert conversation.status_code == 200, conversation.text
    with connection(user["id"]) as db:
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (conversation.json()["id"],)).fetchone()
        assert task["kind"] == "assistant" and not task["tools_enabled"]
        assert source["reference_id"] in task["prompt"] and "Copied project task" in task["prompt"]
