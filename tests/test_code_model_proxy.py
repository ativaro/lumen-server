"""Native model capability over verified synthetic TLS, without provider credentials in OpenCode."""

import json

import httpx
import pytest

from test_rust_mcp_watch import peer as peer
from server import native_tools, remote_mcp


@pytest.fixture
def model(peer, monkeypatch):
    monkeypatch.setattr(remote_mcp, "configuration", lambda task: dict(entries={}, refs=[], ports=[]))
    peer["model_proxy"] = True
    return peer


def test_provider_key_stays_in_native_proxy_and_cookie_is_not_forwarded(model):
    with native_tools.binding(
        {}, lambda: None, provider=dict(base_url=model["origin"] + "/v1", api_key="server-only-key")
    ) as native:
        url = (
            native["url"].removesuffix("/mcp") + "/model/chat/completions?api-version=test&key=runtime-token"
        )
        reply = httpx.post(
            url, headers={"Authorization": "Bearer " + native["token"], "cookie": "private-cookie"}, json={}
        )
        assert reply.status_code == 200 and reply.json()["result"] == "model-result"
    observed = model["model_requests"]
    assert len(observed) == 1 and observed[0]["path"] == "/v1/chat/completions?api-version=test"
    headers = {k.lower(): v for k, v in observed[0]["headers"].items()}
    assert headers["authorization"] == "Bearer server-only-key"
    assert "cookie" not in headers and native["token"] not in str(observed)


@pytest.mark.parametrize("status", [302, 401])
def test_native_proxy_does_not_redirect_or_expose_error_credentials(model, status):
    model.update(model_status=status, model_echo="server-only-key")
    with native_tools.binding(
        {}, lambda: None, provider=dict(base_url=model["origin"], api_key="server-only-key")
    ) as native:
        reply = httpx.post(
            native["url"].removesuffix("/mcp") + "/model/responses",
            headers={"Authorization": "Bearer " + native["token"]},
            json={},
        )
        assert reply.status_code == status
        assert "server-only-key" not in reply.text and "[redacted]" in reply.text
        assert len(model["model_requests"]) == 1


@pytest.mark.parametrize(
    "path,method", [("/model/files", "POST"), ("/model/responses", "DELETE"), ("/model/../keys", "POST")]
)
def test_native_capability_cannot_manage_provider_account(model, path, method):
    with native_tools.binding(
        {}, lambda: None, provider=dict(base_url=model["origin"], api_key="server-only-key")
    ) as native:
        reply = httpx.request(
            method,
            native["url"].removesuffix("/mcp") + path,
            headers={"Authorization": "Bearer " + native["token"]},
            json={},
        )
        assert reply.status_code in (400, 403)
    assert not model.get("model_requests")


def test_native_provider_capability_authenticates_sdk_header_variants(model):
    with native_tools.binding(
        {}, lambda: None, provider=dict(base_url=model["origin"], api_key="server-only-key")
    ) as native:
        url = native["url"].removesuffix("/mcp") + "/model/messages"
        for name in ("Authorization", "x-api-key", "api-key", "x-goog-api-key"):
            value = "Bearer " + native["token"] if name == "Authorization" else native["token"]
            assert httpx.post(url, headers={name: value}, json={}).status_code == 200
        assert httpx.post(url, headers={"x-api-key": "wrong"}, json={}).status_code == 401
    assert len(model["model_requests"]) == 4
    assert all("server-only-key" not in json.dumps(row["body"].decode()) for row in model["model_requests"])
