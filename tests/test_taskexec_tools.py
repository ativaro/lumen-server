"""Tools of a native task run (`rust/src/tool_dispatch.rs`): catalogue, receipts and replay rules.

The scripted model reaches the run's own listener exactly as an engine would.
"""
import json
from uuid import uuid4

import pytest

import native_worker
from server.db import connection
from test_auth import account
from test_native_tools import rpc
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture: a synthetic TLS MCP peer)
from test_taskexec import note, submit


def call(native, name, arguments, identity):
    return rpc(native, "tools/call", {"name": name, "arguments": arguments}, identity).json()["result"]


def value(result):
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


def receipts(identity):
    with connection() as db:
        return db.execute("SELECT * FROM assistant_tool_calls WHERE task_id=%s ORDER BY created,id", (identity,)).fetchall()


def run(identity):
    step = native_worker.step(f"execute:{identity}:1")
    with connection() as db:
        return step, db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()


def test_tools_are_listed_called_recorded_and_replayed(monkeypatch, isolated_database, rust_server):
    client, user = account()
    source = note(client, "Plan", "Synthetic source body", ai_allowed=True)
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["names"] = {tool["name"] for tool in rpc(native, "tools/list").json()["result"]["tools"]}
        found = value(call(native, "lumen_notes_search", {"query": "Plan"}, 2))
        seen["read"] = value(call(native, "lumen_notes_read", {"id": source["id"]}, 3))
        # A retried request returns its recorded result without a second receipt.
        assert value(call(native, "lumen_notes_read", {"id": source["id"]}, 3)) == seen["read"]
        seen["invalid"] = call(native, "lumen_notes_read", {"id": source["id"], "extra": True}, 4)
        seen["found"] = [row["id"] for row in found]
        check()
        return "Synthetic answer"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert step == {"ran": "native"} and task["state"] == "completed", task["error"]
    assert seen["found"] == [source["id"]] and seen["read"]["id"] == source["id"]
    assert {"lumen_notes_search", "lumen_notes_create", "lumen_conversation_read", "lumen_wait"} <= seen["names"]
    # Tools of a Code turn or project conversation do not belong to an ordinary task.
    assert not {"lumen_code_git", "lumen_project_source_read", "lumen_code_material_read"} & seen["names"]
    assert seen["invalid"]["isError"] and "inputSchema" in json.loads(seen["invalid"]["content"][0]["text"])
    rows = receipts(identity)
    assert [(row["name"], row["state"]) for row in rows] == [
        ("lumen_notes_search", "completed"), ("lumen_notes_read", "completed"), ("lumen_notes_read", "failed")]
    assert rows[1]["sources"] == [source["id"]] and rows[1]["source_revisions"] == {source["id"]: 1}
    assert rows[2]["error"] == "Ungültige Werkzeugparameter."


def test_a_repeated_write_stops_the_connection_and_fails_the_run(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        arguments = {"title": "Synthetic note", "body": "Written once"}
        seen["first"] = value(call(native, "lumen_notes_create", arguments, 2))
        seen["again"] = call(native, "lumen_notes_create", arguments, 3)
        seen["after"] = call(native, "lumen_notes_search", {}, 4)
        check()
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    stopped = "Lumen stopped this tool connection. Check the task before retrying."
    assert seen["first"]["id"] and seen["again"]["isError"] and seen["again"]["content"][0]["text"] == stopped
    assert seen["after"]["isError"]
    assert task["state"] == "failed" and not task["result"]
    assert [row["name"] for row in receipts(identity)] == ["lumen_notes_create"]
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE title='Synthetic note'").fetchone()["n"] == 1


def test_accounts_with_services_keep_the_bridged_body(isolated_database, rust_server):
    client, user = account()
    identity = submit(client, tools=True)
    with connection() as db:
        db.execute("""INSERT INTO service_access(id,user_id,data_owner,title,origin,config_cipher)
            SELECT %s,id,(id,NULL)::lumen_data_owner,'Synthetic','https://service.invalid','' FROM users WHERE id=%s""",
                   (uuid4(), user["id"]))
    assert native_worker.step(f"execute:{identity}:1") == {"ran": "bridge"}


def test_task_context_tools_resources_and_interrupted_receipts(monkeypatch, isolated_database, rust_server):
    client, user = account()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        seen["wait"] = value(call(native, "lumen_wait", {"seconds": 0}, 2))
        seen["tasks"] = value(call(native, "lumen_tasks_list", {}, 3))
        seen["turns"] = value(call(native, "lumen_conversation_read", {}, 4))
        # An earlier call whose outcome is unknown ends the connection; nothing is repeated.
        with connection() as db:
            db.execute("""INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments)
                SELECT %s,id,data_owner,actor_id,'lumen_notes_create','{}' FROM tasks WHERE id=%s""", (uuid4(), task["id"]))
        seen["after"] = call(native, "lumen_wait", {"seconds": 0}, 5)
        check()  # as every engine does before it returns an answer
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    assert seen["wait"]["requested_seconds"] == 0
    assert identity in {row["id"] for row in seen["tasks"]}
    assert "turns" in seen["turns"] or "evidence" in seen["turns"]
    assert seen["after"]["isError"] and task["state"] == "failed"
    rows = {row["name"]: row for row in receipts(identity) if row["state"] == "completed"}
    assert set(rows) == {"lumen_wait", "lumen_tasks_list", "lumen_conversation_read"}
    # What the task list showed is recorded as a source of this answer; the conversation text is sealed.
    assert rows["lumen_tasks_list"]["source_revisions"]["task:" + identity] is True
    assert set(rows["lumen_conversation_read"]["result"]) == {"_conversation_cipher"}
    assert "_conversation" in rows["lumen_conversation_read"]["source_revisions"]


def test_remote_connections_reach_the_engine_only_through_the_runs_listener(monkeypatch, peer, isolated_database, rust_server):
    import httpx

    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, user = account()
    saved = client.post("/api/services/mcp", json=dict(
        id=str(uuid4()), revision=0, title="Synthetic MCP", url=peer["origin"] + "/mcp",
        headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True))
    assert saved.status_code == 200, saved.text
    service = saved.json()
    seen = {}

    def respond(task, context, check, progress):
        native = task["_native"]
        (alias, entry), = native["remote_mcp"].items()
        seen["entry"] = (alias, entry)
        message = dict(jsonrpc="2.0", id=1, method="tools/list")
        headers = {**entry["headers"], "Accept": "application/json, text/event-stream"}
        seen["listed"] = httpx.post(entry["url"], json=message, headers=headers, timeout=10)
        seen["status"] = value(call(native, "lumen_vault_mcp_status", {}, 2))
        # A revoked connection ends the run at its next check.
        client.delete("/api/services/" + service["id"]).raise_for_status()
        check()
        return "Never published"

    monkeypatch.setattr(native_worker, "respond", respond)
    identity = submit(client, tools=True)
    step, task = run(identity)
    alias, entry = seen["entry"]
    assert alias == "m_" + service["id"].replace("-", "")[:12]
    assert entry["url"].startswith("http://127.0.0.1:") and entry["url"].endswith("/remote/" + service["id"])
    assert "synthetic-mcp-secret" not in json.dumps(entry)
    assert seen["listed"].status_code == 200, seen["listed"].text
    assert "read_state" in seen["listed"].text and "synthetic-mcp-secret" not in seen["listed"].text
    assert [row["id"] for row in seen["status"]] == [service["id"]] and seen["status"][0]["credential_source"] == "stored"
    assert step == {"ran": "native"} and task["state"] == "failed"
