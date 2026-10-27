import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from server import web_search, web_reader, engine, assistant_tools


def response(text="Title: Source\nURL: https://example.test/source\nText: Public evidence"):
    return dict(jsonrpc="2.0", id=1, result=dict(content=[dict(type="text", text=text)]))


@pytest.mark.parametrize("provider", ["opencode", "anthropic", "openai", "google", "openrouter", "ollama", "custom", ""])
@pytest.mark.parametrize("media", ["application/json", "text/event-stream"])
def test_search_is_independent_of_model_and_sends_no_account_credentials(monkeypatch, provider, media):
    # Any provider-config read would couple search to the selected model again.
    monkeypatch.setattr(engine, "load_config", lambda *a: pytest.fail("Search must not read model credentials"))
    calls = []

    def request(parsed, method, path, body, headers, **kw):
        calls.append(json.loads(body))
        assert parsed.geturl() == "https://mcp.exa.ai/mcp" and method == "POST" and path == "/mcp"
        assert set(headers) == {"Accept", "Content-Type"}
        assert kw == dict(limit=256000, resolve_address=web_reader.public_address)
        payload = json.dumps(response("Public evidence " + "a" * 12000))
        if media == "text/event-stream":
            payload = ': keepalive\r\n\r\nevent: message\r\ndata: ' + payload + '\r\n\r\n'
        return 200, {"content-type": media}, payload.encode()

    monkeypatch.setattr(web_search, "https_request", request, raising=False)
    monkeypatch.setattr("httpx.stream", lambda *a, **kw: pytest.fail("No model-provider request"))
    result = web_search.search(dict(id=uuid4(), provider=provider, api_key="account-secret"), "public synthetic topic", 3)
    assert calls == [dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="web_search_exa", arguments=dict(
        query="public synthetic topic", numResults=3, type="auto", livecrawl="fallback", contextMaxCharacters=10000)))]
    assert result["untrusted"] and result["provider"] == "exa" and len(result["text"]) == 10000
    assert "account-secret" not in json.dumps(calls) + json.dumps(result)


@pytest.mark.parametrize("payload,media", [
    (b"not JSON", "application/json"),
    (b"[]", "application/json"),
    (json.dumps(dict(response(), id=2)).encode(), "application/json"),
    (json.dumps(dict(response(), error=dict(message="upstream secret"))).encode(), "application/json"),
    (json.dumps(dict(response(), result=dict(isError=True, content=[dict(type="text", text="upstream secret")]))).encode(), "application/json"),
    (json.dumps(dict(response(), result=dict(content=[]))).encode(), "application/json"),
    (json.dumps(dict(response(), result=dict(content=[dict(type="text", text=123)]))).encode(), "application/json"),
    (b"<html>proxy error upstream secret</html>", "text/html"),
    (b"data: {}\n\n", "text/event-stream"),
])
def test_malformed_or_failed_search_never_becomes_success_or_leaks_upstream_errors(monkeypatch, payload, media):
    monkeypatch.setattr(web_search, "https_request", lambda *a, **kw: (200, {"content-type": media}, payload), raising=False)
    with pytest.raises(HTTPException) as error:
        web_search.search({}, "topic")
    assert error.value.status_code == 502 and "upstream secret" not in error.value.detail


@pytest.mark.parametrize("status", [302, 401, 429, 503])
def test_search_outages_are_explicit_and_do_not_change_the_model(monkeypatch, status):
    monkeypatch.setattr(web_search, "https_request", lambda *a, **kw: (status, {}, b"upstream secret"), raising=False)
    with pytest.raises(HTTPException) as error:
        web_search.search({}, "topic")
    assert error.value.status_code == 502
    assert "Ollama" not in error.value.detail and "upstream secret" not in error.value.detail


@pytest.mark.parametrize("failure", [OSError("network secret"), ValueError("size or redirect secret")])
def test_bounded_transport_failures_are_reported_without_details(monkeypatch, failure):
    def fail(*a, **kw):
        raise failure
    monkeypatch.setattr(web_search, "https_request", fail, raising=False)
    with pytest.raises(HTTPException) as error:
        web_search.search({}, "topic")
    assert error.value.status_code == 502 and "secret" not in error.value.detail


def test_public_search_schema_and_description_are_provider_independent():
    tool = assistant_tools.TOOLS["lumen_web_search"]
    assert "ollama" not in tool["fn"].__doc__.lower()
    for arguments in [dict(query="topic", max_results=50), dict(query="topic", actor_id=str(uuid4())),
                      dict(query="topic", headers={"Authorization": "secret"})]:
        with pytest.raises(ValueError):
            tool["model"](**arguments)
