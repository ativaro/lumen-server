import time
import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from server import engine as e
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


def test_setup_saves_only_after_a_response_and_keeps_old_connection_on_error(monkeypatch):
    client, user = account()
    path = "/api/provider/setup"
    free = {"id": "opencode/free", "name": "Free chat", "provider": "opencode", "free": True}
    monkeypatch.setattr(e, "setup_models", lambda *args: ([free], free["id"]))
    attempted = []
    monkeypatch.setattr(e, "probe_model", lambda cfg, *args: attempted.append(dict(cfg)))
    response = client.post(path, json={"api_key": "synthetic-paid-key", "clear_key": True})
    assert response.status_code == 200
    saved = e.load_config(user["id"])
    assert saved["model"] == free["id"] and saved["verified_at"]
    assert attempted[0]["model"] == free["id"]

    def rejected(*args):
        raise httpx.ConnectError("private upstream detail")

    monkeypatch.setattr(e, "probe_model", rejected)
    response = client.post(path, json={"api_key": "synthetic-paid-key", "clear_key": True})
    assert response.status_code == 502 and "private upstream detail" not in response.text
    assert e.load_config(user["id"]) == saved
    assert client.post(path, json={"model": "paid", "api_key": "synthetic-paid-key", "clear_key": True}).status_code == 400
    other, _ = account()
    assert other.get("/api/provider").json()["configured"] is False


def test_secret_is_retained_only_for_the_same_origin_and_can_be_cleared():
    old = {"provider": "ollama", "api_key": "private-test-key", "base_url": "https://ollama.com/v1"}
    assert (
        e.provider_config(e.Provider(provider="ollama", base_url=old["base_url"]), old)["api_key"]
        == old["api_key"]
    )
    assert not e.provider_config(e.Provider(provider="ollama"), old)["api_key"]
    assert not e.provider_config(
        e.Provider(provider="ollama", base_url=old["base_url"], clear_key=True), old
    )["api_key"]
    with pytest.raises(HTTPException):
        e.provider_config(e.Provider(provider="ollama", base_url="http://127.0.0.1:8000"), old)
    assert e.provider_config(e.Provider(provider="ollama", model="chat"), {})["model"] == "ollama/chat"


def test_authenticated_model_discovery_keeps_zero_cost_models_and_handles_null(monkeypatch):
    cfg = {"provider": "opencode", "api_key": "synthetic-paid-key", "model": "", "base_url": ""}
    monkeypatch.setattr(e, "engine", lambda *args, **kwargs: ("http://engine", "test"))
    data = {
        "providers": [
            {
                "id": "opencode",
                "models": {
                    "paid": {"cost": {"input": 1, "output": 1}},
                    "free": {"cost": {"input": 0, "output": 0}},
                },
            }
        ],
        "default": None,
    }
    monkeypatch.setattr(
        e.httpx,
        "get",
        lambda *args, **kwargs: httpx.Response(
            200, json=data, request=httpx.Request("GET", "http://engine/config/providers")
        ),
    )
    rows, default = e.setup_models(cfg, "u")
    assert [row["id"] for row in rows] == ["opencode/paid", "opencode/free"] and default == ""
    data["providers"] = None
    with pytest.raises(ValueError):
        e.setup_models(cfg, "u")


def test_setup_process_does_not_terminate_the_active_engine(monkeypatch):
    cfg = {"provider": "opencode"}
    digest = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()
    terminated = []
    active = SimpleNamespace(poll=lambda: None, terminate=lambda: terminated.append("active"))
    preview = SimpleNamespace(poll=lambda: None, terminate=lambda: terminated.append("preview"))
    monkeypatch.setattr(
        e,
        "_processes",
        {
            ("u", "account", digest): (active, "http://active", "a", time.monotonic()),
            ("u", "account", "setup:" + digest): (preview, "http://preview", "b", time.monotonic()),
        },
    )
    assert e.engine("u", candidate=cfg) == ("http://preview", "b")
    assert not terminated


def test_probe_requires_a_real_text_answer_and_cleans_session(monkeypatch):
    monkeypatch.setattr(e, "engine", lambda *args, **kwargs: ("http://engine", "test"))
    real_client = httpx.Client
    rejected = [False]
    deleted = []

    def respond(request):
        if request.method == "DELETE":
            deleted.append(request.url.path)
            data = True
        elif request.url.path.endswith("/message"):
            data = [
                {
                    "info": {
                        "role": "assistant",
                        "time": {"completed": 1},
                        **({"error": {"private": "never show this"}} if rejected[0] else {}),
                    },
                    "parts": [{"type": "text", "text": "OK"}],
                }
            ]
        else:
            data = {"id": "session-test"}
        return httpx.Response(200, json=data)

    monkeypatch.setattr(
        e.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(respond), **kwargs)
    )
    cfg = {"provider": "opencode", "model": "opencode/free", "api_key": "synthetic-paid-key"}
    e.probe_model(cfg, "u")
    rejected[0] = True
    with pytest.raises(RuntimeError, match="Testanfrage abgelehnt") as error:
        e.probe_model(cfg, "u")
    assert "never show" not in str(error.value)
    assert deleted == ["/session/session-test", "/session/session-test"]


def test_provider_origin_approval_is_admin_only_separate_and_revocable(monkeypatch):
    from uuid import uuid4
    from server.db import connection
    from server import service_access as services

    client, user = account()
    target = "https://" + uuid4().hex + ".test"
    body = {"origin": target, "purpose": "provider"}
    assert client.post("/api/services/origins", json=body).status_code == 403
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    monkeypatch.setattr(services, "resolve", lambda parsed: "192.168.1.10")
    assert client.post("/api/services/origins", json=body).status_code == 200
    cfg = e.provider_config(
        e.Provider(provider="custom", base_url=target + "/v1", api_key="synthetic-provider-token"), {}
    )
    assert cfg["base_url"] == target + "/v1" and e.provider_origin_allowed(cfg["base_url"])
    assert target not in services.allowed_origins()
    assert target in services.allowed_origins("provider")
    assert client.request("DELETE", "/api/services/origins", json=body).status_code == 200
    assert not e.provider_origin_allowed(cfg["base_url"])
    with pytest.raises(RuntimeError, match="nicht mehr"):
        e.engine(user["id"], candidate=cfg)
    assert client.post("/api/services/origins", json={**body, "purpose": "unknown"}).status_code == 422


def test_model_preview_uses_draft_credentials_without_saving_or_inference(monkeypatch):
    client, user = account()
    original = {"provider": "ollama", "base_url": "https://ollama.com/v1", "api_key": "synthetic-private", "model": "ollama/old"}
    e.store_provider(user["id"], original)
    path = "/api/provider/models"
    rows = [{"id": "ollama/new", "name": "New", "provider": "ollama", "free": False}]
    seen = []
    stopped = []
    active = SimpleNamespace(terminate=lambda: stopped.append("active"))
    preview = SimpleNamespace(terminate=lambda: stopped.append("preview"), wait=lambda timeout=None: 0)
    prefix = (str(user["id"]), "account")
    monkeypatch.setattr(e, "_processes", {(*prefix, "active"): (active, "", "", 0), (*prefix, "setup:test"): (preview, "", "", 0)})
    def discover(cfg, *args):
        seen.append(cfg)
        return rows, ""
    monkeypatch.setattr(e, "setup_models", discover)
    monkeypatch.setattr(e, "probe_model", lambda *args: pytest.fail("Listing models must not run inference"))
    response = client.post(path, json={"provider": "ollama", "base_url": original["base_url"]})
    assert response.status_code == 200 and response.json() == rows
    assert seen[-1]["api_key"] == "synthetic-private"
    assert "synthetic-private" not in response.text
    assert e.load_config(user["id"]) == original and stopped == ["preview"]
    assert not e._setup_users
    other, _ = account()
    assert other.get("/api/provider").json()["configured"] is False
    assert client.post(path, json={"provider": "custom", "base_url": "https://unapproved.invalid/v1"}).status_code == 400
    def rejected(*args):
        raise httpx.ConnectError("synthetic-private")
    monkeypatch.setattr(e, "setup_models", rejected)
    response = client.post(path, json={"provider": "ollama", "base_url": original["base_url"]})
    assert response.status_code == 502 and "synthetic-private" not in response.text
    assert e.load_config(user["id"]) == original and not e._setup_users
