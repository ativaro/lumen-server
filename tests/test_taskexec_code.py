"""A Code turn in the native task body, against the synthetic project runtime.

The runtime's engine is a stand-in that answers the turn and, while it "works", asks the turn's
own tool listener what the turn may use.
"""
import json
from uuid import uuid4

import httpx
import pytest

import native_worker
import service_keys as engine
from database import connection
from test_auth import account

PROVIDER_KEY = "synthetic-provider-secret"


@pytest.fixture
def project(monkeypatch, code_runtime, isolated_database, rust_server):
    """An account with a provider connection, a Code project and its synthetic runtime."""
    client, user = account()
    cfg = {"provider": "synthetic", "model": "synthetic/test", "api_key": PROVIDER_KEY}
    with connection() as db:
        db.execute("INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)",
                   (user["id"], engine.cipher().encrypt(json.dumps(cfg).encode()).decode()))
    entry = client.post("/api/code-library", json={"kind": "code", "title": "Native turn"}).json()
    base = "/api/code-library/" + entry["id"] + "/runtime"
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    seen = {}

    def reply(method, path, body):
        if path == "engine/session/ses_turn/message":
            opened = next(call["body"] for call in code_runtime.calls if call["path"] == "open")
            server = opened["configuration"]["mcp"]["lumen"]
            listed = httpx.post(server["url"], timeout=20, json=dict(jsonrpc="2.0", id=1, method="tools/list"),
                                headers={**server["headers"], "Accept": "application/json, text/event-stream"})
            seen["tools"] = {tool["name"] for tool in listed.json()["result"]["tools"]}
            if seen.get("stdio"):
                echo = opened["configuration"]["mcp"]["s_echo"]
                ask = lambda number, method, params: httpx.post(  # noqa: E731
                    echo["url"], timeout=20, headers={**echo["headers"], "Accept": "application/json, text/event-stream"},
                    json=dict(jsonrpc="2.0", id=number, method=method, params=params)).json()
                seen["stdio"] = [ask(1, "tools/list", {}),
                                 ask(2, "tools/call", {"name": "echo", "arguments": {"text": "über SSH"}})]
            if seen.get("foreign"):
                seen["foreign"] = httpx.post(
                    server["url"], timeout=20, headers={**server["headers"], "Accept": "application/json, text/event-stream"},
                    json=dict(jsonrpc="2.0", id=2, method="tools/call",
                              params=dict(name="lumen_notes_search", arguments={"query": "x"}))).json()
            return 200, seen.get("answer", {"info": {}, "parts": [
                {"type": "tool", "tool": "edit"}, {"type": "text", "text": "Datei angelegt."},
                {"type": "text", "synthetic": True, "text": "intern"}]})
        stdio = {"fingerprint": "f" * 64, "names": ["echo"] if seen.get("stdio") else []}
        if path.startswith("stdio/") and path.endswith("/keepalive"):
            return 200, stdio
        if path.startswith("stdio/") and path.endswith("/echo"):
            if body["method"] == "tools/list":
                return 200, {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
            return 200, {"content": [{"type": "text", "text": body["params"]["arguments"]["text"]}]}
        return 200, {
            "engine/session/ses_turn": {"id": "ses_turn"},
            "model-info": {"npm": "@ai-sdk/openai", "url": ""},
            "stdio": stdio,
            "execution": {"available": seen.get("target", False)},
        }.get(path, {"head": "a" * 40})

    code_runtime.reply = reply
    return dict(client=client, user=user, base=base, runtime=code_runtime, seen=seen)


def turn(project, mode="build"):
    reply = project["client"].post(project["base"] + "/turns", json=dict(
        entry_revision=1, prompt="Lege die Datei an.", mode=mode, session_id="ses_turn", idempotency_key=str(uuid4())))
    assert reply.status_code == 200, reply.text
    native_worker.execute(reply.json()["id"])
    with connection() as db:
        return db.execute("SELECT * FROM tasks WHERE id=%s", (reply.json()["id"],)).fetchone()


def opened(project):
    return [call for call in project["runtime"].calls if call["path"] == "open"][-1]["body"]


def test_build_turn_answers_through_its_own_listener_and_keeps_the_provider_key(project):
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    assert task["result"] == "Datei angelegt." and task["artifact_id"] is None
    body = opened(project)
    assert body["mode"] == "build" and body["session_id"] == "ses_turn"
    options = body["configuration"]
    provider = options["provider"]["synthetic"]
    assert options["enabled_providers"] == ["synthetic"]
    # OpenCode reaches the provider only through this run's listener, with the run's own token.
    assert provider["npm"] == "@ai-sdk/openai" and provider["models"] == {"test": {"name": "test"}}
    assert provider["options"]["baseURL"] == f"http://127.0.0.1:{body['broker_port']}/model"
    assert PROVIDER_KEY not in json.dumps(body) and len(provider["options"]["apiKey"]) >= 32
    assert options["mcp"]["lumen"]["headers"] == {"Authorization": "Bearer " + provider["options"]["apiKey"]}
    # Without an execution target the turn edits files but runs nothing.
    assert options["permission"] == {"*": "allow", "external_directory": "deny", "lumen_*": "allow", "bash": "deny"}
    assert "No build or test execution target is configured" in options["agent"]["lumen-code"]["prompt"]
    # The turn has its project's capabilities, external browsers and the bounded wait; nothing else.
    tools = project["seen"]["tools"]
    assert {"lumen_code_git", "lumen_code_material_read", "lumen_code_process_start", "lumen_wait",
            "lumen_browser_start"} <= tools
    assert not {name for name in tools if not name.startswith(("lumen_code_", "lumen_browser_"))} - {"lumen_wait"}
    message = next(call for call in project["runtime"].calls if call["path"].endswith("/message"))
    assert message["authorization"] == "Bearer " + "synthetic-runtime-token-" * 2
    assert message["body"]["model"] == {"providerID": "synthetic", "modelID": "test"}
    assert message["body"]["parts"] == [{"type": "text", "text": "Lege die Datei an."}]
    assert any(call["path"] == "engine/session/ses_turn/abort" for call in project["runtime"].calls)


def test_plan_turn_only_reads_and_a_target_allows_commands(project):
    project["seen"]["target"] = True
    task = turn(project, mode="plan")
    assert task["state"] == "completed", task["error"]
    options = opened(project)["configuration"]
    assert options["permission"] == {"*": "allow", "external_directory": "deny", "lumen_*": "allow", "edit": "deny"}
    assert "explicitly selected external SSH build machine" in options["agent"]["lumen-code"]["prompt"]
    assert project["seen"]["tools"] == {"lumen_code_material_read", "lumen_code_process_status"}
    assert not any(call["path"] == "stdio" for call in project["runtime"].calls)


@pytest.mark.parametrize("answer,error", [
    ({"info": {"finish": "length"}, "parts": [{"type": "text", "text": "Halb"}]}, "Antwortlimit"),
    ({"info": {}, "parts": [{"type": "tool", "tool": "edit"}]}, "keine abschließende Antwort"),
    ({"info": {"error": {"name": "ProviderError", "data": {"message": "Quota exceeded"}}}, "parts": []},
     "OpenCode: Quota exceeded"),
])
def test_a_turn_without_a_real_final_answer_fails_by_name(project, answer, error):
    project["seen"]["answer"] = answer
    task = turn(project)
    assert task["state"] == "failed" and error in task["error"]


def test_a_tool_outside_the_project_ends_the_tool_connection_and_the_turn(project):
    project["seen"]["foreign"] = True
    task = turn(project)
    refused = project["seen"]["foreign"]["result"]
    assert refused["isError"] is True and "stopped this tool connection" in refused["content"][0]["text"]
    assert task["state"] == "failed", task["result"]
    with connection() as db:
        assert not db.execute("SELECT 1 FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchone()


def test_changed_model_connection_ends_the_turn(project, monkeypatch):
    original = project["runtime"].reply

    def changing(method, path, body):
        if path == "execution":
            with connection() as db:
                db.execute("UPDATE providers SET config_cipher=%s WHERE user_id=%s", (engine.cipher().encrypt(
                    json.dumps({"provider": "synthetic", "model": "synthetic/other"}).encode()).decode(),
                    project["user"]["id"]))
        return original(method, path, body)

    project["runtime"].reply = changing
    task = turn(project)
    assert (task["state"], task["error"]) == ("failed", "Die Modellanbindung wurde geändert. Bitte erneut senden.")
    assert not any(call["path"].endswith("/message") for call in project["runtime"].calls)


def test_a_selected_program_on_the_target_is_relayed_with_its_fingerprint_and_closed(project):
    project["seen"].update(target=True, stdio=True)
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    listed, called = project["seen"]["stdio"]
    assert listed["result"]["tools"][0]["name"] == "echo"
    assert called["result"]["content"][0]["text"] == "über SSH"
    relayed = [call for call in project["runtime"].calls if call["path"].startswith("stdio/") and call["path"].endswith("/echo")]
    assert [call["body"]["method"] for call in relayed] == ["tools/list", "tools/call"]
    assert all(call["body"]["fingerprint"] == "f" * 64 for call in relayed)
    binding = relayed[0]["path"].split("/")[1]
    # The turn's binding is closed on the runtime when the turn ends.
    assert any(call["method"] == "DELETE" and call["path"] == "stdio/" + binding for call in project["runtime"].calls)
