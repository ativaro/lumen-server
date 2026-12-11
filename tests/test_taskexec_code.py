"""A Code turn in the native task body, against the synthetic project runtime.

The runtime's engine is a stand-in that answers the turn and, while it "works", asks the turn's
own tool listener what the turn may use.
"""
import json
import threading
import time
from uuid import uuid4

import httpx
import pytest

import native_worker
import service_keys as engine
import tool_dispatch
from database import connection
from test_auth import account

PROVIDER_KEY = "synthetic-provider-secret"
# The tools of a Code project (`needs: code`), and the two that wait for B3 of the Code turn (`needs: resumable`).
PROJECT_TOOLS = {"lumen_code_git", "lumen_code_material_read", "lumen_code_ports", "lumen_code_process_start",
                 "lumen_code_process_status", "lumen_code_process_stop", "lumen_code_result"}
UNTIL_B3 = {"lumen_wake", "lumen_subtask"}
PLANNED = {"lumen_code_material_read", "lumen_code_process_status"}


def permission(**more):
    """What the engine of a turn may use: its files, helpers, Lumen's tools; no web of its own."""
    return {"*": "deny", "external_directory": "deny", "lumen_*": "allow", **{name: "allow" for name in (
        "read", "glob", "grep", "list", "lsp", "skill", "task", "todowrite", "question", "doom_loop")}, **more}


@pytest.fixture
def project(monkeypatch, code_runtime, isolated_database, rust_server):
    """An account with a provider connection, a Code project and its synthetic runtime."""
    client, user = account()
    cfg = {"provider": "openai", "model": "openai/test", "api_key": PROVIDER_KEY}
    with connection() as db:
        db.execute("INSERT INTO providers(user_id,config_cipher) VALUES(%s,%s)",
                   (user["id"], engine.cipher().encrypt(json.dumps(cfg).encode()).decode()))
    entry = client.post("/api/code-library", json={"kind": "code", "title": "Native turn"}).json()
    base = "/api/code-library/" + entry["id"] + "/runtime"
    assert client.post(base + "/create", json={"entry_revision": 1}).status_code == 200
    seen = {"aborted": threading.Event()}

    def reply(method, path, body):
        if path == "engine/session/ses_turn/message" and method == "GET":
            # The turn's session as the runtime holds it: the first read is before the prompt, the later ones while it works.
            return seen.get("session", lambda reads: (200, []))(len(reads_of(code_runtime)))
        if path == "engine/session/ses_turn/abort":
            seen["aborted"].set()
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
            if seen.get("call"):
                name, arguments = seen["call"]
                seen["called"] = httpx.post(
                    server["url"], timeout=20, headers={**server["headers"], "Accept": "application/json, text/event-stream"},
                    json=dict(jsonrpc="2.0", id=2, method="tools/call", params=dict(name=name, arguments=arguments))).json()
            seen.get("hold", lambda: None)()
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
            "stdio": stdio,
            "execution": {"available": seen.get("target", False)},
        }.get(path, {"head": "a" * 40})

    code_runtime.reply = reply
    return dict(client=client, user=user, base=base, runtime=code_runtime, seen=seen)


def reads_of(runtime):
    """The reads of the turn's session so far (the first is before the prompt)."""
    return [call for call in runtime.calls if call["method"] == "GET" and call["path"] == "engine/session/ses_turn/message"]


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
    provider = options["provider"]["openai"]
    assert options["enabled_providers"] == ["openai"]
    # How the model is reached comes from the engine's model list: the runtime is asked for nothing that starts an engine
    # there before the turn's own `open` (a read of the conversation meanwhile stopped it; staging, 10.12.2026).
    asked = [call["path"] for call in project["runtime"].calls]
    assert "model-info" not in asked and asked.count("open") == 1, asked
    # OpenCode reaches the provider only through this run's listener, with the run's own token.
    assert provider["npm"] == "@ai-sdk/openai" and provider["models"] == {"test": {"name": "test"}}
    assert provider["options"]["baseURL"] == f"http://127.0.0.1:{body['broker_port']}/model"
    assert PROVIDER_KEY not in json.dumps(body) and len(provider["options"]["apiKey"]) >= 32
    assert options["mcp"]["lumen"]["headers"] == {"Authorization": "Bearer " + provider["options"]["apiKey"]}
    # Without an execution target the turn edits files but runs nothing; OpenCode's own web (`webfetch`, `websearch`) is off:
    # the network is reached through Lumen's tools only, with their guardrails.
    assert options["permission"] == permission(edit="allow")
    assert "No build or test execution target is configured" in options["agent"]["lumen-code"]["prompt"]
    # The turn has the one catalogue by the person's rights, as any run of hers has it: the seven tools of its project
    # (`needs: code`) are added, and the two that wait for B3 (`needs: resumable`) are not offered yet.
    tools = project["seen"]["tools"]
    # An ordinary run of the same person, with her connected tools on as for every turn she sends (the Vault's tools ask for it).
    other = native_worker.running_task(project["user"], tools_enabled=True)
    ordinary = {tool["name"] for tool in tool_dispatch.listed(other)}
    assert tools == (ordinary - UNTIL_B3) | PROJECT_TOOLS, tools ^ ordinary
    assert {"lumen_notes_search", "lumen_conversation_read", "lumen_wait", "lumen_web_read", "lumen_web_search"} <= tools
    assert not PROJECT_TOOLS & ordinary and UNTIL_B3 <= ordinary
    message = next(call for call in project["runtime"].calls if call["path"].endswith("/message") and call["method"] == "POST")
    # The turn reads its session before the prompt: what is in it then is not the turn's.
    assert [call["method"] for call in project["runtime"].calls if call["path"].endswith("/message")] == ["GET", "POST"]
    assert message["authorization"] == "Bearer " + "synthetic-runtime-token-" * 2
    assert message["body"]["model"] == {"providerID": "openai", "modelID": "test"}
    assert message["body"]["parts"] == [{"type": "text", "text": "Lege die Datei an."}]
    assert any(call["path"] == "engine/session/ses_turn/abort" for call in project["runtime"].calls)


def test_plan_turn_only_reads_and_a_target_allows_commands(project):
    project["seen"]["target"] = True
    task = turn(project, mode="plan")
    assert task["state"] == "completed", task["error"]
    options = opened(project)["configuration"]
    # Planning edits nothing and runs no command, whatever the target is.
    assert options["permission"] == permission()
    assert "explicitly selected external SSH build machine" in options["agent"]["lumen-code"]["prompt"]
    # Planning is the policy „nur lesen“ of every run: reading tools of the person's rights and the project's two reading
    # tools and the reading of a cut result; nothing that writes, no shell, no web.
    tools = project["seen"]["tools"]
    assert PLANNED <= tools and not (PROJECT_TOOLS - PLANNED) & tools
    assert "lumen_conversation_read" in tools, "a result cut at the one limit is read on with it"
    assert not {name for name in tools if tool_dispatch.TOOLS.get(name, {}).get("writes")}, tools
    assert not {"lumen_computer_run", "lumen_web_read", "lumen_web_search", "lumen_wake", "lumen_subtask"} & tools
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


def test_a_tool_of_the_one_catalogue_runs_in_a_code_turn_with_its_receipt_like_in_any_run(project):
    project["seen"]["call"] = ("lumen_notes_search", {"query": "x"})
    task = turn(project)
    answered = project["seen"]["called"]["result"]
    assert answered["isError"] is False, answered
    assert task["state"] == "completed", task["error"]
    with connection() as db:
        receipts = db.execute("SELECT name,state FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchall()
    assert [(row["name"], row["state"]) for row in receipts] == [("lumen_notes_search", "completed")]


@pytest.mark.parametrize("name,arguments", [("lumen_wake", {}), ("lumen_subtask", {"titel": "t", "auftrag": "a"})])
def test_waking_and_subtasks_stay_out_of_a_code_turn_until_b3(project, name, arguments):
    """Interim by decision of 09.12.2026: not offered, and a call that is made anyway ends the tool connection as for any tool
    the run may not use. Only B3 of the Code turn takes this away (`needs: resumable`)."""
    project["seen"]["call"] = (name, arguments)
    task = turn(project)
    assert name not in project["seen"]["tools"]
    refused = project["seen"]["called"]["result"]
    assert refused["isError"] is True and "stopped this tool connection" in refused["content"][0]["text"]
    assert task["state"] == "failed", task["result"]
    with connection() as db:
        assert not db.execute("SELECT 1 FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchone()


def test_the_tools_of_a_code_project_exist_in_no_other_run(project):
    ordinary = native_worker.running_task(project["user"])
    assert not PROJECT_TOOLS & {tool["name"] for tool in tool_dispatch.catalogue(ordinary)}
    for number, name in enumerate(sorted(PROJECT_TOOLS)):
        answer = tool_dispatch.call(ordinary, "lumen_tool_call", {"name": name, "arguments": {}}, number)
        assert answer["isError"] and "not_available" in answer["content"][0]["text"], name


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
    assert not any(call["path"].endswith("/message") and call["method"] == "POST" for call in project["runtime"].calls)


def test_a_selected_program_on_the_target_is_relayed_with_its_fingerprint_and_closed(project):
    project["seen"].update(target=True, stdio=True)
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    # The command is one of the engine's tools, by the name of its connection; with a target a Build turn runs commands.
    assert opened(project)["configuration"]["permission"] == permission(edit="allow", bash="allow", **{"s_echo_*": "allow"})
    listed, called = project["seen"]["stdio"]
    assert listed["result"]["tools"][0]["name"] == "echo"
    assert called["result"]["content"][0]["text"] == "über SSH"
    relayed = [call for call in project["runtime"].calls if call["path"].startswith("stdio/") and call["path"].endswith("/echo")]
    assert [call["body"]["method"] for call in relayed] == ["tools/list", "tools/call"]
    assert all(call["body"]["fingerprint"] == "f" * 64 for call in relayed)
    binding = relayed[0]["path"].split("/")[1]
    # The grant stays bound to the target while the turn's tools are checked: the turn asked the runtime again and again.
    kept = [call for call in project["runtime"].calls if call["path"] == f"stdio/{binding}/keepalive"]
    assert kept and all(call["body"] == {"fingerprint": "f" * 64} for call in kept)
    # The turn's binding is closed on the runtime when the turn ends.
    assert any(call["method"] == "DELETE" and call["path"] == "stdio/" + binding for call in project["runtime"].calls)


def assistant(identity, steps=1, tokens=1):
    """One message of the model in the session: its steps and tokens, as the engine keeps them."""
    return {"info": {"id": identity, "role": "assistant", "tokens": {"input": tokens, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}}},
            "parts": [{"type": "step-start"}] * steps + [{"type": "text", "text": "x"}]}


def works_until_it_is_aborted(project):
    """The engine of the turn never answers; it stops when the worker aborts the session."""
    project["seen"]["hold"] = lambda: project["seen"]["aborted"].wait(60)


def works_until_looked_at(project, reads=2):
    """The engine answers after the worker has read the session once more while it worked."""
    def hold():
        end = time.time() + 60
        while time.time() < end and len(reads_of(project["runtime"])) < reads:
            time.sleep(0.1)
        time.sleep(1)  # the worker has counted what it read
    project["seen"]["hold"] = hold


@pytest.mark.parametrize("new,text", [
    ([assistant(f"new{number}") for number in range(501)], "Lumen hat den Lauf nach 500 Schritten beendet"),
    ([assistant("big", tokens=5_000_001)], "Lumen hat den Lauf nach 5 Millionen Token beendet"),
])
def test_a_turn_over_the_one_rule_ends_with_its_text_and_the_session_is_aborted(project, new, text):
    works_until_it_is_aborted(project)
    earlier = [assistant("old1"), assistant("old2")]
    project["seen"]["session"] = lambda reads: (200, earlier if reads == 1 else earlier + new)
    started = time.time()
    task = turn(project)
    assert task["state"] == "failed" and task["error"].startswith(text), task
    assert "Was der Lauf bis dahin gespeichert hat, bleibt erhalten." in task["error"]
    assert project["seen"]["aborted"].is_set() and time.time() - started < 40
    assert len(reads_of(project["runtime"])) >= 2


def test_a_turn_is_not_held_by_the_steps_of_the_turns_before_it(project):
    works_until_looked_at(project)
    # 450 steps from earlier turns of the conversation and 100 of this one: more than the rule allows in all.
    earlier = [assistant(f"old{number}") for number in range(450)]
    project["seen"]["session"] = lambda reads: (200, earlier if reads == 1 else earlier + [assistant(f"new{number}") for number in range(100)])
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    assert len(reads_of(project["runtime"])) >= 2, "the session was read while the turn worked"


def test_a_session_that_cannot_be_read_neither_moves_nor_ends_the_turn(project):
    works_until_looked_at(project)
    project["seen"]["session"] = lambda reads: (409, {"detail": "OpenCode arbeitet noch in einem anderen Gespräch."})
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    assert len(reads_of(project["runtime"])) >= 2
