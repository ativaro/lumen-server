"""The actual Rust process exchanges HTTP/SSE with a local deterministic peer."""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Event, Thread
from urllib.parse import unquote
import time

import pytest

from server.engine_transport import NativeResponseError, response


@pytest.fixture
def peer():
    class Peer:
        started = Event()
        finished = False
        blocked = False
        prompts = 0
        streams = 0
        payload = None
        structured = False
        incomplete = False
        status_queries = 0
        burst = False
        session = "turn_1"
        creates = []
        aborts = 0
        deletes = 0
        mcp = {"lumen": {"status": "connected"}}
        skills = None
        usage = {"data": {"id": "turn_1", "tokens": {"input": 6, "output": 1, "reasoning": 0,
                  "cache": {"read": 0, "write": 0}}, "title": "Private title"}}

    state = Peer()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def authorized(self):
            return (
                self.headers.get("Authorization")
                == "Basic " + base64.b64encode(b"opencode:test-only").decode()
            )

        def reply(self, value):
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            self.path = unquote(self.path)
            assert self.authorized()
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"null")
            if self.path == "/session":
                state.creates.append(payload)
                self.reply({"id": state.session})
                return
            if self.path.endswith("/abort"):
                state.aborts += 1
                self.reply(True)
                return
            state.prompts += 1
            state.payload = payload
            state.started.set()
            if self.path.endswith("/message"):
                state.structured = True
                self.reply(
                    {
                        "info": {
                            "role": "assistant",
                            "time": {} if state.incomplete else {"completed": 1},
                            "structured": {"answer": "verified"},
                        },
                        "parts": [],
                    }
                )
            else:
                assert self.path == "/session/turn_1/prompt_async"
                self.reply({})

        def do_DELETE(self):
            assert self.authorized()
            assert self.path == "/session/turn%5F1"
            state.deletes += 1
            self.reply(True)

        def do_GET(self):
            self.path = unquote(self.path)
            assert self.authorized()
            if self.path == "/event":
                state.streams += 1
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                frames = [
                    {
                        "type": "message.updated",
                        "properties": {"info": {"id": "a", "sessionID": "turn_1", "role": "assistant"}},
                    },
                    {
                        "type": "message.part.updated",
                        "properties": {
                            "part": {
                                "id": "p",
                                "messageID": "a",
                                "sessionID": "turn_1",
                                "type": "text",
                                "text": "Live text",
                            }
                        },
                    },
                ]
                try:
                    for frame in frames:
                        self.wfile.write(("data: " + json.dumps(frame) + "\n\n").encode())
                        self.wfile.flush()
                        time.sleep(0.06)
                    if state.burst:
                        for index in range(200):
                            frame = {
                                "id": str(index),
                                "type": "message.part.delta",
                                "data": {
                                    "sessionID": "turn_1",
                                    "messageID": "a",
                                    "partID": "p",
                                    "field": "text",
                                    "delta": "x",
                                },
                            }
                            self.wfile.write(("data: " + json.dumps(frame) + "\n\n").encode())
                            self.wfile.flush()
                    state.finished = not state.blocked
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True
            elif self.path == "/session/turn_1/message":
                self.reply(
                    [
                        {
                            "info": {
                                "id": "a",
                                "sessionID": "turn_1",
                                "role": "assistant",
                                "time": {"completed": 1},
                                "finish": "stop",
                            },
                            "parts": [
                                {
                                    "id": "p",
                                    "messageID": "a",
                                    "sessionID": "turn_1",
                                    "type": "text",
                                    "text": "Verified final",
                                }
                            ],
                        }
                    ]
                    if state.finished
                    else []
                )
            elif self.path == "/session/status":
                state.status_queries += 1
                if state.structured and state.status_queries >= 2:
                    state.finished = True
                self.reply({"turn_1": {"type": "idle" if state.finished else "busy"}})
            elif self.path == "/mcp":
                self.reply(state.mcp)
            elif self.path == "/skill":
                from server.engine import NATIVE_SKILLS

                self.reply(state.skills if state.skills is not None else [{"name": name} for name in NATIVE_SKILLS])
            elif self.path == "/api/session/turn_1":
                self.reply(state.usage)
            else:
                self.send_response(404)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, "http://127.0.0.1:" + str(server.server_port)
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_native_response_streams_and_does_not_repeat_prompt(peer):
    state, url = peer
    updates = []
    traces = []
    value = response(
        url,
        "test-only",
        {"parts": [{"type": "text", "text": "Synthetic request"}]},
        lambda: None,
        native=True,
        progress=updates.append,
        trace=traces.append,
    )
    assert value["parts"][0]["text"] == "Verified final"
    assert "Live text" in updates and updates[-1] == "Verified final"
    assert traces and state.prompts == 1


def test_native_structured_response_keeps_typed_result(peer):
    state, url = peer
    value = response(
        url,
        "test-only",
        {"format": {"type": "json_schema", "schema": {"type": "object"}}},
        lambda: None,
    )
    assert value["info"]["structured"] == {"answer": "verified"}
    assert state.prompts == 1


def test_native_structured_result_waits_for_idle(peer):
    state, url = peer
    value = response(
        url,
        "test-only",
        {"format": {"type": "json_schema", "schema": {"type": "object"}}},
        lambda: None,
        native=True,
    )
    assert value["info"]["structured"] == {"answer": "verified"}
    assert state.status_queries >= 2


def test_native_structured_result_must_be_complete(peer):
    state, url = peer
    state.incomplete = True
    with pytest.raises(NativeResponseError) as failed:
        response(
            url,
            "test-only",
            {"format": {"type": "json_schema", "schema": {"type": "object"}}},
            lambda: None,
        )
    assert failed.value.status == 422


def test_native_response_cancellation_stops_without_result(peer):
    state, url = peer
    state.blocked = True

    def check():
        if state.started.is_set():
            raise RuntimeError("Permission revoked")

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="Permission revoked"):
        response(url, "test-only", {}, check, native=True)
    assert time.monotonic() - started < 2
    assert state.prompts == 1 and state.aborts == 1


def test_native_response_timeout_includes_live_stream(peer):
    state, url = peer
    state.blocked = True
    with pytest.raises(NativeResponseError) as failed:
        response(url, "test-only", {}, lambda: None, native=True, seconds=0.2)
    assert failed.value.status == 504
    assert state.aborts == 1


def test_native_response_refuses_non_loopback_target():
    with pytest.raises(NativeResponseError):
        response("https://example.invalid", "test-only", {}, lambda: None, seconds=0.2)


@pytest.mark.parametrize("session", [".", "..", "one/two", "one\\two"])
def test_native_response_refuses_path_segments(peer, session):
    state, url = peer
    state.session = session
    with pytest.raises(NativeResponseError):
        response(url, "test-only", {}, lambda: None, seconds=0.2)
    assert state.prompts == 0 and state.streams == 0


def test_worker_response_runs_the_native_streaming_transport(peer, monkeypatch):
    from unittest.mock import MagicMock
    from server import engine

    state, url = peer
    monkeypatch.setattr(engine, "engine", lambda *args, **kwargs: (url, "test-only"))
    monkeypatch.setattr(engine, "load_config", lambda *args: {"model": "fixture/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    traces = []
    monkeypatch.setattr(engine, "record_native_trace", lambda task, messages, model: traces.append(messages))
    progress = []
    value = engine.respond(
        {
            "id": "test-task",
            "actor_id": "test-actor",
            "title": "Test",
            "prompt": "Synthetic request",
            "generation": 1,
            "_native": {"id": "test"},
        },
        "Only synthetic context",
        lambda: None,
        progress.append,
    )
    assert value == "Verified final"
    assert "Live text" in progress and traces and state.prompts == 1


def test_worker_rejects_provider_change_before_final_result(peer, monkeypatch):
    from unittest.mock import MagicMock
    from server import engine

    state, url = peer
    config = {"model": "fixture/model"}
    monkeypatch.setattr(engine, "engine", lambda *args, **kwargs: (url, "test-only"))
    monkeypatch.setattr(engine, "load_config", lambda *args: dict(config))
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(engine, "record_native_trace", lambda *args: None)

    def progress(_):
        config["model"] = "fixture/changed"

    with pytest.raises(RuntimeError, match="KI-Anbindung wurde inzwischen geändert"):
        engine.respond(
            {
                "id": "test-task",
                "actor_id": "test-actor",
                "title": "Test",
                "prompt": "Synthetic",
                "generation": 1,
                "_native": {"id": "test"},
            },
            "",
            lambda: None,
            progress,
        )
    assert state.prompts == 1


def test_worker_batches_token_bursts_and_authority_checks(peer, monkeypatch):
    from unittest.mock import MagicMock
    from server import engine

    state, url = peer
    state.burst = True
    queries = []

    def load(*args):
        queries.append(time.monotonic())
        return {"model": "fixture/model"}

    monkeypatch.setattr(engine, "engine", lambda *args, **kwargs: (url, "test-only"))
    monkeypatch.setattr(engine, "load_config", load)
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(engine, "record_native_trace", lambda *args: None)
    updates = []
    started = time.monotonic()
    answer = engine.respond(
        {
            "id": "burst",
            "actor_id": "test",
            "title": "Burst",
            "prompt": "Synthetic",
            "generation": 1,
            "_native": {"id": "test"},
        },
        "",
        lambda: None,
        updates.append,
    )
    elapsed = time.monotonic() - started
    assert answer == "Verified final" and state.prompts == 1
    assert len(queries) <= 4 * elapsed + 4
    assert len(updates) < 25, len(updates)


@pytest.mark.parametrize("bad", ["mcp", "skill"])
def test_session_fails_before_prompt_when_required_connection_is_missing(peer, bad):
    state, url = peer
    if bad == "mcp":
        state.mcp = {"lumen": {"status": "failed"}}
    else:
        state.skills = []
    with pytest.raises(NativeResponseError):
        response(url, "test-only", {}, lambda: None, native=True)
    assert state.prompts == 0 and not state.creates


@pytest.mark.parametrize("unknown", [False, True])
def test_native_session_permissions_usage_and_ephemeral_cleanup(peer, unknown):
    state, url = peer
    state.mcp["m_123456789012"] = {"status": "failed", "detail": "private-remote-secret"}
    if unknown:
        state.usage["data"]["tokens"]["input"] = True
    phases, sessions, counts = [], [], []
    value = response(url, "test-only", {"system": "Lumen", "format": {"type": "json_schema"}},
                     lambda: None, native=True, ephemeral=True, remote=("m_123456789012",),
                     capture_usage=True, phase=phases.append, on_session=sessions.append,
                     usage=lambda session, tokens: counts.append((session, tokens)))
    assert value["info"]["structured"] == {"answer": "verified"}
    assert phases == ["mcp_ready", "skills_ready", "session_ready", "model_submitted"]
    assert sessions == ["turn_1"] and len(state.creates) == 1
    assert state.aborts == 1 and state.deletes == 1
    permissions = state.creates[0]["permission"]
    assert permissions[0] == {"permission": "*", "pattern": "*", "action": "deny"}
    assert {"permission": "StructuredOutput", "pattern": "*", "action": "allow"} in permissions
    assert {"permission": "m_123456789012_*", "pattern": "*", "action": "allow"} in permissions
    assert "m_123456789012" in state.payload["system"]
    assert "private-remote-secret" not in state.payload["system"]
    assert counts == [("turn_1", None if unknown else
        {"input": 6, "output": 1, "reasoning": 0, "cache_read": 0, "cache_write": 0})]
