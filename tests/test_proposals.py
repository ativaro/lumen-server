from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from test_auth import account
from database import connection
from code_fixtures import case as case  # noqa: F401
from test_rust_api import rust_server as rust_server  # noqa: F401


def proposal(owner, user, document=None):
    task = owner.post(
        "/api/tasks",
        json=dict(
            prompt="Test",
            kind="assistant",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    body = dict(title="New title", body="Mehrsprachiges Wissen · 日本語 · عربي")
    if document:
        body.update(document_id=document["id"], document_revision=document["revision"])
    response = owner.post("/api/tasks/" + task["id"] + "/proposals", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_exact_note_revision_and_double_approval():
    a, user = account()
    b, _ = account()
    doc = a.post(
        "/api/documents",
        json=dict(
            title="Original", body="Original body", ai_allowed=True
        ),
    ).json()
    change = proposal(a, user, doc)
    assert a.get("/api/documents/" + doc["id"]).json()["body"] == "Original body"
    url = "/api/proposals/" + change["id"] + "/approve"
    assert b.post(url, json={}).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: a.post(url, json={}), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert a.get("/api/documents/" + doc["id"]).json()["revision"] == 2
    a.patch("/api/documents/" + doc["id"], json=dict(revision=2, title="Before", body="Before the proposal"))
    old = proposal(a, user, a.get("/api/documents/" + doc["id"]).json())
    a.patch("/api/documents/" + doc["id"], json=dict(revision=3, title="Manual", body="Must survive"))
    assert a.post("/api/proposals/" + old["id"] + "/approve", json={}).status_code == 409
    assert a.get("/api/documents/" + doc["id"]).json()["body"] == "Must survive"


def test_memory_requires_user_approval_and_expired_revoked_changes_fail():
    a, user = account()
    for reason in ("expired", "revoked", "approved"):
        change = proposal(a, user)
        url = "/api/proposals/" + change["id"]
        if reason == "expired":
            with connection() as db:
                db.execute(
                    "UPDATE proposals SET expires=now()-interval '1 second' WHERE id=%s", (change["id"],)
                )
        elif reason == "revoked":
            assert a.delete(url).status_code == 200
        result = a.post(url + "/approve", json={})
        assert result.status_code == (200 if reason == "approved" else 409)
        if reason == "approved":
            assert result.json()["kind"] == "memory" and result.json()["confirmed"]
            assert result.json()["source_task"] == change["task_id"]
    assert (
        len(a.get("/api/documents", params={"kind": "memory"}).json())
        == 1
    )


def refused(client, task):
    """A task an app, device or saved automation owns cannot author a proposal (retired guard)."""
    response = client.post("/api/tasks/" + task + "/proposals", json=dict(title="Forbidden", body="No write"))
    assert response.status_code == 403, response.text
    assert "taskgebundenen" in response.json()["detail"]
    with connection() as db:
        assert not db.execute("SELECT 1 FROM proposals WHERE task_id=%s", (task,)).fetchone()


def test_projects_app_chat_cannot_author_proposals(isolated_database):
    """A conversation the Projects app started is bound to that app, also for its owner's browser."""
    from test_desktop_project_chat import environment
    from test_project_chat import start
    owner, _, _, _, app, project, _ = environment()
    started = start(app, project)
    assert started.status_code == 200, started.text
    refused(owner, started.json()["task"]["id"])


def test_inbox_chat_cannot_author_proposals(isolated_database, monkeypatch, tmp_path):
    from test_inbox import setup
    owner, _, _ = setup(monkeypatch, tmp_path)
    chat = owner.post("/api/inbox/chat", json=dict(area="tasks", operation_id=str(uuid4()), prompt="Explain this view"))
    assert chat.status_code == 200, chat.text
    refused(owner, chat.json()["id"])


def test_code_routine_run_cannot_author_proposals(case, rust_server):
    from code_fixtures import credential
    from test_rust_api import auth
    client, user, _ = credential(case, "mobile", ["code", "tasks"])
    row = case[0].post("/api/routines", json={"name": "Review", "kind": "assistant", "prompt": "Review material"}).json()
    run = rust_server.post("/api/routines/" + row["id"] + "/runs", headers=auth(client),
                           json={"revision": row["revision"], "idempotency_key": str(uuid4())})
    assert run.status_code == 200, run.text
    with connection() as db:
        assert db.execute("SELECT idempotency_key FROM tasks WHERE id=%s", (run.json()["id"],)).fetchone()["idempotency_key"].startswith("cr:")
    refused(case[0], run.json()["id"])
