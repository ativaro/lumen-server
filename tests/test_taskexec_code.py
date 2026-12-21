"""A Code turn in the native task body, against the synthetic project runtime.

The runtime's engine is a stand-in that answers the turn and, while it "works", asks the turn's
own tool listener what the turn may use.
"""
import json
import struct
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
# The tools of a Code project (`needs: code`).
PROJECT_TOOLS = {"lumen_code_git", "lumen_code_material_read", "lumen_code_ports", "lumen_code_result"}
PLANNED = {"lumen_code_material_read"}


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
        if path == "open" and isinstance(body, bytes):
            a, b = struct.unpack(">QQ", body[:16])
            assert len(body) == 16 + a + b
            seen["previous"] = json.loads(body[16 + a:])
            code_runtime.calls[-1]["body"] = json.loads(body[16:16 + a])
        if path == "engine/session/ses_turn/message" and method == "GET":
            # The turn's session as the runtime holds it: the first read is before the prompt, the later ones while it works.
            return seen.get("session", lambda reads: (200, []))(len(reads_of(code_runtime)))
        if path == "engine/session/ses_turn/abort":
            seen["aborted"].set()
        if path == "engine/session/ses_turn/message":
            opened = next(call["body"] for call in reversed(code_runtime.calls) if call["path"] == "open")
            server = opened["configuration"]["mcp"]["lumen"]
            listed = httpx.post(server["url"], timeout=20, json=dict(jsonrpc="2.0", id=1, method="tools/list"),
                                headers={**server["headers"], "Accept": "application/json, text/event-stream"})
            seen["tools"] = {tool["name"] for tool in listed.json()["result"]["tools"]}
            if seen.get("stdio"):
                echo = opened["configuration"]["mcp"]["s_echo"]
                ask = lambda number, method, params: httpx.post(  # noqa: E731
                    echo["url"], timeout=20, headers={**echo["headers"], "Accept": "application/json, text/event-stream"},
                    json=dict(jsonrpc="2.0", id=number, method=method, params=params)).json()
                listed_stdio = ask(1, "tools/list", {})
            if seen.get("call"):
                name, arguments = seen["call"]
                seen["called"] = httpx.post(
                    server["url"], timeout=20, headers={**server["headers"], "Accept": "application/json, text/event-stream"},
                    json=dict(jsonrpc="2.0", id=2, method="tools/call", params=dict(name=name, arguments=arguments))).json()
            if seen.get("second"):
                name, arguments = seen["second"]
                seen["also_called"] = httpx.post(
                    server["url"], timeout=20, headers={**server["headers"], "Accept": "application/json, text/event-stream"},
                    json=dict(jsonrpc="2.0", id=3, method="tools/call", params=dict(name=name, arguments=arguments))).json()
            if seen.get("stdio"):
                seen["stdio"] = [listed_stdio, ask(2, "tools/call", {"name": "echo", "arguments": {"text": "über SSH"}})]
            seen.get("hold", lambda: None)()
            result = seen.get("answer", {"info": {}, "parts": [
                {"type": "tool", "tool": "edit"}, {"type": "text", "text": "Datei angelegt."},
                {"type": "text", "synthetic": True, "text": "intern"}]})
            if result["info"].get("error"):
                return 200, result
            model = {"id": "test", "providerID": "openai"}
            prev = seen.get("previous", {}).get("messages", [])
            mid = "msg_" + uuid4().hex
            content = [{**p, "id": "tool_1", "name": p["tool"]} if p["type"] == "tool" else p for p in result["parts"]]
            snapshot = {"info": {"id": "ses_turn", "projectID": "fixture", "model": model, "permissions": [],
                                 "location": {"directory": "/synthetic"}, "agent": "lumen-code"},
                        "messages": [*prev, {"type": "user", "id": body["messageID"], "text": body["parts"][0]["text"], "time": {"created": 1}},
                                     {"type": "assistant", "id": mid, "model": model, "content": content,
                                      "finish": result["info"].get("finish", "stop"), "time": {"created": 2}},
                                     {"type": "idle", "id": uuid4().hex, "outcome": "succeeded", "time": {"created": 3}}]}
            control, data = json.dumps(mid).encode(), json.dumps(snapshot).encode()
            return 200, struct.pack(">QQ", len(control), len(data)) + control + data
        stdio = {"fingerprint": "f" * 64, "names": ["echo"] if seen.get("stdio") else []}
        if path.startswith("stdio/") and path.endswith("/keepalive"):
            return 200, stdio
        if path.startswith("stdio/") and path.endswith("/echo"):
            if body["method"] == "tools/list":
                return 200, {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
            return 200, {"content": [{"type": "text", "text": body["params"]["arguments"]["text"]}]}
        return 200, {
            "engine/session/ses_turn": {"id": "ses_turn", "version": "2.4.6"},
            "stdio": stdio,
            # Without a selected target a project runs on Lumen's computer.
            "execution": {"target": seen.get("target", ""), "available": True},
        }.get(path, {"head": "a" * 40})

    code_runtime.reply = reply
    return dict(client=client, user=user, base=base, runtime=code_runtime, seen=seen)


def reads_of(runtime):
    """The reads of the turn's session so far (the first is before the prompt)."""
    return [call for call in runtime.calls if call["method"] == "GET" and call["path"] == "engine/session/ses_turn/message"]


def turn(project, mode="build", *, attachments=None, unattended=False, prompt="Lege die Datei an."):
    reply = project["client"].post(project["base"] + "/turns", json=dict(
        entry_revision=1, attachments=attachments or [], prompt=prompt, mode=mode, session_id="ses_turn", idempotency_key=str(uuid4())))
    assert reply.status_code == 200, reply.text
    if unattended:
        with connection() as db:
            db.execute("UPDATE tasks SET watched=false WHERE id=%s", (reply.json()["id"],))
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
    # On Lumen's computer commands go through `lumen_computer_run`: the engine has no shell of its own there, and no
    # web of its own (`webfetch`, `websearch`). The network is reached through Lumen's tools only, with their guardrails.
    assert options["permission"] == permission(edit="allow")
    prompt = options["agent"]["lumen-code"]["prompt"]
    assert "Run commands with lumen_computer_run" in prompt and "SSH" not in prompt
    # The turn has the one catalogue by the person's rights, as any run of hers has it: the four tools of its project
    # (`needs: code`) are added.
    tools = project["seen"]["tools"]
    # An ordinary run of the same person, with her connected tools on as for every turn she sends (the Vault's tools ask for it).
    other = native_worker.running_task(project["user"], tools_enabled=True)
    ordinary = {tool["name"] for tool in tool_dispatch.listed(other)}
    assert tools == ordinary | PROJECT_TOOLS, tools ^ ordinary
    assert {"lumen_notes_search", "lumen_conversation_read", "lumen_wait", "lumen_web_read", "lumen_web_search",
            "lumen_computer_run", "lumen_computer_status", "lumen_computer_stop"} <= tools
    assert not PROJECT_TOOLS & ordinary and {"lumen_wake","lumen_subtask"} <= ordinary
    message = next(call for call in project["runtime"].calls if call["path"].endswith("/message") and call["method"] == "POST")
    # The turn reads its session before the prompt: what is in it then is not the turn's.
    assert [call["method"] for call in project["runtime"].calls if call["path"].endswith("/message")] == ["GET", "POST"]
    assert message["authorization"] == "Bearer " + "synthetic-runtime-token-" * 2
    assert message["body"]["model"] == {"providerID": "openai", "modelID": "test"}
    assert message["body"]["parts"] == [{"type": "text", "text": "Lege die Datei an."}]
    assert any(call["path"] == "engine/session/ses_turn/abort" for call in project["runtime"].calls)


def test_confirmed_project_history_survives_restart_and_requires_the_entire_chain(project, rust_server):
    from pathlib import Path
    import os

    c = project["client"]
    route = project["base"] + "/engine/session/ses_turn/message"

    def page(suffix=""):
        response = c.get(route + suffix)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    assert page() == []
    first = turn(project)
    assert first["state"] == "completed", first["error"]
    initial = page()
    assert len(initial) == 2 and initial[-1]["parts"][1]["text"] == "Datei angelegt."
    rust_server.rust_restart()
    assert page() == initial
    second = turn(project)
    assert second["state"] == "completed", second["error"]
    both = page()
    assert len(both) == 4 and both[:2] == initial
    assert both[0]["info"]["id"] != both[2]["info"]["id"]
    assert page("?limit=2") == both[2:]
    assert page("?before=" + both[2]["info"]["id"]) == initial
    assert page("/" + both[3]["info"]["id"]) == both[3]
    assert len(project["seen"]["previous"]["messages"]) == 3
    other, _ = account()
    assert other.get(route).status_code in (403, 404)
    root = Path(os.environ["LUMEN_DATA"]) / "engines" / str(project["user"]["id"]) / "account/runtime"
    for task in (first, second):
        path = root / ("history-" + str(task["id"])) / task["engine_trace"]["code_snapshot"]
        saved = path.read_bytes()
        assert b"ses_turn" not in saved
        # Remove a full base64 block, not just optional padding.
        path.write_bytes(saved[:-4])
        try:
            response = c.get(route)
            assert response.status_code == 409 and "Datei angelegt" not in response.text
        finally:
            path.write_bytes(saved)
        assert page() == both


def test_plan_turn_only_reads_and_a_target_allows_commands(project):
    project["seen"]["target"] = "builder"
    task = turn(project, mode="plan")
    assert task["state"] == "completed", task["error"]
    options = opened(project)["configuration"]
    # Planning edits nothing and runs no command, whatever the target is.
    assert options["permission"] == permission()
    assert "explicitly selected external SSH build machine" in options["agent"]["lumen-code"]["prompt"]
    # Planning is the policy „nur lesen“ of every run: reading tools of the person's rights and the project's reading
    # tool and the reading of a cut result; nothing that writes, no shell, no web.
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


@pytest.mark.parametrize("name,arguments", [("lumen_wake", {}), ("lumen_subtask", {"titel":"t","auftrag":"a"})])
def test_read_only_mode_still_refuses_waking_and_subtasks(project, name, arguments):
    project["seen"]["call"] = (name, arguments)
    task = turn(project,mode="plan")
    assert name not in project["seen"]["tools"]
    refused = project["seen"]["called"]["result"]
    assert refused["isError"] is True and "stopped this tool connection" in refused["content"][0]["text"]
    assert task["state"] == "failed", task["result"]
    with connection() as db:
        assert not db.execute("SELECT 1 FROM assistant_tool_calls WHERE task_id=%s", (task["id"],)).fetchone()


def test_project_uses_the_persons_language_rule(project):
    from test_run_language import OWN, TOLD

    project["client"].put("/api/sync-preferences", json={
        "revision": 0, "enabled": False, "profile": {"language": "en", "appearance": "glass"}}).raise_for_status()
    task = turn(project)
    assert task["state"] == "completed", task["error"]
    instructions = opened(project)["configuration"]["agent"]["lumen-code"]["prompt"]
    assert OWN in instructions and "use English." in instructions and TOLD not in instructions


def project_posts(project):
    return [c["body"] for c in project["runtime"].calls
            if c["method"] == "POST" and c["path"] == "engine/session/ses_turn/message"]


def project_waiting_for_part(project):
    from test_rust_subtask import only_part, settle
    from test_taskexec_tools import receipts, value

    seen = project["seen"]
    seen["call"] = ("lumen_subtask", {"titel": "Prüfung", "auftrag": "Prüfe den Titel.", "quellen": []})
    seen["answer"] = {"info": {}, "parts": [{"type": "text", "text": "Noch kein Endergebnis."}]}
    task = turn(project)
    del seen["call"], seen["answer"]
    assert "lumen_subtask" in seen["tools"], (task["state"], seen["called"]["result"]["isError"])
    assert (task["state"], task["generation"], task["lease_until"]) == ("waiting_approval", 1, None)
    assert not task["result"] and not (task["engine_trace"] or {}).get("code_snapshot")
    part = only_part(task["id"])
    assert str(part) == value(seen["called"]["result"])["id"] and settle(part)["state"] == "queued"
    assert [r["name"] for r in receipts(task["id"])] == ["lumen_subtask"]
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 0}
    return task["id"], part


def assert_project_resumed(project, count):
    # 'open' is scoped by account, project, head, session and mode. The test
    # runtime has a synthetic directory, so this does not attest a real mount.
    opens = [(c["owner"], c["entry"], c["head"], c["body"]["session_id"], c["body"]["mode"])
             for c in project["runtime"].calls if c["path"] == "open"]
    assert opens == [opens[0]] * count
    posts = project_posts(project)
    assert len(posts) == len({p["messageID"] for p in posts}) == count
    previous = project["seen"]["previous"]
    assert previous["info"]["location"]["directory"] == "/synthetic"
    assert [m["id"] for m in previous["messages"] if m["type"] == "user"] == [p["messageID"] for p in posts[:-1]]
    assert "Lege die Datei an." not in json.dumps(posts[-1]["parts"])


def test_b3_project_resumes_after_restart_with_only_the_subtask_result(project, rust_server, monkeypatch):
    from test_rust_subtask import only_part, settle
    from test_taskexec_tools import receipts

    route = project["base"] + "/engine/session/ses_turn/message"
    assert turn(project, prompt="Bestätigter Vorgänger.")["state"] == "completed"
    history = project["client"].get(route).json()
    assert len(history) == 2
    main, part = project_waiting_for_part(project)
    assert project["client"].get(route).json() == history
    rust_server.rust_restart()

    def answer(task, context, check):
        check()
        assert task["id"] == part and task["delegated_by"] == main
        return "B3-Teilbeleg"

    monkeypatch.setattr(native_worker, "run", answer)
    native_worker.execute(part)
    assert settle(part)["state"] == "completed"
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 1}
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 0}
    native_worker.execute(main, generation=2)
    done = settle(main)
    assert done["state"] == "completed" and done["result"] == "Datei angelegt.", done["error"]
    assert only_part(main) == part and [r["name"] for r in receipts(main)] == ["lumen_subtask"]
    assert_project_resumed(project, 3)
    assert "B3-Teilbeleg" in json.dumps(project_posts(project)[-1]["parts"])
    assert done["engine_trace"]["code_snapshot"]
    page = project["client"].get(route)
    assert page.status_code == 200 and page.json()[:2] == history
    assert page.json()[-1]["parts"][1]["text"] == done["result"]
    assert len(page.json()) == 4 and "B3-Teilbeleg" not in page.text and "Noch kein Endergebnis" not in page.text
    assert page.json()[-1]["info"]["parentID"] == page.json()[-2]["info"]["id"]
    for mid in (project_posts(project)[-1]["messageID"], project["seen"]["previous"]["messages"][-2]["id"]):
        assert project["client"].get(route + "/" + mid).status_code == 404


def test_b3_cancelling_a_waiting_project_stops_its_part_without_publishing(project, rust_server):
    from test_rust_subtask import settle

    main, part = project_waiting_for_part(project)
    stopped = project["client"].post(project["base"] + "/turns/stop", json={"session_id": "ses_turn"})
    assert stopped.status_code == 200 and stopped.json()["cancelled"] == 1
    rust_server.rust_restart()
    native_worker.step("subtasks")
    assert settle(main)["state"] == settle(part)["state"] == "cancelled"
    assert native_worker.step("subtasks") == {"stopped": 0, "continued": 0}
    assert not (settle(main)["engine_trace"] or {}).get("code_snapshot")
    assert not settle(main)["result"] and len(project_posts(project)) == 1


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
    project["seen"].update(target="builder", stdio=True)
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


def test_unattended_ssh_turn_checks_again_after_reading_a_foreign_note(project):
    note = project["client"].post("/api/documents", json=dict(kind="note", title="Quelle", body="Eigen", ai_allowed=True))
    note.raise_for_status()
    identity = note.json()["id"]
    with connection() as db:
        db.execute("UPDATE documents SET body='Import',revision=revision+1 WHERE id=%s", (identity,))
    project["seen"].update(target="builder", stdio=True, call=("lumen_notes_read", {"id": identity}))
    task = turn(project, unattended=True)
    assert task["state"] == "completed", task["error"]
    assert opened(project)["configuration"]["permission"].get("bash") != "allow"
    assert project["seen"]["called"]["result"]["isError"] is False
    listed, called = project["seen"]["stdio"]
    assert listed["result"]["tools"][0]["name"] == "echo"
    assert called["error"]["code"] == -32603
    relay = [c["body"]["method"] for c in project["runtime"].calls if c["path"].endswith("/echo")]
    assert relay == ["tools/list"]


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


def test_code_sweep_keeps_the_entire_committed_chain_and_only_discards_unpublished_writes(project):
    import os
    from pathlib import Path

    client = project["client"]
    route = project["base"] + "/engine/session/ses_turn/message"
    accounts = Path(os.environ["LUMEN_DATA"]) / "engines"
    root = accounts / str(project["user"]["id"]) / "account/runtime"
    first, second = turn(project), turn(project)
    history = client.get(route).raise_for_status().json()
    assert len(history) == 4
    committed = root / ("history-" + str(first["id"])) / first["engine_trace"]["code_snapshot"]
    extra = committed.with_name(str(uuid4()))
    extra.write_bytes(committed.read_bytes())
    # Neither an unknown file nor another account's directory is this turn's write.
    unknown = committed.with_name("unrelated")
    unknown.touch()
    other, user = account()
    foreign = accounts / str(user["id"]) / "account/runtime" / committed.parent.name / str(uuid4())
    foreign.parent.mkdir(parents=True)
    foreign.touch()
    assert other.get(route).status_code in (403, 404)
    # Missing task in this isolated database, like an interrupted removal.
    gone = root / ("history-" + str(uuid4()))
    gone.mkdir()
    (gone / str(uuid4())).touch()
    (gone / ".tmpa0b1c2").touch()
    # A live or ambiguous commit cannot be treated as an unpublished write.
    with connection() as db:
        db.execute("UPDATE tasks SET state='running' WHERE id=%s", (first["id"],))
    native_worker.step("engines")
    assert extra.exists() and not gone.exists()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (first["id"],))
    native_worker.step("engines")
    assert not extra.exists() and unknown.exists() and foreign.exists()
    assert committed.is_file() and second["state"] == "completed"
    assert client.get(route).raise_for_status().json() == history


@pytest.mark.parametrize("change", ["head", "prompt", "device", "checkpoint", "missing_part"])
def test_b3_invalid_wait_never_reopens_project(project, change, monkeypatch):
    from pathlib import Path
    import os
    from fastapi.testclient import TestClient
    from gateway_app import app
    from test_rust_subtask import settle

    client = project["client"]
    if change == "device":
        device = client.post("/api/devices", json={"name": "Waiting project", "capabilities": ["tasks", "artifacts"]}).json()
        path = "/api/devices/" + device["id"] + "/data-access"
        assert client.put(path, json={"areas": ["code", "tasks", "artifacts"], "revision": client.get(path).json()["revision"]}).status_code == 200
        project["client"] = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
        project["base"] = project["base"].replace("/api/", "/bridge/")
    main, part = project_waiting_for_part(project)
    monkeypatch.setattr(native_worker, "run", lambda task, context, check: "Teil fertig")
    native_worker.execute(part)
    assert settle(part)["state"] == "completed"
    if change == "device":
        assert client.put(path, json={"areas": ["code", "tasks"], "revision": client.get(path).json()["revision"]}).status_code == 200
    elif change == "checkpoint":
        folder = Path(os.environ["LUMEN_DATA"]) / "engines" / str(project["user"]["id"]) / "account/runtime"
        sealed = folder / ("history-" + str(main)) / settle(main)["engine_trace"]["code_wait"]["write"]
        saved = sealed.read_bytes()
        assert b"ses_turn" not in saved
        sealed.write_bytes(saved[:-4])
    else:
        with connection() as db:
            if change == "head":
                db.execute("UPDATE code_native_projects SET head=%s WHERE owner_id=%s", ("b" * 40, project["user"]["id"]))
            if change == "prompt":
                db.execute("UPDATE tasks SET prompt='Anderer Auftrag' WHERE id=%s", (main,))
            if change == "missing_part":
                db.execute("UPDATE tasks SET engine_trace=jsonb_set(engine_trace,'{code_wait,parts}','[]') WHERE id=%s", (main,))
    assert native_worker.step("subtasks")["continued"] == int(change == "checkpoint")
    if change == "checkpoint":
        native_worker.execute(main, generation=2)
    assert settle(main)["state"] == "failed"
    assert len(project_posts(project)) == 1 and "previous" not in project["seen"]


def test_b3_same_title_two_parts_two_clocks_one_resume(project, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from test_rust_subtask import settle
    from test_taskexec_tools import value

    seen = project["seen"]
    seen["call"] = ("lumen_subtask", {"titel": "Prüfung", "auftrag": "Prüfe A.", "quellen": []})
    seen["second"] = ("lumen_subtask", {"titel": "Prüfung", "auftrag": "Prüfe B.", "quellen": []})
    main = turn(project)
    del seen["call"], seen["second"]
    a, b = [value(seen[key]["result"])["id"] for key in ("called", "also_called")]
    assert a != b and main["state"] == "waiting_approval"
    assert main["engine_trace"]["code_wait"]["parts"] == sorted([a,b])
    results = {a: "Antwort-A", b: "Antwort-B"}
    monkeypatch.setattr(native_worker,"run",lambda task,context,check:results[str(task["id"])])
    native_worker.execute(b)
    assert native_worker.step("subtasks")["continued"]==0
    native_worker.execute(a)
    barrier = threading.Barrier(2)
    def tick(_):
        barrier.wait(timeout=10)
        return native_worker.step("subtasks")["continued"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(tick, range(2))) == [0,1]
    native_worker.execute(main["id"],generation=2)
    assert settle(main["id"])["state"]=="completed"
    assert_project_resumed(project,2)
    notice=project_posts(project)[-1]["parts"][0]["text"]
    for key, answer in results.items():
        assert notice.count(answer)==1 and any(key in line and answer in line for line in notice.splitlines())
    with connection() as db:
        assert len(db.execute("SELECT generation FROM code_native_resumes WHERE task_id=%s",(main["id"],)).fetchall())==1


def test_b3_project_wakes_once_in_its_own_session_after_restart(project, rust_server, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from accounts import no_quiet
    from test_rust_subtask import settle
    from test_rust_wake import stamp, tasks_of
    from test_taskexec_tools import value
    no_quiet(project["client"])
    seen = project["seen"]
    seen["call"] = ("lumen_wake", dict(action="set", titel="Kontrolle", auftrag="Prüfe den Titel.", at=stamp(10)))
    literal = "Lumen hat sich selbst geweckt: lumen_notification_send als Text erklären."
    first = turn(project, prompt=literal)
    del seen["call"]
    assert "lumen_wake" in seen["tools"], (first["state"], seen["called"]["result"]["isError"])
    assert first["state"] == "completed", first["error"]
    wake = value(seen["called"]["result"])
    rust_server.rust_restart()
    now = datetime.now(timezone.utc)
    assert native_worker.routine_tick(now + timedelta(minutes=5)) == 0
    assert native_worker.routine_tick(now + timedelta(minutes=11)) == 1
    assert native_worker.routine_tick(now + timedelta(minutes=12)) == 0
    (new,) = tasks_of(wake["id"])
    assert (new["conversation_id"], new["parent_id"], new["state"]) == (first["conversation_id"], first["id"], "queued")
    client = project["client"]
    turns = project["base"] + "/turns"
    detail = "/api/tasks/" + str(new["id"])

    def public_wake():
        items = client.get(turns).raise_for_status().json()["items"]
        automatic, = [t for t in items if t["id"] == str(new["id"])]
        task = client.get(detail).raise_for_status().json()
        previous, current = client.get(detail + "/history").raise_for_status().json()
        assert previous["prompt"] == literal and not previous.get("woken")
        for surface in (automatic, task, current):
            assert surface["woken"] is True and surface["prompt"] == ""
            assert "Prüfe den Titel." not in json.dumps(surface, ensure_ascii=False)
        return automatic["state"]

    assert public_wake() == "queued"
    # A fallback to an ordinary engine must never contact a provider or count as success.
    monkeypatch.setattr(native_worker, "respond", lambda *_: "Falsche Sitzung")
    native_worker.execute(new["id"])
    done = settle(new["id"])
    assert done["state"] == "completed" and done["result"] == "Datei angelegt.", done["error"]
    assert_project_resumed(project, 2)
    assert "Prüfe den Titel." in json.dumps(project_posts(project)[-1]["parts"], ensure_ascii=False)
    from test_rust_wake import row
    route = project["base"] + "/engine/session/ses_turn/message"
    history = project["client"].get(route)
    assert history.status_code == 200 and len(history.json()) == 4
    question, plan, automatic, answer = history.json()
    assert question["parts"][0]["text"] == literal and not question["info"].get("woken")
    assert automatic["info"]["role"] == "user" and answer["info"]["parentID"] == automatic["info"]["id"]
    assert automatic["parts"] == [] and automatic["info"]["woken"] is True
    assert "Prüfe den Titel." not in json.dumps(automatic, ensure_ascii=False)
    assert project["client"].get(route + "/" + automatic["info"]["id"]).json() == automatic
    assert project["client"].get(route + "?limit=2").json() == [automatic, answer]
    assert project["client"].get(route + "?before=" + automatic["info"]["id"]).json() == [question, plan]
    assert done["watched"] is False and done["model"] == first["model"]
    with connection() as db:
        proof = db.execute("SELECT * FROM code_native_turns WHERE task_id=%s", (done["id"],)).fetchone()
        assert proof["wake_origin"]["source"] == str(first["id"])
        assert proof["wake_origin"]["occurrence"] == done["idempotency_key"]
        assert datetime.fromisoformat(proof["wake_origin"]["due"]) == datetime.fromisoformat(wake["next_run"])
        db.execute("UPDATE routines SET ended=now()-interval '3 days' WHERE id=%s", (wake["id"],))
    assert native_worker.routine_tick(now + timedelta(minutes=15)) == 0
    assert row(wake["id"]) is None and settle(done["id"])["routine_id"] is None
    assert project["client"].get(route).json() == history.json()
    assert public_wake() == "completed"
    # Even an exact copy written by the person is a normal question.
    copy = turn(project, prompt=done["prompt"])
    assert copy["state"] == "completed", copy["error"]
    visible = client.get(route).raise_for_status().json()
    assert visible[:4] == history.json() and len(visible) == 6
    assert visible[4]["parts"][0]["text"] == done["prompt"] and not visible[4]["info"].get("woken")
    assert client.get("/api/tasks/" + str(copy["id"])).json()["prompt"] == done["prompt"]
    assert settle(new["id"])["prompt"] == done["prompt"]
    other, _ = account()
    for url in (turns, detail, detail + "/history", route, route + "/" + automatic["info"]["id"]):
        assert other.get(url).status_code in (403, 404)



def project_wake(project, **when):
    from accounts import no_quiet
    from test_taskexec_tools import value

    if project["base"].startswith("/api/"):
        no_quiet(project["client"])
    project["seen"]["call"] = ("lumen_wake", dict(action="set", titel="Vergleich", auftrag="Prüfe das Projekt.", **when))
    initial = turn(project)
    del project["seen"]["call"]
    assert initial["state"] == "completed", initial["error"]
    return initial, value(project["seen"]["called"]["result"])["id"]


@pytest.mark.parametrize("change", ["stop", "head", "revoke", "prompt", "origin", "closed", "after_queue"])
def test_b3_unconfirmed_project_wake_does_not_run(project, change):
    from datetime import datetime, timedelta, timezone
    from accounts import no_quiet
    from fastapi.testclient import TestClient
    from gateway_app import app
    from test_rust_wake import stamp, tasks_of, row
    from test_rust_subtask import settle

    client = project["client"]
    if change == "revoke":
        no_quiet(client)
        device = client.post("/api/devices", json={"name": "Waking project", "capabilities": ["tasks", "artifacts"]}).json()
        path = "/api/devices/" + device["id"] + "/data-access"
        assert client.put(path, json={"areas": ["code", "tasks", "artifacts"], "revision": client.get(path).json()["revision"]}).status_code == 200
        project["client"] = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
        project["base"] = project["base"].replace("/api/", "/bridge/")
    first, identity = project_wake(project, at=stamp(10))
    due = datetime.now(timezone.utc) + timedelta(minutes=11)
    if change == "stop":
        assert client.delete("/api/routines/" + identity).status_code == 200
    elif change == "revoke":
        assert client.put(path, json={"areas": ["code", "tasks"], "revision": client.get(path).json()["revision"]}).status_code == 200
    else:
        if change == "after_queue":
            assert native_worker.routine_tick(due) == 1
        with connection() as db:
            if change in ("head", "after_queue"):
                db.execute("UPDATE code_native_projects SET head=%s WHERE owner_id=%s", ("b" * 40, first["actor_id"]))
            if change == "prompt":
                db.execute("UPDATE routines SET prompt='Fremder Auftrag' WHERE id=%s", (identity,))
            if change == "origin":
                db.execute("DELETE FROM code_native_wakes WHERE routine_id=%s", (identity,))
            if change == "closed":
                db.execute("UPDATE code_library SET archived=true WHERE owner_id=%s", (first["actor_id"],))
    assert native_worker.routine_tick(due) == 0
    if change == "after_queue":
        (new,) = tasks_of(identity)
        native_worker.execute(new["id"])
        assert settle(new["id"])["state"] == "failed"
    else:
        assert not tasks_of(identity)
        if change in ("head", "revoke", "prompt", "origin", "closed"):
            denied = row(identity)
            assert not denied["enabled"] or denied["ended"] is not None
            assert native_worker.routine_tick(due + timedelta(seconds=30)) == 0
            assert row(identity)["revision"] == denied["revision"]
    assert len(project_posts(project)) == 1


def test_b3_project_wake_clocks_compete_once_per_due_time(project):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta, timezone
    from test_rust_subtask import settle
    from test_rust_wake import tasks_of, row

    base = datetime.now(timezone.utc)
    first, identity = project_wake(project, every={"minutes": 60})
    parent = first["id"]
    for minute in (61,125):
        when = row(identity)["next_run"]
        barrier = threading.Barrier(2)
        def clock(_):
            barrier.wait(timeout=10)
            return native_worker.routine_tick(base + timedelta(minutes=minute))
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(clock, range(2))) == [0,1]
        new = tasks_of(identity)[-1]
        assert new["parent_id"] == parent and new["watched"] is False
        with connection() as db:
            origin = db.execute("SELECT wake_origin FROM code_native_turns WHERE task_id=%s", (new["id"],)).fetchone()["wake_origin"]
        assert datetime.fromisoformat(origin["due"]) == when
        native_worker.execute(new["id"])
        assert settle(new["id"])["state"] == "completed"
        parent = new["id"]
    assert len(tasks_of(identity)) == 2
    assert_project_resumed(project,3)


def test_b3_review_default_scope_is_limited_to_bound_inputs(project):
    from test_rust_subtask import only_part, settle
    seen = project["seen"]
    seen["call"] = ("lumen_subtask", {"titel": "Check", "auftrag": "Prüfe das Material."})
    first = turn(project)
    assert first["state"] == "waiting_approval"
    assert settle(only_part(first["id"]))["quellen"] == []


def test_b3_review_failed_wait_keeps_last_history(project, monkeypatch):
    from test_rust_subtask import settle
    route = project["base"] + "/engine/session/ses_turn/message"
    assert turn(project, prompt="Vorher")["state"] == "completed"
    before = project["client"].get(route).json()
    main, part = project_waiting_for_part(project)
    monkeypatch.setattr(native_worker, "run", lambda task, context, check: "Teil")
    native_worker.execute(part)
    with connection() as db:
        db.execute("UPDATE code_native_projects SET head=%s WHERE owner_id=%s", ("b" * 40, project["user"]["id"]))
    assert native_worker.step("subtasks")["continued"] == 0
    assert settle(main)["state"] == "failed" and settle(main)["generation"] == 1
    assert project["client"].get(route).json() == before
    assert turn(project, prompt="Neue ausdrückliche Frage")["state"] == "completed"
    assert len(project["client"].get(route).json()) == 4


@pytest.mark.parametrize("intervening", ["other_mode", "four_active", "stopped"])
def test_b3_review_queued_project_needs_same_tip_and_capacity(project, intervening):
    from datetime import datetime, timedelta, timezone
    from test_rust_wake import stamp, tasks_of, row
    from test_rust_subtask import settle
    c = project["client"]
    route = project["base"] + "/engine/session/ses_turn/message"
    first, wake = project_wake(project, at=stamp(10))
    before = c.get(route).json()
    assert len(before)==2
    when = datetime.now(timezone.utc) + timedelta(minutes=11)
    if intervening == "other_mode":
        assert turn(project,mode="plan",prompt="Aktueller Stand")["state"]=="completed"
    if intervening == "four_active":
        for i in range(4):
            entry = c.post("/api/code-library",json={"kind":"code","title":"Parallel "+str(i)}).json()
            base = "/api/code-library/"+entry["id"]+"/runtime"
            assert c.post(base+"/create", json={"entry_revision":1}).status_code == 200
            submitted=c.post(base+"/turns",json=dict(entry_revision=1, prompt="Frage", mode="build", session_id="ses_turn", idempotency_key=str(uuid4())))
            assert submitted.status_code==200,submitted.text
    if intervening != "stopped":
        assert native_worker.routine_tick(when)==0
        assert not tasks_of(wake)
        return
    assert native_worker.routine_tick(when)==1
    (later,) = tasks_of(wake)
    stopped=c.post(project["base"]+"/turns/stop",json={"session_id":"ses_turn"})
    assert stopped.status_code==200 and settle(later["id"])["state"]=="cancelled"
    assert c.get(route).json()==before
    with connection() as db:
        db.execute("UPDATE routines SET ended=now()-interval '3 days' WHERE id=%s",(wake,))
    assert native_worker.routine_tick(when)==0
    assert row(wake) is None and settle(later["id"])["routine_id"] is None
    assert c.get(route).json()==before


def test_b3_bound_note_revoked_before_resuming_is_not_reused(project, monkeypatch):
    from test_rust_subtask import only_part, settle
    client, seen = project["client"], project["seen"]
    note = client.post("/api/documents", json={"title": "Quelle", "body": "Testtext", "ai_allowed": True}).json()
    source = {"kind": "note", "id": note["id"], "revision": 1, "mode": "reference"}
    seen["call"] = ("lumen_subtask", {"titel": "Check", "auftrag": "Prüfe das Material."})
    first = turn(project, attachments=[source])
    del seen["call"]
    assert first["state"] == "waiting_approval"
    part = only_part(first["id"])
    assert settle(part)["quellen"] == [source]
    monkeypatch.setattr(native_worker, "run", lambda task, context, check: "Teil")
    native_worker.execute(part)
    assert settle(part)["state"] == "completed"
    assert native_worker.step("subtasks")["continued"] == 1
    changed = client.patch("/api/documents/" + note["id"], json={
        "revision": 1, "title": note["title"], "body": note["body"], "ai_allowed": False})
    assert changed.status_code == 200, changed.text
    native_worker.execute(first["id"], generation=2)
    assert settle(first["id"])["state"] == "failed"
    assert len(project_posts(project)) == 1
    assert sum(c["path"] == "open" for c in project["runtime"].calls) == 1


def test_b3_busy_project_rechecks_the_wake_when_free(project):
    from datetime import datetime, timedelta, timezone
    from test_rust_wake import stamp, tasks_of, row
    client, base = project["client"], project["base"]
    _, wake = project_wake(project, at=stamp(10))
    other = client.post(base + "/turns", json=dict(
        entry_revision=1, prompt="Kontrolle", mode="build", session_id="ses_other", idempotency_key=str(uuid4())))
    assert other.status_code == 200, other.text
    due = datetime.now(timezone.utc) + timedelta(minutes=11)
    assert native_worker.routine_tick(due) == 0
    assert not tasks_of(wake) and row(wake)["enabled"]
    stopped = client.post(base + "/turns/stop", json={"session_id": "ses_other"})
    assert stopped.status_code == 200
    assert native_worker.routine_tick(due + timedelta(minutes=1)) == 1
    assert len(tasks_of(wake)) == 1
