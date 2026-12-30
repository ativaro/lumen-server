"""A command on Lumen's computer calls the tools of the connected services (`m_…`) like Lumen's own: real engine,
real computer, the stand-in service of `test_rust_mcp_watch` and a stand-in for the model provider."""
import json
import os
import re
import subprocess
import threading
import time

import pytest

import native_worker
from database import connection
from rust_tool_fixture import drive_tools as drive_tools
from test_auth import account
from test_desktop_programs import computer as desktop, connect, desk
from test_own_computer import computer as computer
from test_rust_api import rust_server as rust_server  # noqa: F401
from test_rust_mcp_questions import MESSAGE, ORDER, asking
from test_rust_mcp_watch import LIMIT, limited, refusal_receipt
from test_rust_mcp_watch import peer as peer  # noqa: F401
from test_rust_subtask import only_part
from test_rust_task_rerun import header_connection
from test_script_tools import (ENDED, ENGINE, TEXT, Model, answers, brief, command, follow, output, provide, receipts,
                               row, status, watch, work)
from test_script_tools import stand_in as stand_in  # noqa: F401
from test_taskexec import submit

pytestmark = pytest.mark.skipif(not os.path.isfile(ENGINE), reason="needs the engine of the image")
handshake = pytest.mark.parametrize("peer", ["handshake"], indirect=True)
UNWATCHED = "Leitplanke Dienst: In einem Lauf, dem niemand zuschaut"
CHANGED = "Remote-MCP-Verbindung inzwischen geändert oder widerrufen."
UNCLEAR = "Es ist unklar, ob er ausgeführt wurde."


class Service:
    def __init__(self, peer, client, user, state):
        self.peer, self.client, self.user, self.state = peer, client, user, state
        self.id = header_connection(client, peer)["id"]
        self.prefix = "m_" + self.id.replace("-", "")[:12] + "_"

    def script(self, text, wait=60):
        """A command whose script calls the service: `R`, `W` are its reading and its writing tool."""
        return command(f"R, W = {self.prefix + 'read_state'!r}, {self.prefix + 'write_state'!r}\n{text}", wait)

    def read(self):
        return (self.prefix + "read_state", {"limit": 2})

    def calls(self, identity, tool):
        return receipts(identity, f"remote_mcp.{self.id}.{tool}")


def serving(peer, rust_server, monkeypatch, stand_in):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, user = account()
    provide(user, stand_in)
    return Service(peer, client, user, stand_in)


@pytest.fixture
def service(peer, stand_in, rust_server, monkeypatch):
    return serving(peer, rust_server, monkeypatch, stand_in)


def told(state):
    """Every tool result the model has read in its last request."""
    return [m["content"] for m in state.requests[-1]["messages"] if m["role"] == "tool"]


def completed(identity):
    assert row(identity)["state"] == "completed", (row(identity)["error"], brief(identity))


def unwatched(identity):
    with connection() as db:
        db.execute("UPDATE tasks SET watched=false WHERE id=%s", (identity,))


def answered(handler, value, result):
    payload = json.dumps({"jsonrpc": "2.0", "id": value["id"], "result": result}).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


def hooked(peer, answer):
    """`answer(params)` answers a call of a tool itself where it returns a result; `...` leaves it unanswered."""
    def hook(handler, value):
        result = answer(value["params"]) if value.get("method") == "tools/call" else None
        if result is None:
            return False
        if result is not ...:
            answered(handler, value, result)
        else:
            handler.close_connection = True
        return True

    peer["question"] = hook


@pytest.mark.parametrize("http_status", [400, 403])
def test_a_script_can_correct_a_call_after_reading_the_service_refusal(service, http_status):
    from test_content_origin import run_foreign
    foreign = []

    def before_reply():
        foreign.append(run_foreign(dict(id=identity)))

    seen = limited(service.peer, http_status, before_reply)
    service.state.moves = [service.script("""
print(call(R, limit=200)["error"])
print(call(R, limit=50)["content"][0]["text"])
""")]
    identity = submit(service.client, "Lies", tools=True)
    work()
    completed(identity)
    assert output(service.state).splitlines()[:2] == [LIMIT, "Accepted"], output(service.state)
    protocol = "2026-07-28" if service.peer["mode"] == "modern" else "2025-11-25"
    assert seen == [(200, protocol), (50, protocol)]
    # The first refusal already counts before the successful answer can count.
    assert foreign == [False, True]
    refusal_receipt(row(identity))
    assert [r["state"] for r in service.calls(identity, "read_state")] == ["failed", "completed"]


@handshake
@pytest.mark.parametrize("refusal", [404, -32602], ids=["http", "rpc"])
def test_a_script_asks_a_service_that_takes_the_handshake_nothing_new_first(service, refusal):
    """A service of the older protocol may answer the newer discovery with anything."""
    asked = []

    def hook(handler, value):
        if value.get("method") != "server/discover":
            return False
        # The engine asks this itself; only the client that scripts call through is meant here.
        if value["params"]["_meta"]["io.modelcontextprotocol/clientInfo"]["name"] == "Lumen":
            asked.append(value)
        if refusal < 0:
            handler.reply(200, {"jsonrpc": "2.0", "id": value["id"], "error": {"code": refusal, "message": "no"}})
        else:
            handler.reply(refusal, {})
        return True

    service.peer["question"] = hook
    service.state.moves = [service.script("""
for attempt in (1, 2):
    print(call(R, limit=2))
""")]
    identity = submit(service.client, "Alt", tools=True)
    work()
    completed(identity)
    assert output(service.state).count("Read synthetic state") == 2, output(service.state)
    assert not asked, asked


@handshake
def test_a_script_calls_the_service_like_the_model_does(service):
    state = service.state
    state.moves = [service.read(), service.script("""
read = call(R, limit=2)
print("READ", read["structuredContent"]["count"], read["content"][0]["text"])
print("WRITE", call(W, value=1)["content"][0]["text"])
print("NOPE", call(R[:14] + "_nope").get("error_code"), call("m_000000000000_read_state").get("error_code"))
done = subprocess.run(["lumen-tool", R, json.dumps({"limit": 2})], capture_output=True)
print("CODE", done.returncode)
"""), service.read()]
    identity = submit(service.client, "Lies", tools=True)
    work()
    completed(identity)
    lines = output(state).split("\n")
    assert lines[:4] == ["READ 2 Read synthetic state", 'WRITE Written {"value": 1}',
                         "NOPE unknown_tool unknown_tool", "CODE 0"], lines
    assert service.peer["writes"] == [{"value": 1}]
    reads = service.calls(identity, "read_state")
    assert len(reads) == 4 and all(r["state"] == "completed" for r in reads), brief(identity)
    assert [r["state"] for r in service.calls(identity, "write_state")] == ["completed"]
    # The model's own connection to the service outlives the script's.
    assert "Read synthetic state" in told(state)[-1], told(state)[-1]


@handshake
def test_the_whole_answer_a_dotted_name_images_and_errors(service):
    def answer(params):
        if params["name"] == "state.list":
            return {"content": [{"type": "text", "text": "x" * 200_000},
                                {"type": "image", "data": "aGFsbG8=", "mimeType": "image/png"}], "isError": False}
        if params["arguments"] == {"limit": 1}:
            return {"content": [{"type": "text", "text": "Der Dienst sagt nein"}], "isError": True}

    hooked(service.peer, answer)
    original = service.peer["question"]

    def listing(handler, value):
        if value.get("method") != "tools/list":
            return original(handler, value)
        payload = json.dumps({"jsonrpc": "2.0", "id": value["id"], "result": {"tools": [
            {"name": name, "inputSchema": {"type": "object"}, "annotations": {"readOnlyHint": True}}
            for name in ("read_state", "state.list")]}}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)
        return True

    service.peer["question"] = listing
    service.state.moves = [service.script("""
big = call(R.replace("read_state", "state_list"))
print(len(big["content"][0]["text"]), big["content"][1]["data"], big["content"][1]["mimeType"])
done = subprocess.run(["lumen-tool", R, json.dumps({"limit": 1})], capture_output=True, text=True)
print(done.returncode, json.loads(done.stdout)["isError"], json.loads(done.stdout)["content"][0]["text"])
""")]
    identity = submit(service.client, "Gross", tools=True)
    work()
    completed(identity)
    assert output(service.state).split("\n")[:2] == ["200000 aGFsbG8= image/png", "1 True Der Dienst sagt nein"], \
        output(service.state)


@handshake
@pytest.mark.parametrize("allow", [True, False], ids=["yes", "no"])
def test_a_change_of_a_run_nobody_watches_waits_for_her_and_then_goes_to_the_script(service, allow):
    state = service.state
    first = service.script("""
print("R", call(R, limit=2)["content"][0]["text"], flush=True)
answer = call(W, value=1)
print("DONE", answer.get("error") or answer["content"][0]["text"], flush=True)
""")

    def route(value, done):
        if done == 0:
            return first
        last = answers(value)
        return status(last[-1]["id"]) if last and last[-1]["running"] and done < 6 else TEXT

    state.route = route
    identity = submit(service.client, "Allein", tools=True)
    unwatched(identity)
    work()
    assert row(identity)["state"] == "waiting_approval", (row(identity)["error"], brief(identity), output(state))
    assert not service.peer.get("writes")
    base = f"/api/tasks/{identity}"
    [card] = service.client.get(base + "/tool-approvals").json()
    assert json.loads(card["body"]) == {"value": 1}, card
    service.client.post(f"{base}/approvals/tool/{card['id']}", json=dict(allow=allow)).raise_for_status()
    work()
    completed(identity)
    if allow:
        assert "DONE Written" in output(state) and service.peer["writes"] == [{"value": 1}], output(state)
    else:
        assert "DONE Nicht ausgeführt" in output(state) and not service.peer.get("writes"), output(state)
    assert "R Read synthetic state" in output(state), output(state)
    with connection() as db:
        from_outside = db.execute("SELECT c.result->>'status' AS status FROM assistant_tool_calls c WHERE c.task_id=%s "
                                  "AND jsonb_exists(c.source_revisions,'_remote_mcp')", (identity,)).fetchall()
    assert "success" in [r["status"] for r in from_outside]


@handshake
def test_reading_a_service_closes_the_network_of_a_command_that_holds_her_private(service):
    note = service.client.post("/api/documents",
                               json=dict(kind="note", title="Privat", body="GEHEIM-4711", ai_allowed=True))
    note.raise_for_status()
    state = service.state
    script = service.script(f"""
call("lumen_notes_read", id="{note.json()['id']}")
print("R", call(R, limit=2))
""")
    state.route = lambda value, done: script if done < 1 else TEXT
    identity = submit(service.client, "Netz", tools=True)
    unwatched(identity)
    work()
    completed(identity)
    [first] = answers(state.requests[-1])
    assert "withheld" in first["calls"] and "Read synthetic state" not in first["output"], first


@handshake
@pytest.mark.parametrize("allow", [True, False], ids=["yes", "no"])
def test_what_the_service_asks_waits_for_her_and_then_goes_to_the_script(service, allow):
    asking(service.peer)
    state = service.state
    first = service.script(f"""
answer = call(W, **{ORDER!r})
print("DONE", answer.get("error") or answer["content"][0]["text"], flush=True)
""")

    def route(value, done):
        if done == 0:
            return first
        last = answers(value)
        return status(last[-1]["id"]) if last and last[-1]["running"] and done < 6 else TEXT

    state.route = route
    identity = submit(service.client, "Schick", tools=True)
    work()
    assert row(identity)["state"] == "waiting_approval", (row(identity)["error"], brief(identity), output(state))
    assert not service.peer.get("writes")
    base = f"/api/tasks/{identity}"
    [card] = service.client.get(base + "/tool-approvals?repeat=true").json()
    assert card["body"] == MESSAGE, card
    values = dict(values=[{"approval_choice": "ALLOW_ONCE"}]) if allow else {}
    service.client.post(f"{base}/approvals/tool/{card['id']}", json=dict(allow=allow, **values)).raise_for_status()
    work()
    completed(identity)
    held, ended = answers(state.requests[-1])[-2:]
    assert held["running"] and "End this step" in held["calls"] and not held["output"], held
    notice = json.dumps(state.requests[-1]["messages"])
    assert ("the command that made the call makes it again" if allow else "The command still waits") in notice
    if allow:
        assert "DONE Written" in output(state) and service.peer["writes"] == [ORDER], output(state)
    else:
        assert "DONE Nicht ausgeführt" in output(state) and not service.peer.get("writes"), output(state)


@handshake
def test_a_connection_changed_in_the_middle_of_a_script_is_refused_from_then_on(service):
    seen = []

    def answer(params):
        seen.append(params)
        if len(seen) == 2:
            service.client.post("/api/services/mcp", json=dict(
                id=service.id, revision=1, title="Synthetic MCP 2", url=service.peer["origin"] + "/mcp",
                headers={"Authorization": "Bearer synthetic-mcp-secret"}, allow_tools=True)).raise_for_status()

    hooked(service.peer, answer)
    service.state.moves = [service.script("""
for i in range(4):
    answer = call(R, limit=2)
    print(i, answer.get("error", "ok"), flush=True)
""")]
    identity = submit(service.client, "Wechsel", tools=True)
    work()
    completed(identity)
    lines = output(service.state).split("\n")
    assert lines[0] == "0 ok" and lines[2:4] == [f"2 {CHANGED}", f"3 {CHANGED}"], lines
    assert len(seen) == 2


@handshake
def test_a_session_the_service_forgot_is_opened_anew_and_nothing_is_sent_twice(service):
    opened, forgotten, sent = [], set(), []

    def reply(handler, status, body=b"", session=None):
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        if session:
            handler.send_header("Mcp-Session-Id", session)
        handler.end_headers()
        handler.wfile.write(body)

    def hook(handler, value):
        """A whole service that hands out sessions and forgets the one its second change came over."""
        method, session = value.get("method"), handler.headers.get("Mcp-Session-Id")

        def answer(result, opening=None):
            reply(handler, 200, json.dumps({"jsonrpc": "2.0", "id": value["id"], "result": result}).encode(), opening)

        if method == "initialize":
            opened.append(f"session-{len(opened)}")
            answer({"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                    "serverInfo": {"name": "Synthetic", "version": "1"}}, opened[-1])
        elif session in forgotten:
            reply(handler, 404)
        elif method == "tools/list":
            answer({"tools": [{"name": "write_state", "inputSchema": {"type": "object"}}]})
        elif method == "tools/call":
            sent.append(value["params"]["arguments"]["value"])
            if sent[-1] == 2:
                forgotten.add(session)
                reply(handler, 404)
            else:
                answer({"content": [{"type": "text", "text": "ok"}]})
        else:
            reply(handler, 202)
        return True

    service.peer["question"] = hook
    service.state.moves = [service.script("""
for value in (1, 2, 3):
    print(value, call(W, value=value).get("error"), flush=True)
""")]
    identity = submit(service.client, "Vergessen", tools=True)
    work()
    completed(identity)
    lines = output(service.state).split("\n")
    assert lines[0] == "1 None" and lines[1] != "2 None" and lines[2] == "3 None", (lines, sent, opened, forgotten)
    assert sent == [1, 2, 3] and len(forgotten) == 1 and None not in forgotten, (sent, forgotten, opened)


@handshake
def test_a_service_that_never_answers_ends_only_that_call(service):
    hooked(service.peer, lambda params: ... if params["arguments"] == {"limit": 1} and
           service.peer["call_release"].wait(150) is False else None)
    service.state.moves = [service.script("""
started = time.monotonic()
print(call(R, limit=1).get("error"))
print(int(time.monotonic() - started), call(R, limit=2)["content"][0]["text"])
""", wait=150)]
    state = service.state
    state.route = follow(state.moves[0])
    identity = submit(service.client, "Stumm", tools=True)
    try:
        work()
    finally:
        service.peer["call_release"].set()
    completed(identity)
    lines = output(state).split("\n")
    assert "derselbe Aufruf darf noch einmal hinaus" in lines[0], lines
    took, text = lines[1].split(" ", 1)
    assert 110 <= int(took) <= 150 and text == "Read synthetic state", lines


@handshake
@pytest.mark.parametrize("pause", [0, 6], ids=["fast", "slow"])
def test_a_service_whose_list_never_ends_is_left_with_the_tools_it_named(service, pause):
    """The engine's own listing is one page; from the first call of the script on there is always one more."""
    tools = [dict(name=name, inputSchema=dict(type="object"), annotations=dict(readOnlyHint=name == "read_state"))
             for name in ("read_state", "write_state")]
    pages, state = [], service.state

    def listing(handler, value):
        if value.get("method") != "tools/list" or not state.requests:
            return False
        pages.append(value)
        time.sleep(pause)
        answered(handler, value, dict(tools=tools if len(pages) == 1 else [], nextCursor=f"page {len(pages)}"))
        return True

    service.peer["question"] = listing
    state.route = follow(service.script("""
started = time.monotonic()
print(call(R, limit=2)["content"][0]["text"], int(time.monotonic() - started))
""", wait=150))
    identity = submit(service.client, "Seiten", tools=True)
    work()
    completed(identity)
    text, took = output(state).strip().rsplit(" ", 1)
    assert text == "Read synthetic state" and int(took) < 60 and 1 < len(pages) <= 101, (text, took, len(pages))


@handshake
def test_a_call_taken_again_is_read_back_and_sent_once(service):
    """As when an answer was lost on its way to the command: the same call comes again."""
    service.state.moves = [service.script("""
import os, pathlib
folder = pathlib.Path(os.environ["LUMEN_CALLS"])
name = "e" * 32
def take():
    (folder / (name + ".new")).write_text(json.dumps({"name": W, "arguments": {"value": 7}}))
    (folder / (name + ".new")).rename(folder / (name + ".call"))
    while (folder / (name + ".call")).exists():
        time.sleep(0.05)
    answer = folder / (name + ".answer")
    text = answer.read_text()
    answer.unlink()
    return json.loads(text)
first, second = take(), take()
print(first["content"] == second["content"], "error" in second)
""")]
    identity = submit(service.client, "Zweimal", tools=True)
    work()
    completed(identity)
    assert output(service.state).split() == ["True", "False"], (output(service.state), brief(identity))
    assert service.peer["writes"] == [{"value": 7}] and len(service.calls(identity, "write_state")) == 1


@handshake
def test_after_a_restart_during_a_call_nothing_goes_out_twice(service):
    reached, release = threading.Event(), threading.Event()

    def answer(params):
        if params["name"] == "write_state" and params["arguments"] == {"value": 1}:
            service.peer.setdefault("writes", []).append(params["arguments"])
            reached.set()
            release.wait(30)
            return ...

    hooked(service.peer, answer)
    first = follow(service.script("""
for i in range(3):
    answer = call(W, value=i)
    print(i, answer.get("error", "ok"), flush=True)
"""))

    def route(value, done):
        """As a model told of a restart does: the command is not run again. Its receipt names it."""
        told = re.findall(r"lumen_computer_run \(receipt ([0-9a-f-]{36})\): carried out", json.dumps(value["messages"]))
        if not told:
            return first(value, done)
        seen = [m["content"] for m in value["messages"] if m["role"] == "tool"]
        jobs = re.findall(r'id\\*": ?\\*"([0-9a-f]{32})', json.dumps(seen))
        if not jobs:
            return ("lumen_lumen_conversation_read", {"view": "call", "id": told[-1]})
        last = answers(value)
        return status(jobs[-1]) if done < 14 and (not last or last[-1]["running"]) else TEXT

    state = service.state
    state.route = route
    identity = submit(service.client, "Neustart", tools=True)

    def start():
        return subprocess.Popen([str(native_worker.binary()), "worker"], env=native_worker.environment(None),
                                cwd=native_worker.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    worker = start()
    try:
        assert reached.wait(120), (brief(identity), row(identity)["state"])
        worker.kill()
        worker.wait(timeout=5)
        release.set()
        with connection() as db:
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (identity,))
        worker = start()
        watch(lambda: row(identity)["state"] in ENDED, 150)
    finally:
        release.set()
        worker.kill()
        worker.wait(timeout=5)
    completed(identity)
    assert service.peer["writes"] == [{"value": 0}, {"value": 1}, {"value": 2}], (service.peer["writes"], brief(identity))
    lines = output(state).split("\n")
    assert lines[0] == "0 ok" and UNCLEAR in lines[1] and lines[2] == "2 ok", lines
    assert len(service.calls(identity, "write_state")) == 3


@handshake
def test_a_subtask_reads_from_a_script_and_changes_nothing(service):
    state = service.state
    part = service.script("""
print("W", call(W, value=1).get("error"))
print("R", call(R, limit=2)["content"][0]["text"])
""")
    seen = []

    def route(value, done):
        if "ORDER-4711" in json.dumps([m for m in value["messages"] if m["role"] == "user"]):
            if done < 1:
                return part
            seen.extend(answers(value))
            return TEXT
        return ("lumen_lumen_subtask", {"titel": "Teil", "auftrag": "ORDER-4711"}) if done < 1 else TEXT

    state.route = route
    identity = submit(service.client, "Gib es weiter", tools=True)
    work()
    native_worker.execute(only_part(identity))
    native_worker.step("subtasks")
    work()
    completed(identity)
    assert seen and "W " + UNWATCHED in seen[-1]["output"] and "R Read synthetic state" in seen[-1]["output"], seen
    assert not service.peer.get("writes")


def test_a_program_on_her_computer_is_not_called_from_a_command(stand_in, rust_server, monkeypatch):
    monkeypatch.setenv("LUMEN_VAULT_CONNECTOR_URL", str(rust_server.base_url).rstrip("/"))
    client, user, device = desktop()
    provide(user, stand_in)
    with desk(rust_server, client, device) as host:
        saved = connect(rust_server, client, device)
        click = "m_" + saved["id"].replace("-", "")[:12] + "_click"
        stand_in.moves = [command(f"print(call({click!r}, x=1).get('error'))")]
        identity = submit(client, "Klick", tools=True)
        work()
        completed(identity)
        assert output(stand_in).startswith("Not executed: make this call yourself"), output(stand_in)
        assert "tools/call" not in [request["message"]["method"] for request in host.requests]


@handshake
def test_a_script_reads_200_times_and_only_the_sum_reaches_the_model(service):
    state = service.state
    state.route = follow(service.script("""
print("SUM", sum(call(R, limit=2)["structuredContent"]["count"] for _ in range(200)))
""", wait=150))
    identity = submit(service.client, "Zaehle", tools=True)
    work()
    completed(identity)
    assert "SUM 400" in output(state), output(state)
    assert len(state.requests) <= 3 and "Read synthetic state" not in json.dumps(state.requests[-1]["messages"])
    assert len(service.calls(identity, "read_state")) == 200


@handshake
def test_a_hundred_calls_of_one_step_all_run(service):
    """A hundred times the same reading call, then a hundred different changing ones: each runs, and exactly once."""
    service.state.moves = [[service.read()] * 100, [(service.prefix + "write_state", {"value": n}) for n in range(100)]]
    identity = submit(service.client, "Lies alles, dann ändere alles", tools=True)
    work()
    completed(identity)
    read = [text for text in told(service.state) if "Read synthetic state" in text]
    assert len(read) == 100, (len(read), set(told(service.state)))
    assert [r["state"] for r in service.calls(identity, "read_state")] == ["completed"] * 100
    assert sorted(w["value"] for w in service.peer["writes"]) == list(range(100))


@handshake
def test_a_reading_call_may_be_made_again_after_an_error_and_a_changing_one_may_not(service):
    """By the model and by a command: a service that is busy for a moment does not close a source for the whole run."""
    tries = []

    def answer(params):
        call = (params["name"], json.dumps(params["arguments"]))
        tries.append(call)
        if tries.count(call) == 1:
            return {"content": [{"type": "text", "text": "Zu viele Anfragen, gleich noch einmal"}], "isError": True}

    hooked(service.peer, answer)
    write = (service.prefix + "write_state", {"value": 1})
    service.state.moves = [service.read(), service.read(), write, write, service.script("""
print("READ", [call(R, limit=2)["content"][0]["text"] for _ in range(2)])
print("WRITE", call(W, value=2)["content"][0]["text"], call(W, value=2).get("error"))
""")]
    identity = submit(service.client, "Noch einmal", tools=True)
    work()
    completed(identity)
    results = told(service.state)
    assert "Zu viele Anfragen" in results[0] and "Read synthetic state" in results[1], results
    assert "Zu viele Anfragen" in results[2] and "nicht wiederholen" in results[3], results
    lines = output(service.state).split("\n")
    assert lines[0] == "READ ['Read synthetic state', 'Read synthetic state']", lines
    assert lines[1].startswith("WRITE Zu viele Anfragen") and "nicht wiederholen" in lines[1], lines
    assert not service.peer.get("writes"), service.peer["writes"]


@handshake
def test_services_that_keep_a_stream_open_take_no_place(service):
    """Five services whose connection has the protocol's standalone stream: neither the model's request nor a call
    stands behind these."""
    service.peer["stream"] = True
    prefixes = [service.prefix] + ["m_" + header_connection(service.client, service.peer)["id"].replace("-", "")[:12] + "_"
                                   for _ in range(4)]
    service.state.moves = [[(prefix + "read_state", {"limit": 2}) for prefix in prefixes for _ in range(6)]]
    identity = submit(service.client, "Lies überall", tools=True)
    started = time.monotonic()
    work()
    completed(identity)
    read = [text for text in told(service.state) if "Read synthetic state" in text]
    assert len(read) == 30, (len(read), {text for text in told(service.state) if text not in read})
    assert service.peer["streams"] >= 5 and time.monotonic() - started < 40, (service.peer["streams"], time.monotonic() - started)


@pytest.mark.skipif(not os.getenv("LUMEN_SCRIPT_MEASURE"), reason="a measurement, run by hand")
@pytest.mark.parametrize("way", ["script", "one step", "one per step"])
@handshake
def test_measure(service, way):
    state, read = service.state, service.read()
    if way == "script":
        state.route = follow(service.script("""
print("SUM", sum(call(R, limit=2)["structuredContent"]["count"] for _ in range(200)))
""", wait=150))
    else:
        state.moves = [[read] * 200] if way == "one step" else [read] * 200
    identity = submit(service.client, "Miss", tools=True)
    started = time.monotonic()
    work()
    completed(identity)
    print("MEASURE", way, "requests", len(state.requests), "characters", sum(state.sizes),
          "seconds", round(time.monotonic() - started, 1), "receipts", len(service.calls(identity, "read_state")))
