"""Structured API results may use text/plain without becoming unrestricted text."""

import json

import pytest

from server import vault_http

ORIGIN = "https://structured-fixture.example"


def execute(monkeypatch, payload, content_type="text/plain; charset=utf-8", steps=None):
    monkeypatch.setattr(vault_http.service_access, "allowed_origins", lambda: {ORIGIN})
    monkeypatch.setattr(vault_http.service_access, "resolve", lambda _: "192.0.2.1")
    calls = []

    def send(*args, **kwargs):
        calls.append(args[2])
        return 200, {"content-type": content_type}, payload

    monkeypatch.setattr(vault_http.service_access, "https_request", send)
    plan = dict(kind="http", requests=steps or [dict(method="GET", path="/inventory")])
    result = vault_http.send_plan(
        dict(origin=ORIGIN, username="synthetic-user", password="synthetic-password"),
        plan, lambda: None,
    )
    return result, calls


@pytest.mark.parametrize("content_type", ["text/plain", "Text/Plain; charset=utf-8", "application/json"])
def test_json_inventory_is_readable_with_a_plain_text_content_type(monkeypatch, content_type):
    data = {"devices": [{"id": "fixture-42", "enabled": True}], "ready": True}
    result, calls = execute(monkeypatch, json.dumps(data).encode(), content_type, [dict(
        method="GET", path="/inventory", expect={"pointer": "/ready", "equals": True}
    )])
    assert calls == ["/inventory"]
    assert "error" not in result
    assert result["steps"][0]["data"] == data
    assert result["steps"][0]["expectation_met"] is True


def test_json_rpc_error_in_plain_text_stops_the_next_request(monkeypatch):
    body = b'{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"fixture"}}'
    result, calls = execute(monkeypatch, body, steps=[
        dict(method="GET", path="/inventory"), dict(method="POST", path="/change", body={})
    ])
    assert calls == ["/inventory"]
    assert result["error"] == "rpc_error"
    assert result["steps"][0]["protocol_error"] is True


@pytest.mark.parametrize("payload,content_type", [
    (b"ordinary unstructured text", "text/plain"),
    (b'<html><script>fixture()</script></html>', "text/html"),
    (b'{"ready":true}', "text/html"),
])
def test_unstructured_or_html_result_is_not_opened_as_content(monkeypatch, payload, content_type):
    result, calls = execute(monkeypatch, payload, content_type)
    assert calls == ["/inventory"]
    assert result["error"] == "plan_stopped"
    assert result["steps"] == []
    assert payload.decode() not in json.dumps(result)


@pytest.mark.parametrize("payload", [
    b'{"value":"synthetic-password"}',
    b'{"access_token":"previously-unknown-fixture-secret"}',
])
def test_plain_json_keeps_known_and_structured_secrets_withheld(monkeypatch, payload):
    result, calls = execute(monkeypatch, payload)
    assert calls == ["/inventory"]
    assert result["steps"][0]["response_withheld"] is True
    assert "data" not in result["steps"][0]
    assert "previously-unknown-fixture-secret" not in json.dumps(result)
    assert "synthetic-password" not in json.dumps(result)


def test_cookie_login_plain_success_stays_withheld_without_new_parser_requirement(monkeypatch):
    result, calls = execute(monkeypatch, b"OK", steps=[dict(
        method="POST", path="/login", body={"password": {"$vault": "password"}}
    )])
    assert calls == ["/login"]
    assert "error" not in result
    assert result["steps"][0]["response_withheld"] is True
    assert "data" not in result["steps"][0]
