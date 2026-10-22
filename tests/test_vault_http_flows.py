"""Synthetic, service-independent HTTP authentication flows and trust boundaries."""

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from urllib.parse import parse_qs, quote_plus

import pytest
from pydantic import ValidationError

from server import vault_http

USERNAME = "synthetic-user-42"
PASSWORD = "synthetic-password+ä-123"
ORIGIN = "https://flow-fixture.example"


def config(origin=ORIGIN):
    return dict(origin=origin, username=USERNAME, password=PASSWORD, allow_plaintext=origin.startswith("http:"))


def execute(monkeypatch, steps, replies):
    monkeypatch.setattr(vault_http.service_access, "allowed_origins", lambda: {ORIGIN})
    monkeypatch.setattr(vault_http.service_access, "resolve", lambda _: "192.0.2.1")
    calls = []

    def send(parsed, method, path, data, headers, **kwargs):
        calls.append((parsed, method, path, data, headers))
        reply = replies[len(calls) - 1]
        return 200, {"content-type": "application/json"}, json.dumps(reply).encode()

    monkeypatch.setattr(vault_http.service_access, "https_request", send)
    result = vault_http.send_plan(config(), {"kind": "http", "requests": steps}, lambda: None)
    return result, calls


def test_oauth_style_flow_over_real_http_keeps_captures_inside_connector(monkeypatch):
    flow_id, code, token = "flow-ä-42", "code+with&spaces/ä", "access-private-123456"
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value, cookie=False):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if cookie:
                self.send_header("Set-Cookie", "session=private-cookie-12345; Path=/; HttpOnly")
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            if self.path == "/auth/start":
                assert json.loads(data) == {"client": "https://client.example/"}
                self.reply({"id": flow_id, "type": "form"}, cookie=True)
            elif self.path == "/auth/steps/flow-%C3%A4-42":
                assert "session=private-cookie-12345" in self.headers["Cookie"]
                assert self.headers["Content-Type"] == "application/json"
                assert json.loads(data) == {"user": USERNAME, "password": PASSWORD}
                self.reply({"type": "complete", "result": code})
            elif self.path == "/token":
                assert self.headers["Content-Type"] == "application/x-www-form-urlencoded"
                assert parse_qs(data.decode(), strict_parsing=True) == {
                    "grant_type": ["authorization_code"], "code": [code], "client": ["https://client.example/"]
                }
                self.reply({"access_token": token})
            else:
                raise AssertionError("Unexpected request")

        def do_GET(self):
            received.append(self.path)
            assert self.headers["Authorization"] == "Bearer " + token
            self.reply({"authenticated": True, "state": "ready"} if self.path == "/protected" else {
                "opaque": base64.b64encode(code.encode()).decode()
            })

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    origin = f"http://flow-fixture.example:{httpd.server_port}"
    monkeypatch.setattr(vault_http.service_access, "allowed_origins", lambda: {origin})
    monkeypatch.setattr(vault_http.service_access, "resolve", lambda _: "127.0.0.1")
    plan = {"kind": "http", "requests": [
        dict(method="POST", path="/auth/start", body={"client": "https://client.example/"},
             capture_values={"flow": "/id"}, expect={"pointer": "/type", "equals": "form"}),
        dict(method="POST", path="/auth/steps/{flow}", body={
            "user": {"$vault": "username"}, "password": {"$vault": "password"}
        }, capture_values={"code": "/result"}, expect={"pointer": "/type", "equals": "complete"}),
        dict(method="POST", path="/token", encoding="form_urlencoded", body={
            "grant_type": "authorization_code", "code": {"$response": "code"},
            "client": "https://client.example/"
        }, capture_token="/access_token"),
        dict(method="GET", path="/protected", expect={"pointer": "/authenticated", "equals": True}),
        dict(method="GET", path="/reflection"),
    ]}
    try:
        result = vault_http.send_plan(config(origin), plan, lambda: None)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
    assert result.get("error") is None, result
    assert len(received) == 5
    assert all(step["response_withheld"] for step in result["steps"][:3])
    assert result["steps"][3]["data"] == {"authenticated": True, "state": "ready"}
    assert result["steps"][4]["response_withheld"]
    assert all(value not in json.dumps(result, ensure_ascii=False) for value in (USERNAME, PASSWORD, flow_id, code, token))


@pytest.mark.parametrize("steps", [
    [dict(method="POST", path="/", body={"value": {"$response": "missing"}})],
    [dict(method="GET", path="/{future}"), dict(method="GET", path="/", capture_values={"future": "/id"})],
    [dict(method="POST", path="/", body={"v": {"$response": "self"}}, capture_values={"self": "/id"})],
    [dict(method="GET", path="/", capture_values={"x": "/id"})] * 2,
    [dict(method="GET", path="/", capture_values={"x": "bad"})],
    [dict(method="GET", path="/", capture_values={"bad-name": "/id"})],
    [dict(method="POST", path="/", body={"v": {"$response": "x", "extra": 1}})],
    [dict(method="POST", path="/", body={"v": {"$response": 12}})],
    [dict(method="GET", path="/prefix-{x}")],
    [dict(method="GET", path="/{x}/?query={x}")],
    [dict(method="GET", path="/{x")],
    [dict(method="GET", path="https://elsewhere.example/")],
    [dict(method="GET", path="//elsewhere.example/")],
    [dict(method="POST", path="/", encoding="xml", body={})],
    [dict(method="POST", path="/", encoding="form_urlencoded", body=["value"])],
    [dict(method="POST", path="/", encoding="form_urlencoded", body={"nested": {"x": 1}})],
    [dict(method="POST", path="/", encoding="form_urlencoded", body={"nested": [1]})],
    [dict(method="POST", path="/", encoding="form_urlencoded", body={"$vault": "password"})],
    [dict(method="GET", path="/", capture_values={"data": "/id"}),
     dict(method="POST", path="/", encoding="form_urlencoded", body={"$response": "data"})],
    [dict(method="GET", path="/", capture_values={f"x{i}": "/id" for i in range(17)})],
    [dict(method="GET", path="/", capture_values={f"x{s}_{i}": "/id" for i in range(16)}) for s in range(3)],
])
def test_invalid_bindings_templates_encodings_and_counts_rejected_before_execution(steps):
    with pytest.raises((ValidationError, ValueError)):
        vault_http.Plan(requests=steps)


@pytest.mark.parametrize("value", [
    "../escape", "..", ".", "a/b", "a\\b", "a?x=1", "a#x", "//elsewhere.example", "https://elsewhere.example/x",
    "%2f", "%252f", "x y", "\r\nHost: elsewhere.example", "", USERNAME, PASSWORD,
    base64.b64encode(PASSWORD.encode()).decode(), "x" * 500,
    base64.urlsafe_b64encode(PASSWORD.encode()).decode().rstrip("="),
], ids=lambda value: repr(value)[:50])
def test_captured_path_segment_cannot_change_target_path_or_carry_credentials(monkeypatch, value):
    steps = [dict(method="GET", path="/start", capture_values={"part": "/id"}),
             dict(method="GET", path="/fixed/{part}")]
    result, calls = execute(monkeypatch, steps, [{"id": value}, {"never": True}])
    assert len(calls) == 1 and result["error"] == "plan_stopped"
    assert result["steps"][0]["response_withheld"] and "data" not in result["steps"][0]
    assert value not in json.dumps(result) if value else True


@pytest.mark.parametrize("value", [{"nested": 1}, [1], "x" * 4097, "ä" * 2049, float("nan"), float("inf")],
                         ids=lambda value: repr(value)[:50])
def test_invalid_or_oversized_capture_stops_and_never_returns_payload(monkeypatch, value):
    steps = [dict(method="GET", path="/start", capture_values={"value": "/id"}), dict(method="GET", path="/never")]
    result, calls = execute(monkeypatch, steps, [{"id": value}, {}])
    assert len(calls) == 1 and result["error"] == "plan_stopped"
    assert result["steps"][0]["response_withheld"] and "data" not in result["steps"][0]


def test_missing_capture_is_not_null_and_bound_null_remains_a_json_scalar(monkeypatch):
    steps = [dict(method="GET", path="/start", capture_values={"value": "/id"}),
             dict(method="POST", path="/next", body={"value": {"$response": "value"}})]
    result, calls = execute(monkeypatch, steps, [{}, {}])
    assert len(calls) == 1 and result["error"] == "plan_stopped"
    result, calls = execute(monkeypatch, steps, [{"id": None}, {"public": "response"}])
    assert result.get("error") is None and json.loads(calls[1][3]) == {"value": None}
    assert all(step["response_withheld"] for step in result["steps"])


@pytest.mark.parametrize("value", [True, False, 123, 1.25, "scalar"])
def test_typed_response_scalar_body_binding_and_tainted_output(monkeypatch, value):
    steps = [dict(method="GET", path="/start", capture_values={"value": "/nested/0"}),
             dict(method="POST", path="/next", body={"value": [{"$response": "value"}]}),
             dict(method="GET", path="/reflection")]
    result, calls = execute(monkeypatch, steps, [{"nested": [value]}, {"opaque": "derived-result"}, {"v": value}])
    assert result.get("error") is None and json.loads(calls[1][3]) == {"value": [value]}
    assert all(step["response_withheld"] for step in result["steps"])


def test_form_credentials_and_scalar_values_use_one_flat_encoded_body(monkeypatch):
    steps = [dict(method="POST", path="/form", encoding="form_urlencoded", body={
        "user": {"$vault": "username"}, "pass": {"$vault": "password"}, "n": 12, "ok": True, "empty": None
    })]
    result, calls = execute(monkeypatch, steps, [{"opaque": "private-auth-result"}])
    assert result.get("error") is None
    assert calls[0][4]["Content-Type"] == "application/x-www-form-urlencoded"
    assert parse_qs(calls[0][3].decode()) == {"user": [USERNAME], "pass": [PASSWORD], "n": ["12"],
                                                   "ok": ["true"], "empty": ["null"]}
    assert result["steps"][0]["response_withheld"]


def test_expanded_form_body_bound_is_checked_before_second_request(monkeypatch):
    steps = [dict(method="GET", path="/start", capture_values={"value": "/id"}),
             dict(method="POST", path="/form", encoding="form_urlencoded", body={
                 f"field{i}": {"$response": "value"} for i in range(4)
             })]
    result, calls = execute(monkeypatch, steps, [{"id": "+" * 3000}, {}])
    assert len(calls) == 1 and result["error"] == "plan_stopped"


def test_body_depth_and_whole_plan_size_limits_still_apply():
    body = {"$response": "value"}
    for _ in range(25):
        body = {"v": body}
    with pytest.raises((ValidationError, ValueError)):
        vault_http.Plan(requests=[dict(method="GET", path="/", capture_values={"value": "/id"}),
                                  dict(method="POST", path="/", body=body)])
    with pytest.raises((ValidationError, ValueError)):
        vault_http.Plan(requests=[dict(method="POST", path="/", encoding="form_urlencoded", body={"v": "x" * 33000})])


def test_new_defaults_preserve_legacy_stored_action_shape_and_roundtrip():
    old = {"kind": "http", "requests": [dict(method="GET", path="/status", body=None, capture_token=None, expect=None)]}
    assert vault_http.Plan.model_validate(old).model_dump() == old
    explicit_defaults = {"kind": "http", "requests": [{**old["requests"][0], "encoding": "json", "capture_values": {}}]}
    assert vault_http.Plan.model_validate(explicit_defaults).model_dump() == old


def test_capture_only_path_use_also_withholds_unrelated_response(monkeypatch):
    steps = [dict(method="GET", path="/start", capture_values={"part": "/id"}),
             dict(method="GET", path="/fixed/{part}")]
    result, calls = execute(monkeypatch, steps, [{"id": "safe-id"}, {"opaque": "derived-but-unrecognizable"}])
    assert len(calls) == 2 and calls[1][2] == "/fixed/safe-id"
    assert all(step["response_withheld"] for step in result["steps"])


def test_capture_name_in_symbolic_path_is_not_mistaken_for_a_secret_literal(monkeypatch):
    steps = [dict(method="GET", path="/start", capture_values={"part": "/id"}),
             dict(method="GET", path="/fixed/{part}")]
    result, calls = execute(monkeypatch, steps, [{"id": "part"}, {"ok": True}])
    assert result.get("error") is None and len(calls) == 2 and calls[1][2] == "/fixed/part"


def test_captured_form_value_reflection_encoded_with_plus_never_reaches_result(monkeypatch):
    value = "synthetic code with spaces+&ä"
    steps = [dict(method="GET", path="/start", capture_values={"code": "/id"}),
             dict(method="POST", path="/exchange", encoding="form_urlencoded", body={"code": {"$response": "code"}}),
             dict(method="GET", path="/reflection")]
    result, calls = execute(monkeypatch, steps, [{"id": value}, {}, {"opaque": quote_plus(value)}])
    assert len(calls) == 3 and all(step["response_withheld"] for step in result["steps"])


@pytest.mark.parametrize("padded", [False, True])
def test_base64url_reflection_of_a_capture_is_withheld(monkeypatch, padded):
    value = "synthetic-code-࠾࠿x"
    encoded = base64.urlsafe_b64encode(value.encode()).decode()
    encoded = encoded if padded else encoded.rstrip("=")
    steps = [dict(method="GET", path="/start", capture_values={"code": "/id"}),
             dict(method="GET", path="/reflection")]
    result, calls = execute(monkeypatch, steps, [{"id": value}, {"opaque": encoded}])
    assert len(calls) == 2 and all(step["response_withheld"] for step in result["steps"])


def test_step_schema_is_self_contained_and_exposes_only_bounded_primitives():
    schema = vault_http.STEP_SCHEMA
    assert '"$ref"' not in json.dumps(schema)
    assert schema["properties"]["encoding"]["enum"] == ["json", "form_urlencoded"]
    assert schema["properties"]["capture_values"]["maxProperties"] == 16
