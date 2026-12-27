"""A model at an address of one's own (Ollama, LM Studio, llama.cpp, vLLM): the connection check asks the model server
for the window it serves and whether the model uses a tool, and the engine of every run and Code conversation gets the
window. With the real engine (`LUMEN_OPENCODE_BIN`, or the image's `/usr/local/bin/opencode`) against a stand-in for the
model server on a loopback port; no model, no key."""
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import native_worker
import service_keys
from test_auth import account
from test_provider_wait import code_project, project_runtime, row, work  # noqa: F401
from test_rust_api import auth, rust_server as rust_server  # noqa: F401
from test_rust_provider import allow
from test_taskexec import submit

ENGINE = os.getenv("LUMEN_OPENCODE_BIN") or "/usr/local/bin/opencode"
ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not Path(ENGINE).is_file(), reason="needs the engine of the image")

MARK = "NEWEST-RESULT-MARK"
MODEL = "llama3"
#: the headings the engine wants its summary of a conversation in
SUMMARY = ("## Objective\n- read\n\n## Requirements\n- (none)\n\n## Decisions\n- (none)\n\n## Work State\n### Completed\n"
           "- (none)\n\n## Next Move\n1. answer")


class Server:
    """A model server that says about itself what `program` says, and answers like a model."""

    def __init__(self):
        self.program, self.window = "llamacpp", 32768
        #: what the model does with the one tool of the check: "used", "ignored", "refused" (400), "broken" (500)
        self.tools = "used"
        #: seconds before the server names a window; True: its list of models redirects
        self.slow, self.redirect = 0, False
        #: refuse a request that does not fit the window, as llama.cpp does
        self.enforce = False
        #: the key every request needs; "": none
        self.key = ""
        #: its lists are not for this caller, its conversations are
        self.forbidden = False
        #: the status every list gets instead; 0: the list
        self.listing = 0
        #: "empty": the list names no model
        self.listed = "model"
        #: models listed before the one that converses; the status the server answers a conversation with each model,
        #: 0: it hangs up without a word
        self.before, self.refusing = [], {}
        #: the Retry-After of such a refusal; None: none
        self.retry = None
        #: the model of every request for a conversation, in order
        self.asked = []
        #: the model of a run: called with the request, gives (tool, arguments), a text, or None for "OK"
        self.script = None
        self.gets, self.requests, self.checks, self.refused = [], [], [], []
        self.origin = ""

    def window_of(self, path):
        """The body of `path` in the form of `program`, or None where that program has no such path."""
        model = {"id": f"{MODEL}:latest" if self.program == "ollama" else MODEL, "object": "model"}
        if path == "/v1/models" and self.program != "website":
            if self.program == "llamacpp":
                model["meta"] = {"n_ctx": self.window, "n_ctx_train": 131072}
            if self.program == "vllm":
                model["max_model_len"] = self.window
            rows = [] if self.listed == "empty" else [*({"id": other, "object": "model"} for other in self.before), model]
            return {"object": "list", "data": rows}
        if path == "/api/v1/models" and self.program == "lmstudio":
            return {"models": [{"key": MODEL, "max_context_length": 131072,
                                "loaded_instances": [{"id": MODEL, "config": {"context_length": self.window}}]}]}
        if path == "/api/ps" and self.program == "ollama":
            return {"models": [{"name": f"{MODEL}:latest", "model": f"{MODEL}:latest", "context_length": self.window,
                                "details": {"context_length": 131072}}]}
        return None


def size(value):
    """About the tokens of a request, as the engine counts them itself."""
    return len(json.dumps(value["messages"], ensure_ascii=False) + json.dumps(value.get("tools"), ensure_ascii=False)) // 4


@pytest.fixture
def server(monkeypatch):
    state = Server()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, status, data, kind="application/json", headers=()):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def stranger(self):
            """Whether this request lacks the key the server asks for; answered then."""
            if not state.key or self.headers.get("Authorization") == f"Bearer {state.key}":
                return False
            self.send(401, b'{"error":"Unauthorized"}')
            return True

        def do_GET(self):
            state.gets.append(self.path)
            if self.stranger():
                return
            if state.forbidden:
                return self.send(403, b'{"error":"Forbidden"}')
            if state.listing:
                return self.send(state.listing, b'{"error":"Loading model"}')
            if state.redirect and self.path == "/v1/models":
                return self.send(302, b"", headers=[("Location", state.origin + "/v1/elsewhere")])
            body = state.window_of("/v1/models" if self.path == "/v1/elsewhere" else self.path)
            if body is None:
                return self.send(404, b"404 page not found", "text/plain")
            time.sleep(state.slow)
            try:
                self.send(200, json.dumps(body).encode())
            except OSError:
                pass  # the server gave up

        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.stranger():
                return
            if value.get("stream"):
                state.asked.append(value["model"])
            if state.refusing.get(value["model"]) == 0:
                self.close_connection = True
                return
            if value["model"] in state.refusing:
                return self.send(state.refusing[value["model"]],
                                 json.dumps({"error": {"message": f"{value['model']} does not support chat"}}).encode(),
                                 headers=[("Retry-After", state.retry)] if state.retry else ())
            # vLLM refuses a request for a longer answer than its window holds.
            asked = value.get("max_completion_tokens") or value.get("max_tokens") or 0
            if state.program == "vllm" and asked > state.window:
                state.refused.append(value)
                return self.send(400, json.dumps({"object": "error", "message":
                    f"max_completion_tokens={asked} cannot be greater than max_total_tokens={state.window}."}).encode())
            if not value.get("stream"):
                state.checks.append(value)
                if state.tools == "refused":
                    return self.send(400, json.dumps({"error": {"message": f"{MODEL} does not support tools"}}).encode())
                if state.tools == "broken":
                    return self.send(500, b'{"error":"out of memory"}')
                call = [{"id": "c1", "type": "function",
                         "function": {"name": value["tools"][0]["function"]["name"], "arguments": "{}"}}]
                message = ({"role": "assistant", "tool_calls": call} if state.tools == "used"
                           else {"role": "assistant", "content": "OK"})
                return self.send(200, json.dumps({"choices": [{
                    "index": 0, "message": message, "finish_reason": "tool_calls" if state.tools == "used" else "stop"}]}).encode())
            state.requests.append(value)
            tokens = size(value)
            if state.enforce and tokens > state.window:
                state.refused.append(value)
                return self.send(400, json.dumps({"error": {
                    "code": 400, "type": "exceed_context_size_error", "n_prompt_tokens": tokens, "n_ctx": state.window,
                    "message": f"request ({tokens} tokens) exceeds the available context size ({state.window} tokens), "
                               "try increasing it"}}).encode())
            step = state.script(value) if state.script else None
            if isinstance(step, tuple):
                delta, finish = {"role": "assistant", "tool_calls": [{"index": 0, "id": f"call_{len(state.requests)}",
                                 "type": "function", "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}, "tool_calls"
            else:
                delta, finish = {"role": "assistant", "content": step or "OK"}, "stop"
            said = len(json.dumps(delta, ensure_ascii=False)) // 4
            head = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": value["model"]}
            events = [{**head, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {**head, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                      {**head, "choices": [], "usage": {"prompt_tokens": tokens, "completion_tokens": said,
                                                        "total_tokens": tokens + said}}]
            raw = "".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n\n"
            return self.send(200, raw.encode(), "text/event-stream")

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    state.origin = f"http://127.0.0.1:{http.server_port}"
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", ENGINE)
    monkeypatch.setenv("LUMEN_ENGINE_SKILLS", str(ROOT / "server/skills"))
    yield state
    http.shutdown()
    http.server_close()


@pytest.fixture
def chat(server, isolated_database, rust_server):
    client, user = account()
    allow(user, server.origin)
    return SimpleNamespace(client=client, user=user, server=server, api=rust_server)


def body(chat, **changed):
    return {"provider": "local", "base_url": chat.server.origin + "/v1", "api_key": "", "model": MODEL, **changed}


def setup(chat, **changed):
    answer = chat.client.post("/api/provider/setup", headers=auth(chat.client), json=body(chat, **changed))
    assert answer.status_code == 200, answer.text
    return answer.json()


def stored(chat):
    return service_keys.load_config(chat.user["id"])


def shown(chat):
    return chat.client.get("/api/provider", headers=auth(chat.client)).json()["own_model"]


@pytest.mark.parametrize("program", ["llamacpp", "vllm", "lmstudio", "ollama"])
def test_the_window_the_server_really_serves_is_saved_and_shown(chat, program):
    chat.server.program = program
    setup(chat)
    assert stored(chat)["model_info"] == {"id": f"local/{MODEL}", "program": program, "window": 32768,
                                          "tools": True, "limit": {"context": 32768}}
    assert shown(chat) == {"window": 32768, "needed": 24000, "program": program, "tools": True}


def test_a_window_too_small_for_lumen_is_said_and_no_limit_given(chat):
    chat.server.program, chat.server.window = "ollama", 20480
    setup(chat)
    # Below what a run needs the engine gets only the length of an answer: it compacts and clamps as before.
    assert stored(chat)["model_info"] == {"id": f"local/{MODEL}", "program": "ollama", "window": 20480, "tools": True,
                                          "limit": {"output": 20480}}
    assert shown(chat) == {"window": 20480, "needed": 24000, "program": "ollama", "tools": True}
    # Kein Verbot: the run goes as before, without the engine compacting a conversation that cannot get smaller.
    chat.server.requests.clear()
    task = submit(chat.client, "Lies die Datei", tools=True)
    work()
    assert row(task)["state"] == "completed", row(task)["error"]
    assert [r["max_completion_tokens"] for r in chat.server.requests if r.get("tools")] == [20480]


@pytest.mark.parametrize("case", ["silent", "slow", "redirect"])
def test_a_server_that_names_no_window_leaves_all_as_before(chat, case):
    if case == "silent":
        chat.server.program = "other"
    chat.server.slow = 6 if case == "slow" else 0
    chat.server.redirect = case == "redirect"
    started = time.monotonic()
    setup(chat)
    assert time.monotonic() - started < 45
    assert stored(chat)["model_info"] == {"id": f"local/{MODEL}", "tools": True}
    assert shown(chat) == {"window": None, "needed": 24000, "program": None, "tools": True}
    assert "/v1/elsewhere" not in chat.server.gets, "no redirect is followed"


def test_a_window_learned_before_does_not_outlive_a_server_that_says_nothing_now(chat):
    setup(chat)
    assert stored(chat)["model_info"]["window"] == 32768
    chat.server.program = "other"
    setup(chat)
    assert "window" not in stored(chat)["model_info"] and "limit" not in stored(chat)["model_info"]


def test_saving_keeps_the_window_only_for_the_same_address_and_model(chat):
    setup(chat)
    learned = stored(chat)["model_info"]
    for changed, kept in (({}, learned), ({"model": "another"}, None), ({"base_url": chat.server.origin + "/v2"}, None)):
        service_keys.store_provider(chat.user["id"], {**body(chat), "model": f"local/{MODEL}", "model_info": learned})
        answer = chat.client.post("/api/provider", headers=auth(chat.client), json=body(chat, **changed))
        assert answer.status_code == 200, answer.text
        assert stored(chat).get("model_info") == kept, changed


@pytest.mark.parametrize("answer,tools", [("used", True), ("ignored", False), ("refused", "refused"), ("broken", None)])
def test_one_harmless_tool_shows_whether_the_model_uses_tools(chat, answer, tools):
    chat.server.tools = answer
    setup(chat)
    assert shown(chat)["tools"] == tools and shown(chat)["window"] == 32768
    check, = chat.server.checks
    assert len(check["tools"]) == 1 and "tool_choice" not in check and "max_tokens" not in check


def test_the_replacement_model_is_asked_the_same(chat):
    chat.server.program, chat.server.tools = "vllm", "ignored"
    answer = chat.client.put("/api/provider/fallback", headers=auth(chat.client), json=body(chat))
    assert answer.status_code == 200, answer.text
    assert answer.json()["own_model"] == {"window": 32768, "needed": 24000, "program": "vllm", "tools": False}
    assert stored(chat)["fallback"]["model_info"]["limit"] == {"context": 32768}


@pytest.mark.parametrize("window", [24576, 16384])
def test_vllm_with_a_small_window_is_set_up_and_runs(chat, window):
    """vLLM refuses a longer answer than its window holds, and the engine asks for 32 000 tokens unless told: the
    check itself needs the window."""
    server = chat.server
    server.program, server.window, server.enforce = "vllm", window, True
    setup(chat)
    spare = chat.client.put("/api/provider/fallback", headers=auth(chat.client), json=body(chat))
    assert spare.status_code == 200, spare.text
    assert stored(chat)["model_info"]["window"] == window == stored(chat)["fallback"]["model_info"]["window"]
    server.requests.clear()
    task = submit(chat.client, "Was ist heute?", tools=True)
    work()
    assert row(task)["state"] == "completed", row(task)["error"]
    assert not server.refused, [r.get("max_completion_tokens") for r in server.refused]
    assert [bool(r.get("tools")) for r in server.requests if size(r) > 2000] == [True], "no summary is made"


@pytest.mark.parametrize("approved,typed", [("http://modell.test:11434", "http://MODELL.Test:11434/v1"),
                                            ("http://modell.test", "http://modell.test:80/v1"),
                                            ("http://MODELL.test:80", "http://modell.test/v1")])
def test_an_approved_address_is_the_same_however_it_is_written(chat, approved, typed):
    """The page approves what the browser makes of an address: names in small letters, no port that goes without
    saying. What she typed must be found there."""
    allow(chat.user, approved)
    answer = chat.client.post("/api/provider", headers=auth(chat.client), json=body(chat, base_url=typed))
    assert answer.status_code == 200, answer.text
    assert chat.client.get("/api/provider", headers=auth(chat.client)).json()["address_approved"] is True


def refused(chat, path="/api/provider/setup", **changed):
    started = time.monotonic()
    answer = chat.client.post(path, headers=auth(chat.client), json=body(chat, **changed))
    assert answer.status_code == 502, answer.text
    assert time.monotonic() - started < 20
    return answer.json()["detail"]


NOBODY = "Unter dieser Adresse antwortet niemand. Läuft das Programm, ist es im Netz erreichbar und stimmt der Port?"
KEY = "Der Modell-Server verlangt einen gültigen Schlüssel."
NO_SERVER = "Unter dieser Adresse antwortet kein Modell-Server. Prüfe die Adresse; meist endet sie auf /v1."


@pytest.mark.parametrize("model", [MODEL, ""], ids=["chosen", "automatic"])
def test_a_check_that_reaches_no_model_says_the_next_step(chat, model):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        nobody = f"http://127.0.0.1:{free.getsockname()[1]}"
    allow(chat.user, nobody)
    assert refused(chat, base_url=nobody + "/v1", model=model) == NOBODY
    assert refused(chat, "/api/provider/models", base_url=nobody + "/v1") == NOBODY
    chat.server.key = "synthetic-key"
    assert refused(chat, model=model) == KEY
    chat.server.key, chat.server.program = "", "website"
    if not model:
        assert refused(chat, model=model) == NO_SERVER, "a list is what an automatic choice needs"
    chat.server.program, chat.server.listed = "llamacpp", "empty"
    if not model:
        assert refused(chat, model=model) == ("Unter dieser Adresse gibt es noch kein Modell. Lade eines in deinem "
                                              "Programm und versuche es erneut.")


def test_a_server_that_keeps_its_list_to_itself_is_said_so_and_still_checked(chat):
    chat.server.forbidden = True
    assert refused(chat, "/api/provider/models") == NO_SERVER
    setup(chat)


SILENT = "Dieses Modell antwortet nicht im Gespräch. Wähle in der Liste ein anderes. Deine bisherige Verbindung bleibt erhalten."
REFUSED = ("Der Anbieter hat die Testanfrage abgelehnt. Prüfe Schlüssel, Modellzugriff und Kontingent. "
           "Deine bisherige Verbindung bleibt erhalten.")
SLOW = "Das Modell antwortet nicht rechtzeitig. Versuche es erneut oder wähle ein anderes Modell."


@pytest.mark.parametrize("busy", [503, 429, 0], ids=["loading", "overloaded", "silent"])
def test_a_busy_model_server_is_not_called_a_wrong_address(chat, busy):
    """A model server that is still loading or has too much to do: the address is right, she waits."""
    chat.server.listing, chat.server.slow = busy, 0 if busy else 22
    answer = chat.api.post("/api/provider/models", headers=auth(chat.client), json=body(chat), timeout=40)
    assert (answer.status_code, answer.json()["detail"]) == (502, SLOW), answer.text


def test_a_list_behind_a_key_the_conversation_does_not_ask_for_is_no_obstacle(chat):
    """The model itself is asked, and what it says about the key counts."""
    chat.server.listing = 401
    setup(chat)
    # The same address, and the conversation asks for the key as well.
    chat.server.key = "synthetic-key"
    assert refused(chat) == KEY
    for part in ("fallback", "vision"):
        answer = chat.client.put(f"/api/provider/{part}", headers=auth(chat.client), json=body(chat))
        assert (answer.status_code, answer.json()["detail"]) == (502, KEY), (part, answer.text)


def test_without_a_chosen_model_each_is_asked_until_one_converses(chat):
    """What a model can do is not told by its name."""
    chat.server.before, chat.server.refusing = ["bge-m3", "whisper"], {"bge-m3": 400, "whisper": 400}
    answer = setup(chat, model="")
    assert answer["model"]["id"] == f"local/{MODEL}" and chat.server.asked == ["bge-m3", "whisper", MODEL]
    assert [m["name"] for m in answer["models"]] == ["bge-m3", "whisper", MODEL], "all are still listed"
    assert refused(chat, model="bge-m3") == SILENT
    chat.server.asked.clear()
    chat.server.refusing[MODEL] = 400
    # She chose none, so none is the one to take another for.
    assert refused(chat, model="") == REFUSED and chat.server.asked == ["bge-m3", "whisper", MODEL]


@pytest.mark.parametrize("status,said", [(401, KEY), (402, REFUSED)])
def test_any_other_refusal_ends_the_search_for_a_model_at_once(chat, status, said):
    chat.server.before, chat.server.refusing = ["bge-m3"], {"bge-m3": status}
    assert refused(chat, model="") == said
    assert set(chat.server.asked) == {"bge-m3"}


@pytest.mark.parametrize("status", [0, 503])
def test_a_server_that_fails_ends_the_search_for_a_model(chat, status):
    """No answer at all, or the server's own failure (overloaded, still loading), says nothing about the model: the
    next is not asked."""
    chat.server.before, chat.server.refusing = ["bge-m3"], {"bge-m3": status}
    # The engine asks a model that hangs up or is overloaded again and again before it gives up: about a minute and a half.
    answer = chat.api.post("/api/provider/setup", headers=auth(chat.client), json=body(chat, model=""), timeout=300)
    assert answer.status_code == 502, answer.text
    assert answer.json()["detail"].startswith("Das Modell antwortet nicht rechtzeitig.")
    assert set(chat.server.asked) == {"bge-m3"}


def test_a_list_asked_again_at_once_is_not_held_by_the_one_before(chat):
    """She corrects a typing mistake: the page ends the first request, which must free her for the next."""
    chat.server.slow = 8
    with pytest.raises(httpx.ReadTimeout):
        chat.api.post("/api/provider/models", headers=auth(chat.client), json=body(chat), timeout=1)
    chat.server.slow = 0
    deadline = time.monotonic() + 4
    while True:
        status = chat.api.post("/api/provider/models", headers=auth(chat.client), json=body(chat)).status_code
        if status != 429 or time.monotonic() > deadline:
            break
        time.sleep(.2)
    assert status == 200


def test_a_run_gets_the_window(chat):
    chat.server.window = 24000
    setup(chat)
    chat.server.requests.clear()
    task = submit(chat.client, "Was ist heute?", tools=True)
    work()
    assert row(task)["state"] == "completed", row(task)["error"]
    run, = [r for r in chat.server.requests if r.get("tools")]
    # Without the window the engine asks for 32 000 tokens of answer, which vLLM refuses for a window of 24 000.
    assert 0 < run["max_completion_tokens"] < 24000 - size(run) + 500, run["max_completion_tokens"]


def read_file(value):
    """The model reads `gross.txt` with the engine's own tool."""
    tool = next(t["function"] for t in value["tools"] if t["function"]["name"] == "read")
    return "read", {"filePath" if "filePath" in tool["parameters"]["properties"] else "path": "gross.txt"}


def test_at_the_smallest_window_a_new_code_conversation_still_reads_a_file(chat, project_runtime):  # noqa: F811
    """`own_model::NEEDED`: the instructions and tools of a Code conversation and a file of 17 500 characters stay below
    the seven eighths the engine compacts at. In a window of 20 480 the file went into a summary unread."""
    server = chat.server
    server.enforce, server.window = True, 24000
    setup(chat)
    coding = code_project(project_runtime, chat.client, chat.user, server)
    (coding.folder / "gross.txt").write_text(MARK + "\n" + "eine Zeile des Berichts.\n" * 700)
    server.script = lambda value: (None if not value.get("tools") or any(m["role"] == "tool" for m in value["messages"])
                                   else read_file(value))
    server.requests.clear()
    turn = coding.turn("Lies die Datei gross.txt.")
    work()
    assert row(turn)["state"] == "completed", row(turn)["error"]
    assert [bool(r.get("tools")) for r in server.requests] == [True, True], "no summary is made"
    assert MARK in json.dumps([m for m in server.requests[-1]["messages"] if m["role"] == "tool"])


def test_a_code_conversation_gets_the_window_and_reads_its_newest_result(chat, project_runtime):  # noqa: F811
    """A conversation that fills the window: the engine compacts before it asks, so the file read next reaches the model
    as a result. Without the window the request is refused as too long, and the compaction after it writes the result
    into the flowing text of a summary, where the model does not get it."""
    server = chat.server
    server.enforce = True
    setup(chat)
    coding = code_project(project_runtime, chat.client, chat.user, server)

    def model(value):
        said = json.dumps(value["messages"][-1], ensure_ascii=False)
        # The engine asks for its summaries with or without tools on offer.
        if "structured summary" in said or "consolidated summary" in said:
            return SUMMARY
        if "Erzähl viel" in said:
            return "viel zu sagen. " * ((server.window * 89 // 100 - size(value)) * 4 // 15)
        return read_file(value) if "Lies die Datei" in said else None

    server.script = model
    first = coding.turn("Erzähl viel.")
    work()
    assert row(first)["state"] == "completed", row(first)["error"]
    (coding.folder / "gross.txt").write_text(MARK + "\n" + "eine Zeile des Berichts.\n" * 700)
    server.requests.clear()
    second = coding.turn("Lies die Datei gross.txt.")
    work()
    assert row(second)["state"] == "completed", row(second)["error"]
    runs = [r for r in server.requests if r.get("tools")]
    assert all(r["max_completion_tokens"] < server.window for r in runs), [r["max_completion_tokens"] for r in runs]
    assert not server.refused, [size(r) for r in server.refused]
    results = [m for m in runs[-1]["messages"] if m["role"] == "tool"]
    assert results and MARK in json.dumps(results[-1]), [m["role"] for m in runs[-1]["messages"]]
    assert native_worker.step("outbox")["dispatched"] == 0
