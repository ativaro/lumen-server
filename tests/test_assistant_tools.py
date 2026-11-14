from rust_tool_fixture import document_invoke, drive_tools as drive_tools
from uuid import uuid4
import pytest
from fastapi import HTTPException
from test_auth import account
import tool_dispatch as tools


def task_for(user, device=None):
    """Native tools act on a stored running task, never on a synthetic identity."""
    from native_worker import running_task
    return running_task(user, device)


def test_notes_exclude_blocked_and_other_accounts():
    client, user = account()
    other, stranger = account()

    def note(c, u, allowed):
        r = c.post(
            "/api/documents",
            json=dict(
                kind="note",
                title="Test",
                body="Bounded note",
                ai_allowed=allowed,
            ),
        )
        assert r.status_code == 200, r.text
        return r.json()

    visible = note(client, user, True)
    blocked = note(client, user, False)
    foreign = note(other, stranger, True)
    task = task_for(user)
    rows = document_invoke(task, "lumen_notes_search", {}, uuid4())
    assert [r["id"] for r in rows] == [visible["id"]]
    assert document_invoke(task, "lumen_notes_read", {"id": visible["id"]}, uuid4())["body"] == "Bounded note"
    for identity in (blocked["id"], foreign["id"]):
        with pytest.raises(HTTPException):
            document_invoke(task, "lumen_notes_read", {"id": identity}, uuid4())


def test_unavailable_files_are_rejected_and_tool_schemas_are_bounded():
    _, user = account()
    task = task_for(user)
    with pytest.raises(HTTPException):
        document_invoke(task, "lumen_files_read", {"id": str(uuid4())}, uuid4())
    catalogue = tools.catalogue(task)
    assert len(catalogue) >= 13
    assert all(x["inputSchema"]["additionalProperties"] is False for x in catalogue)
    assert all("workspace_id" not in x["inputSchema"]["properties"] for x in catalogue)


def test_worker_reads_real_note_then_creates_reviewable_memory(monkeypatch, tmp_path):
    import json
    import native_worker as task_execution
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # Exercise the structured decision route.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    preferences=client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences",json=dict(preferences,enabled=True)).raise_for_status()
    note = client.post(
        "/api/documents",
        json=dict(
            title="Travel", body="Take the train", ai_allowed=True
        ),
    ).json()
    task = client.post(
        "/api/tasks",
        json=dict(
            prompt="Read my travel note and propose remembering my preference",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    decisions = iter(
        [
            dict(action="tool", tool="lumen_notes_read", arguments={"id": note["id"]}),
            dict(
                action="tool",
                tool="lumen_memory_propose",
                arguments=dict(title="Travel preference", body="Take the train"),
            ),
            dict(action="answer", text="A memory preview is ready for your approval."),
        ]
    )
    contexts = []

    def respond(t, context, check, *args):
        contexts.append(context)
        assert t["_service_schema"]["anyOf"]
        return json.dumps(next(decisions))

    monkeypatch.setattr(task_execution, "respond", respond)
    task_execution.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed", result
    assert "Take the train" in contexts[-1]
    proposals = client.get("/api/tasks/" + task["id"] + "/proposals").json()
    assert len(proposals) == 1 and proposals[0]["state"] == "pending"
    assert (
        client.get("/api/documents", params=dict(kind="memory")).json()
        == []
    )
    calls = client.get("/api/tasks/" + task["id"] + "/tools").json()
    assert len(calls) == 2 and all(c["state"] == "completed" for c in calls)
    other, _ = account()
    assert other.get("/api/tasks/" + task["id"] + "/tools").status_code == 404
    # Duplicate worker delivery must not produce another proposal.
    task_execution.execute(task["id"])
    assert len(client.get("/api/tasks/" + task["id"] + "/proposals").json()) == 1


def test_revoked_device_right_and_note_consent_stop_tools(monkeypatch, tmp_path):
    import json
    import native_worker as task_execution
    from database import connection

    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # Exercise the structured decision route.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    device = client.post("/api/devices", json=dict(name="Restricted", capabilities=["tasks"])).json()
    task = task_for(user, device["id"])
    names = {item["name"] for item in tools.catalogue(task)}
    assert "lumen_notes_read" not in names and "lumen_files_search" not in names
    with pytest.raises(HTTPException):
        document_invoke(task, "lumen_notes_search", {}, uuid4())
    note = client.post(
        "/api/documents",
        json=dict(
            title="Shared",
            body="Do not disclose after revocation",
            ai_allowed=True,
        ),
    ).json()
    job = client.post(
        "/api/tasks",
        json=dict(prompt="Read", idempotency_key=str(uuid4())),
    ).json()
    count = 0

    def respond(t, context, check, *args):
        nonlocal count
        count += 1
        if count == 1:
            return json.dumps(dict(action="tool", tool="lumen_notes_read", arguments={"id": note["id"]}))
        raise AssertionError("Revoked content reached model")

    monkeypatch.setattr(task_execution, "respond", respond)
    # The consent ends in the very transaction that records the finished read.
    with connection() as db:
        db.execute("CREATE FUNCTION test_revoke_after() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.state='completed' THEN UPDATE documents SET ai_allowed=false WHERE id='" + note["id"] + "'; END IF; RETURN NEW; END $$")
        db.execute("CREATE TRIGGER test_revoke_after AFTER INSERT OR UPDATE ON assistant_tool_calls FOR EACH ROW EXECUTE FUNCTION test_revoke_after()")
    try:
        task_execution.execute(job["id"])
    finally:
        with connection() as db:
            db.execute("DROP TRIGGER test_revoke_after ON assistant_tool_calls")
            db.execute("DROP FUNCTION test_revoke_after()")
    assert client.get("/api/tasks/" + job["id"]).json()["state"] == "failed"
    assert count == 1


@pytest.mark.usefixtures("drive_tools")
def test_drafts_are_paused_and_private_tools_do_not_enter_shared_projects():
    client, user = account()
    task = task_for(user)
    routine = document_invoke(
        task,
        "lumen_routine_prepare",
        dict(name="Morning", prompt="Summarize notes", cron="0 9 * * *", timezone="Europe/Zurich"),
        uuid4(),
    )
    assert routine["enabled"] is False
    project = document_invoke(task, "lumen_project_create", {"title": "A requested project"}, uuid4())
    entry = document_invoke(task, "lumen_project_read", {"project_id": project["id"]}, uuid4())
    assert entry["project"]["title"] == "A requested project" and entry["links"] == []
    from test_account_assistant_context import legacy_content
    _, reader = account()
    storage, _ = legacy_content(user, reader)
    # A conversation in the shared project; the earlier private answers stay in their own run.
    from native_worker import running_task
    task = running_task(user, data_owner=storage)
    names = {item["name"] for item in tools.catalogue(task)}
    assert "lumen_backups_status" not in names and "lumen_inbox_draft" not in names
    with pytest.raises(HTTPException):
        tools.invoke(task, "lumen_vault_status", {}, uuid4())


def test_duplicate_mutation_and_uncertain_receipt_are_not_replayed(monkeypatch, tmp_path):
    import json
    import native_worker as task_execution
    from database import connection

    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # Exercise the structured decision route.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    preferences=client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences",json=dict(preferences,enabled=True)).raise_for_status()
    job = client.post(
        "/api/tasks",
        json=dict(
            prompt="Remember this", idempotency_key=str(uuid4())
        ),
    ).json()
    decision = dict(
        action="tool",
        tool="lumen_memory_propose",
        arguments={"title": "Preference", "body": "One proposal only"},
    )
    monkeypatch.setattr(task_execution, "respond", lambda *args: json.dumps(decision))
    task_execution.execute(job["id"])
    assert client.get("/api/tasks/" + job["id"]).json()["state"] == "failed"
    assert len(client.get("/api/tasks/" + job["id"] + "/proposals").json()) == 1
    with connection() as db:
        db.execute("UPDATE assistant_tool_calls SET state='started' WHERE task_id=%s", (job["id"],))
        task = db.execute("SELECT * FROM tasks WHERE id=%s", (job["id"],)).fetchone()
    # The started receipt is uncertain; the dispatcher ends the run instead of replaying it.
    with pytest.raises(HTTPException) as ended:
        tools._dispatch(task, "history")
    assert ended.value.status_code == 503


def test_mcp_uses_same_scopes_and_cannot_mutate():
    import paired_mcp as mcp

    client, user = account()
    device = client.post("/api/devices", json={"name": "Read only bridge", "capabilities": ["tasks"]}).json()
    from paired_mcp import token_user

    token = mcp.caller.set(token_user(device["token"]))
    try:
        names = {item["name"] for item in mcp.lumen_server_tools()}
        assert "lumen_notes_read" not in names
        assert mcp.lumen_server_read("lumen_tasks_list")["result"] == []
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_memory_propose", {"title": "No", "body": "No"})
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_notes_search")
    finally:
        mcp.caller.reset(token)


def test_desktop_mcp_and_server_tools_read_same_note_and_project():
    import paired_mcp as mcp
    from paired_mcp import token_user
    from test_project_collections import create

    client, user = account()
    note = client.post("/api/documents", json=dict(title="Shared tool path", body="Synthetic evidence 37", ai_allowed=True)).json()
    project = create(client)
    device = client.post("/api/devices", json={"name": "Parity fixture", "capabilities": ["tasks", "memory", "projects"]}).json()
    task = dict(task_for(user), tool_device_id=device["id"])
    token = mcp.caller.set(token_user(device["token"]))
    cases = [("lumen_notes_read", {"id": note["id"]}), ("lumen_project_read", {"project_id": project["id"]})]
    try:
        for name, args in cases:
            assert mcp.lumen_server_read(name, args)["result"] == document_invoke(task, name, args, uuid4())
        client.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]}).raise_for_status()
        names = {row["name"] for row in mcp.lumen_server_tools()}
        for name, args in cases:
            assert name not in names
            with pytest.raises(HTTPException):
                mcp.lumen_server_read(name, args)
            with pytest.raises(HTTPException):
                document_invoke(task, name, args, uuid4())
    finally:
        mcp.caller.reset(token)


def test_followup_rechecks_tool_sources_before_model(monkeypatch, tmp_path):
    import json
    import native_worker as task_execution
    from database import connection

    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # Exercise the structured decision route.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user = account()
    note = client.post(
        "/api/documents",
        json=dict(
            title="Revocable",
            body="Private value",
            ai_allowed=True,
        ),
    ).json()
    first = client.post(
        "/api/tasks",
        json=dict(
            prompt="Read the note",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    decisions = iter(
        [
            dict(action="tool", tool="lumen_notes_read", arguments={"id": note["id"]}),
            dict(action="answer", text="Private value"),
        ]
    )
    monkeypatch.setattr(task_execution, "respond", lambda *args: json.dumps(next(decisions)))
    task_execution.execute(first["id"])
    assert client.get("/api/tasks/" + first["id"]).json()["state"] == "completed"
    followup = client.post(
        "/api/tasks",
        json=dict(
            parent_id=first["id"],
            prompt="Repeat that",
            idempotency_key=str(uuid4()),
        ),
    ).json()
    with connection() as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
    reached = []
    monkeypatch.setattr(task_execution, "respond", lambda *args: reached.append(True))
    task_execution.execute(followup["id"])
    assert client.get("/api/tasks/" + followup["id"]).json()["state"] == "failed"
    assert not reached


from test_browsers import fake_runtime as fake_runtime  # noqa: E402,F401


def test_empty_server_read_catalogue_uses_real_adapters(monkeypatch, fake_runtime):
    # The browser runtime is external; the native tools reach a synthetic one, all checks stay real.
    client, user = account()
    preferences=client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences",json=dict(preferences,enabled=True)).raise_for_status()
    queued = client.post('/api/tasks', json=dict(prompt='Read-only adapter fixture', idempotency_key=str(uuid4()))).json()
    from database import connection
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
                          (queued['id'],)).fetchone()
    for row in tools.catalogue(task):
        name = row["name"]
        spec = tools.TOOLS[name]
        schema = spec["inputSchema"]
        if not spec["writes"] and not schema.get("required"):
            result = tools.execute(task, name, {}, uuid4(), lambda: None)
            assert isinstance(result, (dict, list)), name
