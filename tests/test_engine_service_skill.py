"""The normal skill path teaches service discovery without widening tool authority."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from server import engine


SKILLS = Path(engine.__file__).with_name("skills")
NORMAL_SKILLS = {"lumen-memory", "lumen-audio", "lumen-services"}


@pytest.mark.parametrize("learning", [False, True])
def test_private_engine_installs_and_allows_only_its_expected_skills(monkeypatch, tmp_path, learning):
    binary = tmp_path / "synthetic-engine"
    binary.touch()
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(binary))
    monkeypatch.setattr(engine, "load_config", lambda *_: {})
    monkeypatch.setattr(engine, "_processes", {})
    captured = {}

    def spawn(command, **kwargs):
        captured.update(root=Path(command[2]), config=json.loads(kwargs["env"]["OPENCODE_CONFIG_CONTENT"]))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(engine.subprocess, "Popen", spawn)
    monkeypatch.setattr(engine.httpx, "get", lambda *a, **kw: httpx.Response(200))
    engine.engine("synthetic", native={"id": "synthetic", "port": 12345,
                                      "url": "http://127.0.0.1:12345", "token": "synthetic", "learning": learning})
    expected = {"lumen-memory-learning"} if learning else NORMAL_SKILLS
    actual = captured["root"] / "config/opencode/skills"
    assert {p.name for p in actual.iterdir()} == expected
    assert captured["config"]["permission"] == {
        "*": "deny", "skill": {"*": "deny", **dict.fromkeys(expected, "allow")}, "lumen_*": "allow"
    }
    if not learning:
        for name in expected:
            assert (actual / name / "SKILL.md").read_bytes() == (SKILLS / name / "SKILL.md").read_bytes()
        assert "lumen-services" in captured["config"]["agent"]["lumen-native"]["prompt"]
    else:
        assert "lumen-services" not in captured["config"]["agent"]["lumen-native"]["prompt"]
    assert captured["config"]["agent"]["lumen-native"]["description"] == (
        "Lumen native memory assistant" if learning else "Lumen native application assistant"
    )


@pytest.fixture
def conversation(monkeypatch):
    monkeypatch.setattr(engine, "engine", lambda *a, **kw: ("http://engine", "synthetic"))
    monkeypatch.setattr(engine, "load_config", lambda *_: {"model": "test/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(engine, "record_native_trace", lambda *a: None)
    state = SimpleNamespace(skills=NORMAL_SKILLS.copy(), sessions=[], payloads=[], submitted=False)
    client_type, async_type = httpx.Client, httpx.AsyncClient

    def handle(request):
        if request.url.path == "/mcp":
            return httpx.Response(200, json={"lumen": {"status": "connected"}})
        if request.url.path == "/skill":
            return httpx.Response(200, json=[{"name": name} for name in state.skills])
        if request.url.path == "/session":
            state.sessions.append(json.loads(request.content))
            return httpx.Response(200, json={"id": "synthetic"})
        if request.url.path.endswith("/prompt_async"):
            state.payloads.append(json.loads(request.content));state.submitted = True
            return httpx.Response(204)
        if request.url.path == "/session/status":
            return httpx.Response(200, json={})
        if request.url.path.endswith("/abort") or request.method == "DELETE":
            return httpx.Response(200, json=True)
        message = {"info": {"role": "assistant", "finish": "stop", "time": {"completed": 1}},
                   "parts": [{"type": "text", "text": "Synthetic result"}]}
        if request.method == "POST":
            state.payloads.append(json.loads(request.content));state.submitted = True
            message["info"]["structured"] = {"action": "answer", "text": "Synthetic result"}
            return httpx.Response(200, json=message)
        return httpx.Response(200, json=[message])

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(engine.httpx, "Client", lambda **kw: client_type(transport=transport, **kw))
    monkeypatch.setattr(engine.httpx, "AsyncClient", lambda **kw: async_type(transport=transport, **kw))
    return state


def task(**extra):
    return dict(id="synthetic", actor_id="synthetic", title="Synthetic", prompt="Read the selected service inventory", **extra)


def test_normal_native_session_keeps_all_three_skills_and_default_deny(conversation):
    assert engine.respond(task(_native={"id": "synthetic"}), "", lambda: None) == "Synthetic result"
    assert conversation.sessions[0]["permission"] == [
        {"permission": "*", "pattern": "*", "action": "deny"},
        *[{"permission": "skill", "pattern": name, "action": "allow"}
          for name in ("lumen-memory", "lumen-audio", "lumen-services")],
        {"permission": "lumen_*", "pattern": "*", "action": "allow"},
    ]
    assert "lumen-services" in conversation.payloads[0]["system"]


def test_missing_service_skill_stops_before_submitting_private_context(conversation):
    conversation.skills.remove("lumen-services")
    with pytest.raises(RuntimeError, match="Skill"):
        engine.respond(task(_native={"id": "synthetic"}), "Private context", lambda: None)
    assert not conversation.sessions and not conversation.submitted


def test_structured_service_decision_gets_same_strategy_without_external_tool_permissions(conversation):
    result = engine.respond(task(_service_protocol="Use only the supplied authorized operations."), "", lambda: None)
    assert json.loads(result)["text"] == "Synthetic result"
    strategy = (SKILLS / "lumen-services/SKILL.md").read_text().split("\n---\n", 1)[1].strip()
    assert strategy in conversation.payloads[0]["system"]
    assert conversation.sessions[0]["permission"] == [
        {"permission": "*", "pattern": "*", "action": "deny"},
        {"permission": "StructuredOutput", "pattern": "*", "action": "allow"},
    ]


def test_unrelated_structured_task_does_not_receive_service_strategy(conversation):
    schema = {"type": "object", "properties": {"action": {"type": "string"}}}
    engine.respond(task(_structured_schema=schema), "", lambda: None)
    assert "# Lumen services" not in conversation.payloads[0]["system"]
