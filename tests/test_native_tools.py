"""Real MCP HTTP boundary and existing application approvals; no model mock claimed as inference."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from test_auth import account
from server import assistant_tools, native_tools
from server.db import connection
from server.data_ownership import DataOwner


def running(client, user):
    result = client.post(
        "/api/tasks",
        json=dict(prompt="Memory test", idempotency_key=str(uuid4())),
    ).json()
    with connection() as db:
        return db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *",
            (result["id"],),
        ).fetchone()


def rpc(native, method, params=None, identity=1, token=None):
    return httpx.post(
        native["url"],
        headers={
            "Authorization": "Bearer " + (native["token"] if token is None else token),
            "Accept": "application/json, text/event-stream",
        },
        json=dict(
            jsonrpc="2.0", id=identity, method=method, **({"params": params} if params is not None else {})
        ),
    )


@pytest.mark.parametrize("setting,expected", [(None, True), ("true", True), ("false", False)])
def test_native_is_default_with_explicit_opt_out_and_existing_route_exclusions(monkeypatch, setting, expected):
    monkeypatch.delenv("LUMEN_NATIVE_MEMORY_TOOLS", raising=False)
    if setting is not None:
        monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", setting)
    task = dict(kind="assistant", tools_enabled=True)
    assert native_tools.enabled(task) is expected
    for extra in (dict(tools_enabled=False), dict(kind="report"), dict(routine_id=uuid4()),
                  dict(service_refs=[dict(id=str(uuid4()), revision=1)])):
        assert not native_tools.enabled({**task, **extra})


def test_native_uses_entire_current_authorized_catalogue_and_real_system_adapter(isolated_database):
    from server.code_native_tools import NAMES as CODE_TOOLS

    client, user = account()
    task = running(client, user)
    expected = [{"name": row["name"], "description": row["description"], "inputSchema": native_tools._tool_schema(row["inputSchema"])}
                for row in assistant_tools.catalogue(task)]
    with native_tools.binding(task, lambda: None) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        assert [{key: row[key] for key in ("name", "description", "inputSchema")} for row in listing] == expected
        names = {row["name"] for row in listing}
        assert {"lumen_system_status", "lumen_routine_preview", "lumen_vault_http_request"} <= names
        assert not names & CODE_TOOLS
        assert "lumen_project_source_read" not in names
        assert all(row["inputSchema"]["additionalProperties"] is False for row in listing)
        assert all(not {"actor_id", "workspace_id", "task", "user"} & row["inputSchema"]["properties"].keys() for row in listing)
        result = rpc(native, "tools/call", dict(name="lumen_system_status", arguments={}), 2).json()["result"]
        assert not result.get("isError")
        assert json.loads(result["content"][0]["text"])["scope"] == "host"
    receipts = assistant_tools.history(task)
    assert len(receipts) == 1 and receipts[0]["name"] == "lumen_system_status"
    assert receipts[0]["state"] == "completed"


def test_native_dispatch_checks_the_chosen_tool_without_rebuilding_schemas(isolated_database, monkeypatch):
    client, user = account()
    task = running(client, user)
    with native_tools.binding(task, lambda: None) as native:
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        assert "lumen_system_status" in names

        def discovery_not_needed(*args, **kwargs):
            raise AssertionError("Dispatch must not generate every tool schema again")

        monkeypatch.setattr(assistant_tools, "catalogue", discovery_not_needed)
        result = rpc(native, "tools/call", dict(name="lumen_system_status", arguments={}), 2).json()["result"]
        assert not result.get("isError")
    receipts = assistant_tools.history(task)
    assert len(receipts) == 1 and receipts[0]["state"] == "completed"


@pytest.mark.parametrize("name", ["lumen_code_file_write", "lumen_project_source_read", "lumen_unknown"])
def test_native_rejects_unlisted_scope_or_unknown_tools_before_execution(isolated_database, name):
    client, user = account()
    task = running(client, user)
    with native_tools.binding(task, lambda: None) as native:
        assert name not in {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        result = rpc(native, "tools/call", dict(name=name, arguments={}), 2).json()["result"]
        assert result["isError"]
        assert result["content"][0]["text"] == "Lumen stopped this tool connection. Check the task before retrying."
    assert assistant_tools.history(task) == []


@pytest.mark.parametrize("initially_allowed", [False, True])
def test_native_listing_and_calls_follow_current_device_catalogue(isolated_database, initially_allowed):
    client, user = account()
    capabilities = ["tasks", "memory"] if initially_allowed else ["tasks"]
    device = client.post("/api/devices", json=dict(name="Lumen synthetic device", capabilities=capabilities)).json()
    task = running(client, user)
    with connection() as db:
        task = db.execute("UPDATE tasks SET tool_device_id=%s WHERE id=%s RETURNING *", (device["id"], task["id"])).fetchone()
    with native_tools.binding(task, lambda: None) as native:
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        assert ("lumen_notes_read" in {row["name"] for row in listing}) is initially_allowed
        if initially_allowed:
            client.put("/api/devices/" + device["id"] + "/permissions", json=dict(capabilities=["tasks"])).raise_for_status()
        assert "lumen_notes_read" not in {row["name"] for row in rpc(native, "tools/list", identity=2).json()["result"]["tools"]}
        result = rpc(native, "tools/call", dict(name="lumen_notes_read", arguments=dict(id=str(uuid4()))), 3).json()["result"]
        assert result["isError"]
    assert assistant_tools.history(task) == []


def test_native_project_catalogue_keeps_stored_project_boundary(isolated_database):
    from test_project_chat import setup, start

    client, _, project, _ = setup()
    queued = start(client, project).json()["task"]
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' WHERE id=%s RETURNING *", (queued["id"],)).fetchone()
    with native_tools.binding(task, lambda: None) as native:
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        assert names == {"lumen_project_read", "lumen_project_source_read", "lumen_project_source_describe",
                         "lumen_project_tasks", "lumen_project_task_read", "lumen_wait", "lumen_conversation_read",
                         "lumen_project_watch_read", "lumen_project_watch_propose", "lumen_project_watch_control"}
        result = rpc(native, "tools/call", dict(name="lumen_system_status", arguments={}), 2).json()["result"]
        assert result["isError"]
    assert assistant_tools.history(task) == []


def test_native_learning_does_not_inherit_ordinary_application_tools():
    from server.memory_agent import LearningSession, TOOLS

    learning = LearningSession("I prefer the synthetic train", [], {})
    with native_tools.binding({}, lambda: None, learning=learning) as native:
        names = {row["name"] for row in rpc(native, "tools/list").json()["result"]["tools"]}
        assert names == {row["name"] for row in TOOLS}
        rejected = rpc(native, "tools/call", dict(name="lumen_system_status", arguments={}), 2).json()["result"]
        assert rejected["isError"]
        context = rpc(native, "tools/call", dict(name="lumen_memory_learning_context", arguments={}), 3).json()["result"]
        assert not context.get("isError")


def memory(client, user, body="Prefer the bus", confirmed=True):
    result = client.post(
        "/api/documents",
        json=dict(
            kind="memory",
            title="Travel preference",
            body=body,
            confirmed=confirmed,
        ),
    )
    result.raise_for_status()
    return result.json()


def test_native_binding_retries_scope_approval_and_new_read(isolated_database):
    client, user = account()
    other, stranger = account()
    old = memory(client, user)
    foreign = memory(other, stranger, "Foreign memory")
    memory(client, user, "Unconfirmed memory", False)
    task = running(client, user)
    expected_names = {row["name"] for row in assistant_tools.catalogue(task)}
    with native_tools.binding(task, lambda: None) as native:
        task["data_owner"] = DataOwner(stranger['id'])  # Binding owns an immutable task snapshot.
        assert rpc(native, "tools/list", token="wrong").status_code == 401
        listing = rpc(native, "tools/list").json()["result"]["tools"]
        assert {r["name"] for r in listing} == expected_names
        result = rpc(
            native, "tools/call", dict(name="lumen_memory_list", arguments={"query": "Travel"}), 2
        ).json()["result"]
        rows = json.loads(result["content"][0]["text"])
        assert [r["id"] for r in rows] == [old["id"]]
        injected = rpc(
            native,
            "tools/call",
            dict(name="lumen_memory_list", arguments={"workspace_id": str(stranger['id'])}),
            20,
        ).json()["result"]
        assert injected["isError"]
        args = dict(id=old["id"], revision=old["revision"], title=old["title"], body="Prefer the train")
        response = rpc(native, "tools/call", dict(name="lumen_memory_propose", arguments=args), 3).json()[
            "result"
        ]
        assert not response.get("isError")
        repeated = rpc(native, "tools/call", dict(name="lumen_memory_propose", arguments=args), 3).json()[
            "result"
        ]
        assert json.loads(response["content"][0]["text"]) == json.loads(repeated["content"][0]["text"])
        previews = client.get(f"/api/tasks/{task['id']}/proposals").json()
        assert len(previews) == 1
        assert client.get("/api/documents/" + old["id"]).json()["body"] == "Prefer the bus"
    with pytest.raises(httpx.ConnectError):
        rpc(native, "tools/list")
    proposal = previews[0]
    assert proposal["before"]["kind"] == "memory"
    assert other.post(f"/api/proposals/{proposal['id']}/approve").status_code == 404
    applied = client.post(f"/api/proposals/{proposal['id']}/approve").json()
    assert applied["id"] == old["id"] and applied["revision"] == old["revision"] + 1
    assert applied["source_task"] == str(task["id"])
    fresh = running(client, user)
    with native_tools.binding(fresh, lambda: None) as another:
        assert rpc(another, "tools/list", token=native["token"]).status_code == 401
        rows = json.loads(
            rpc(another, "tools/call", dict(name="lumen_memory_list", arguments={"query": "Travel"})).json()[
                "result"
            ]["content"][0]["text"]
        )
        assert len(rows) == 1 and rows[0]["body"] == "Prefer the train"
        denied = rpc(
            another,
            "tools/call",
            dict(name="lumen_memory_propose", arguments={**args, "id": foreign["id"]}),
            2,
        ).json()["result"]
        assert denied["isError"]


def test_memory_stale_revision_unconfirmed_and_duplicate_write(isolated_database):
    client, user = account()
    old = memory(client, user)
    task = running(client, user)
    args = dict(id=old["id"], revision=old["revision"], title=old["title"], body="Train")
    preview = assistant_tools.invoke(task, "lumen_memory_propose", args, uuid4())
    newer = assistant_tools.invoke(task, "lumen_memory_propose", args, uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda p: client.post(f"/api/proposals/{p['id']}/approve").status_code, (preview, newer))
        )
    assert sorted(results) == [200, 409]
    with pytest.raises(HTTPException) as stale:
        assistant_tools.invoke(task, "lumen_memory_propose", args, uuid4())
    assert stale.value.status_code == 409
    hidden = memory(client, user, confirmed=False)
    with pytest.raises(HTTPException):
        assistant_tools.invoke(task, "lumen_memory_propose", {**args, "id": hidden["id"]}, uuid4())
    with native_tools.binding(task, lambda: None) as native:
        request = dict(name="lumen_memory_propose", arguments=dict(title="Other", body="Keep once"))
        assert not rpc(native, "tools/call", request, 1).json()["result"].get("isError")
        assert rpc(native, "tools/call", request, 2).json()["result"]["isError"]
        with pytest.raises(RuntimeError):
            native["check"]()


def test_uncertain_write_stops_connection_and_later_binding(isolated_database, monkeypatch):
    client, user = account()
    prefs = client.get("/api/memory/preferences").json()
    client.put("/api/memory/preferences", json=dict(prefs, enabled=True)).raise_for_status()
    task = running(client, user)
    invoke = assistant_tools.invoke

    def lost_ack(*args):
        invoke(*args)
        raise OSError("Simulated lost commit acknowledgment")

    monkeypatch.setattr(assistant_tools, "invoke", lost_ack)
    request = dict(name="lumen_memory_propose", arguments=dict(title="Once", body="One durable preview"))
    with native_tools.binding(task, lambda: None) as native:
        assert rpc(native, "tools/call", request, 1).json()["result"]["isError"]
        with pytest.raises(RuntimeError):
            native["check"]()
        request["arguments"]["body"] = "Changed retry must not write"
        assert rpc(native, "tools/call", request, 2).json()["result"]["isError"]
    monkeypatch.setattr(assistant_tools, "invoke", invoke)
    with native_tools.binding(task, lambda: None) as fresh:
        assert rpc(fresh, "tools/call", request, 1).json()["result"]["isError"]
    assert len(client.get(f"/api/tasks/{task['id']}/proposals").json()) == 1


def test_native_failed_start_removes_process_and_profile(monkeypatch, tmp_path, isolated_database, engine_sdk):
    from server import engine

    client, user = account()
    task = running(client, user)
    binary = tmp_path / "engine"
    binary.touch()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(binary))
    monkeypatch.setattr(engine, "load_config", lambda _: dict(provider="fixture", model="fixture/model"))

    class Failed:
        def poll(self):
            return 126

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 126

    monkeypatch.setattr(engine.subprocess, "Popen", lambda *args, **kwargs: Failed())
    with pytest.raises(RuntimeError, match="Engine-Isolation"):
        native_tools.run(task, "", lambda: None, None)
    assert not engine._processes
    assert not list(tmp_path.glob("engines/*/*/native/*"))


@pytest.mark.parametrize("change", ["cancel", "generation", "role", "device", "source"])
def test_native_revocation_stops_before_write(isolated_database, change):
    client, user = account()
    task = running(client, user)
    old = memory(client, user)
    project = None
    if change == 'role':
        from test_projects import collection
        manager, person = account(); project = collection(manager)
        with connection() as db:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')", (project['id'],user['id']))
            scope = DataOwner(person['id'],UUID(project['id']))
            task = db.execute('UPDATE tasks SET data_owner=%s WHERE id=%s RETURNING *', (scope,task['id'])).fetchone()
            db.execute('UPDATE documents SET data_owner=%s WHERE id=%s', (scope,old['id']))
    device = client.post(
        "/api/devices", json=dict(name="Native test", capabilities=["tasks", "memory"])
    ).json()
    task["tool_device_id"] = device["id"]

    def check():
        from server.service_tasks import guard

        with connection(user["id"]) as db:
            guard(db, task["id"], {"id": user["id"]}, task["generation"], ("running",))
            assistant_tools.validate_reads(db, task, [str(task["id"])])

    with native_tools.binding(task, check) as native:
        assert (
            not rpc(native, "tools/call", dict(name="lumen_memory_list", arguments={}), 1)
            .json()["result"]
            .get("isError")
        )
        with connection() as db:
            if change == "cancel":
                db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
            elif change == "generation":
                db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
            elif change == "role":
                db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (project['id'],user['id']))
            elif change == "device":
                db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
            else:
                db.execute("UPDATE documents SET confirmed=false WHERE id=%s", (old["id"],))
        response = rpc(
            native,
            "tools/call",
            dict(name="lumen_memory_propose", arguments=dict(title="Blocked", body="Must not write")),
            2,
        ).json()["result"]
        assert response["isError"]
    with connection() as db:
        assert (
            db.execute("SELECT count(*) n FROM proposals WHERE task_id=%s", (task["id"],)).fetchone()["n"]
            == 0
        )


def test_native_read_and_forget_require_current_revision_and_user_preview(isolated_database):
    client, user = account()
    old = memory(client, user)
    task = running(client, user)
    with native_tools.binding(task, lambda: None) as native:
        read = rpc(
            native, "tools/call", dict(name="lumen_memory_read", arguments=dict(id=old["id"])), 101
        ).json()["result"]
        assert json.loads(read["content"][0]["text"])["revision"] == old["revision"]
        response = rpc(
            native,
            "tools/call",
            dict(name="lumen_memory_forget", arguments=dict(id=old["id"], revision=old["revision"])),
            102,
        ).json()["result"]
        proposal = json.loads(response["content"][0]["text"])
        assert proposal["operation"] == "forget" and proposal["state"] == "pending"
        assert client.get("/api/documents/" + old["id"]).status_code == 200
    saved = client.post("/api/proposals/" + proposal["id"] + "/approve", json={})
    assert saved.status_code == 200, saved.text
    assert saved.json()["deleted"] and saved.json()["body"] == ""
    assert client.get("/api/documents/" + old["id"]).status_code == 404
    assert client.post("/api/proposals/" + proposal["id"] + "/approve", json={}).status_code == 409


def test_tool_history_rejects_replaced_revisions_and_disabled_memory(isolated_database):
    client,user=account();old=memory(client,user);task=running(client,user)
    assistant_tools.execute(task,'lumen_memory_read',dict(id=old['id']),uuid4(),lambda:None)
    assert len(assistant_tools.history(task))==1
    client.patch('/api/documents/'+old['id'],json=dict(title=old['title'],body='New decision',revision=old['revision'],confirmed=True)).raise_for_status()
    with pytest.raises(HTTPException):assistant_tools.history(task)
    with connection(user['id']) as db:
        with pytest.raises(HTTPException):assistant_tools.validate_reads(db,task,[str(task['id'])])
    fresh=running(client,user)
    assistant_tools.execute(fresh,'lumen_memory_read',dict(id=old['id']),uuid4(),lambda:None)
    prefs=client.get('/api/memory/preferences').json()
    client.put('/api/memory/preferences',json=dict(prefs,enabled=False)).raise_for_status()
    with pytest.raises(HTTPException):assistant_tools.history(fresh)
