"""Ordinary OpenCode remote MCP configuration, without external services or inference."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest

from server import engine, native_tools

ALIAS = "m_" + "a" * 12
REMOTE = {ALIAS: dict(type="remote", url="https://fixture.invalid/mcp", headers={"Authorization": "Bearer synthetic-only"}, enabled=True, oauth=False)}
SKILLS = ["lumen-memory", "lumen-audio", "lumen-service-access", "lumen-documents", "lumen-project-tasks", "lumen-inbox", "lumen-browser"]


@pytest.fixture
def process(monkeypatch, tmp_path, engine_sdk):
    binary = tmp_path / "synthetic-opencode"
    binary.touch()
    children = []
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    monkeypatch.setenv("LUMEN_OPENCODE_BIN", str(binary))
    monkeypatch.setenv("LUMEN_DATABASE_URL", "synthetic-must-not-reach-engine")
    monkeypatch.setattr(engine, "_processes", {})
    monkeypatch.setattr(engine, "load_config", lambda _: dict(model="fixture/model"))

    def spawn(command, **kwargs):
        children.append((command, kwargs))
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(engine.subprocess, "Popen", spawn)
    monkeypatch.setattr(engine.httpx, "get", lambda *a, **kw: httpx.Response(200))
    return children


def descriptor(**extra):
    return dict(id=str(uuid4()), url="http://127.0.0.1:19284/mcp", token="synthetic-native", port=19284, **extra)


def test_ordinary_engine_uses_exact_remote_entries_and_alias_grants(process):
    native = descriptor(remote_mcp=REMOTE, remote_ports=[8123, 9443])
    engine.engine("synthetic", native=native)
    command, options = process[0]
    config = json.loads(options["env"]["OPENCODE_CONFIG_CONTENT"])
    assert config["mcp"][ALIAS] == REMOTE[ALIAS]
    assert config["mcp"]["lumen"]["url"] == native["url"]
    assert config["permission"]["*"] == "deny" and config["permission"][ALIAS + "_*"] == "allow"
    assert not {"bash", "read", "write", "edit", "webfetch", "*_*"} & set(config["permission"])
    assert command[-2:] == [str(native["port"]), "[8123, 9443]"]
    assert "LUMEN_DATABASE_URL" not in options["env"]
    assert config["permission"]["skill"] == {"*": "deny", **dict.fromkeys(SKILLS, "allow")}
    assert "Call skill with name lumen-memory" not in config["agent"]["lumen-native"]["prompt"]


def test_engine_defaults_and_learning_do_not_get_external_mcp(process):
    engine.engine("ordinary", native=descriptor())
    engine.engine("learning", native=descriptor(learning=True, remote_mcp=REMOTE, remote_ports=[8123]))
    for command, options in process:
        config = json.loads(options["env"]["OPENCODE_CONFIG_CONTENT"])
        assert set(config["mcp"]) == {"lumen"}
        assert ALIAS + "_*" not in config["permission"] and command[-1] == "19284"
    config = json.loads(process[-1][1]["env"]["OPENCODE_CONFIG_CONTENT"])
    assert config["permission"]["skill"] == {"*": "deny", "lumen-memory-learning": "allow"}


@pytest.fixture
def response(monkeypatch):
    from server import persona

    state = SimpleNamespace(calls=[], revoked=False, revoke_on=None, status={"lumen": {"status": "connected"}, ALIAS: {"status": "connected"}})
    monkeypatch.setattr(engine, "engine", lambda *a, **kw: ("http://engine", "synthetic"))
    monkeypatch.setattr(engine, "load_config", lambda _: {"model": "fixture/model"})
    monkeypatch.setattr(engine, "connection", MagicMock())
    monkeypatch.setattr(engine, "record_native_trace", lambda *a: None)
    monkeypatch.setattr(persona, "load", lambda *a: persona.DEFAULT)
    client = httpx.Client

    def handle(request):
        state.calls.append(request)
        if request.url.path == state.revoke_on:
            state.revoked = True
        if request.url.path == "/mcp":
            return httpx.Response(200, json=state.status)
        if request.url.path == "/skill":
            return httpx.Response(200, json=[{"name": n} for n in [*SKILLS, "lumen-memory-learning"]])
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "synthetic-session"})
        if request.url.path.endswith("/message"):
            return httpx.Response(200, json=[dict(info=dict(role="assistant", finish="stop", time=dict(completed=1)), parts=[dict(type="text", text="Verified synthetic result")])])
        if request.url.path == "/session/status":
            return httpx.Response(200, json={"synthetic-session": {"type": "idle"}})
        return httpx.Response(200, json=True)

    monkeypatch.setattr(engine.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    return state


def task(native, **extra):
    return dict(id="synthetic-task", actor_id="synthetic-user", title="Synthetic task", prompt="Use the configured capability", _native=native, **extra)


def test_session_grants_exact_remote_alias_and_loads_relevant_skills_on_demand(response):
    result = engine.respond(task(descriptor(remote_mcp=REMOTE)), "", lambda: None)
    assert result == "Verified synthetic result"
    session = next(json.loads(r.content) for r in response.calls if r.url.path == "/session")
    assert session["permission"][0] == dict(permission="*", pattern="*", action="deny")
    assert dict(permission=ALIAS + "_*", pattern="*", action="allow") in session["permission"]
    assert {p["pattern"] for p in session["permission"] if p["permission"] == "skill"} == set(SKILLS)
    payload = next(json.loads(r.content) for r in response.calls if r.url.path.endswith("/prompt_async"))
    assert "Load the lumen-memory skill" not in payload["system"]
    assert "Unavailable remote MCP connections:" not in payload["system"]
    assert "synthetic-only" not in json.dumps(payload)


@pytest.mark.parametrize("status", ["failed", "disabled", "needs_auth", "needs_client_registration", None,
                                     "https://fixture.invalid/private=synthetic-only", {"private": "synthetic-only"}])
def test_unavailable_remote_mcp_preserves_chat_and_other_tools_without_secret_status(response, status):
    available = "m_" + "b" * 12
    remote = {**REMOTE, available: REMOTE[ALIAS]}
    response.status[ALIAS] = {"status": status, "error": "https://fixture.invalid/mcp?private=synthetic-only"}
    response.status[available] = {"status": "connected"}
    result = engine.respond(task(descriptor(remote_mcp=remote)), "", lambda: None)
    assert result == "Verified synthetic result"
    session = next(json.loads(r.content) for r in response.calls if r.url.path == "/session")
    assert dict(permission=available + "_*", pattern="*", action="allow") in session["permission"]
    payload = next(json.loads(r.content) for r in response.calls if r.url.path.endswith("/prompt_async"))
    warning = payload["system"].split("Unavailable remote MCP connections:", 1)[1]
    safe = status if isinstance(status, str) and status in {"failed", "disabled", "needs_auth", "needs_client_registration"} else "unavailable"
    assert json.dumps({ALIAS: safe}) in warning and available not in warning
    assert "synthetic-only" not in json.dumps(payload) and "fixture.invalid" not in json.dumps(payload)


@pytest.mark.parametrize("status", ["failed", "disabled", "needs_auth", None])
def test_internal_lumen_mcp_remains_mandatory(response, status):
    response.status["lumen"] = {"status": status, "error": "synthetic-only"}
    with pytest.raises(RuntimeError, match="native Werkzeugverbindung") as failure:
        engine.respond(task(descriptor(remote_mcp=REMOTE)), "", lambda: None)
    assert "synthetic-only" not in str(failure.value)
    assert not any(r.url.path in ("/session", "/session/synthetic-session/prompt_async") for r in response.calls)


def test_learning_session_ignores_external_descriptor_and_unavailable_status(response):
    response.status[ALIAS] = {"status": "failed"}
    engine.respond(task(descriptor(learning=True, remote_mcp=REMOTE), _memory_learning=True), "", lambda: None)
    session = next(json.loads(r.content) for r in response.calls if r.url.path == "/session")
    assert {p["pattern"] for p in session["permission"] if p["permission"] == "skill"} == {"lumen-memory-learning"}
    assert not any(p["permission"] == ALIAS + "_*" for p in session["permission"])
    payload = next(json.loads(r.content) for r in response.calls if r.url.path.endswith("/prompt_async"))
    assert ALIAS not in payload["system"]


@pytest.mark.parametrize("boundary", ["/session/synthetic-session/message", "/session/status"])
def test_revocation_during_blocking_result_read_aborts_without_final_acceptance(response, monkeypatch, boundary):
    response.revoke_on = boundary
    traces, progress = [], []
    monkeypatch.setattr(engine, "record_native_trace", lambda *a: traces.append(a))

    def check():
        if response.revoked:
            raise RuntimeError("Synthetic connection revoked")

    with pytest.raises(RuntimeError, match="connection revoked"):
        engine.respond(task(descriptor(remote_mcp=REMOTE)), "", check, progress.append)
    assert response.calls[-1].url.path == "/session/synthetic-session/abort"
    if boundary.endswith("/message"):
        assert traces == [] and progress == []


def test_binding_rechecks_remote_snapshot_and_learning_never_loads_it(monkeypatch):
    import server
    import sys

    calls = []
    revoked = False
    refs = [dict(id=str(uuid4()), revision=1, origin="https://fixture.invalid")]

    def check(task, snapshot):
        calls.append((task["id"], snapshot))
        if revoked:
            raise RuntimeError("Synthetic MCP connection revoked")

    remote = SimpleNamespace(configuration=lambda _: dict(entries=REMOTE, refs=refs, ports=[8123]), check=check)
    monkeypatch.setitem(sys.modules, "server.remote_mcp", remote)
    monkeypatch.setattr(server, "remote_mcp", remote, raising=False)
    with native_tools.binding(dict(id="bound-task"), lambda: None) as native:
        assert native["remote_mcp"] == REMOTE and native["remote_ports"] == [8123]
        native["check"]()
        assert calls and calls[-1] == ("bound-task", refs)
        revoked = True
        with pytest.raises(RuntimeError, match="revoked"):
            native["check"]()
    remote.configuration = lambda _: pytest.fail("Learning must not load remote credentials")
    with native_tools.binding({}, lambda: None, learning=object()) as native:
        assert native["remote_mcp"] == {} and native["remote_ports"] == []

