"""Generic Vault plans: model chooses the protocol, connector owns credentials."""

import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from server import assistant_tools as tools, vault_catalogue as vault, vault_http
from server.db import connection
from test_assistant_tools import task_for
from test_vault_catalogue import setup, ORIGIN, SECRET

pytestmark = pytest.mark.usefixtures("vault_storage")


def test_model_gets_exact_vault_scope_and_self_contained_step_schema():
    schema = tools.TOOLS["lumen_vault_http_request"]["model"].model_json_schema()
    assert schema["properties"]["scope"]["pattern"] == r"^(personal|shared/[0-9a-f-]{36})$"
    step = schema["properties"]["requests"]["items"]
    assert step["additionalProperties"] is False
    guard = step["properties"]["expect"]["anyOf"][0]
    assert set(guard["required"]) == {"pointer", "equals"}
    assert '"$ref"' not in json.dumps(schema)
    assert step["properties"]["encoding"]["enum"] == ["json", "form_urlencoded"]
    assert step["properties"]["capture_values"]["maxProperties"] == 16
    assert step["properties"]["delay_before_ms"]["maximum"] == 10000


def test_pause_is_bound_to_exact_approval_and_replay_cannot_run_again(monkeypatch):
    from fastapi import HTTPException
    from test_vault_http_delay import Clock

    client, user, _, entry = login(monkeypatch)
    clock, calls = Clock(), []
    monkeypatch.setattr(vault_http, "time", clock)
    steps = plan()
    steps[2]["delay_before_ms"] = 2000
    identity = uuid4()
    args = dict(scope="personal", entry_id=entry["id"], requests=steps, reason="Synthetic pause approval")
    row = tools.invoke(task_for(user), "lumen_vault_http_request", args, identity)
    assert row["action"]["requests"][2]["delay_before_ms"] == 2000
    changed = json.loads(json.dumps(args))
    changed["requests"][2]["delay_before_ms"] = 3000
    with pytest.raises(HTTPException) as error:
        tools.invoke(task_for(user), "lumen_vault_http_request", changed, identity)
    assert error.value.status_code == 409
    assert tools.invoke(task_for(user), "lumen_vault_http_request", args, identity)["id"] == row["id"]

    def send(parsed, method, path, data, headers, **kwargs):
        calls.append((clock.monotonic(), path))
        reply = {"result": {"token": "synthetic-session-12345"}} if len(calls) == 1 else {"ok": True}
        return 200, {"content-type": "application/json"}, json.dumps(reply).encode()

    monkeypatch.setattr(vault.service_access, "https_request", send)
    route = f"/api/vault/assistant/requests/{identity}"
    assert client.post(route + "/approve", json=credentials()).status_code == 409
    for wrong in ([0, 0, 3000], [False, 0, 2000], [0, 2000]):
        assert client.post(route + "/approve", json=credentials(confirmed_delays=wrong)).status_code == 409
    assert calls == [] and client.get(route).json()["state"] == "pending"
    approved = client.post(route + "/approve", json=credentials(confirmed_delays=[0, 0, 2000]))
    assert approved.status_code == 200 and approved.json()["state"] == "completed"
    assert calls == [(0.0, "/rpc"), (0.0, "/status"), (2.0, "/actions")]
    assert client.post(route + "/approve", json=credentials()).status_code == 409
    assert len(calls) == 3


def test_legacy_stored_action_can_be_retried_and_approved_without_schema_migration(monkeypatch):
    client, user, _, entry = login(monkeypatch)
    identity = uuid4()
    args = dict(scope="personal", entry_id=entry["id"], requests=plan(), reason="Synthetic legacy retry")
    row = tools.invoke(task_for(user), "lumen_vault_http_request", args, identity)
    old = {"kind": "http", "requests": [dict(
        method=s["method"], path=s["path"], body=s.get("body"), capture_token=s.get("capture_token"),
        expect=s.get("expect")
    ) for s in plan()]}
    with connection(user["id"]) as db:
        db.execute("UPDATE vault_use_requests SET action=%s::jsonb WHERE id=%s", (json.dumps(old), identity))
    retried = tools.invoke(task_for(user), "lumen_vault_http_request", args, identity)
    assert retried["id"] == row["id"] and retried["action"] == old
    monkeypatch.setattr(vault.service_access, "https_request", lambda *a, **kw: (
        200, {"content-type": "application/json"}, b'{"result":{"token":"synthetic-legacy-token"},"ok":true}'
    ))
    approved = client.post(f"/api/vault/assistant/requests/{identity}/approve", json=credentials())
    assert approved.status_code == 200 and approved.json()["state"] == "completed", approved.text


def test_bound_flow_survives_proposal_retry_and_one_exact_approval(monkeypatch):
    from urllib.parse import parse_qs

    client, user, _, entry = login(monkeypatch)
    identity = uuid4()
    steps = [
        dict(method="GET", path="/start", capture_values={"flow": "/id"}),
        dict(method="POST", path="/flows/{flow}", encoding="form_urlencoded", body={
            "code": {"$response": "flow"}, "password": {"$vault": "password"}
        }, capture_token="/token"),
        dict(method="GET", path="/protected", expect={"pointer": "/ok", "equals": True}),
    ]
    args = dict(scope="personal", entry_id=entry["id"], requests=steps, reason="Synthetic bound flow")
    row = tools.invoke(task_for(user), "lumen_vault_http_request", args, identity)
    assert row["action"]["requests"][0]["capture_values"] == {"flow": "/id"}
    assert row["action"]["requests"][1]["encoding"] == "form_urlencoded"
    assert tools.invoke(task_for(user), "lumen_vault_http_request", args, identity)["id"] == row["id"]
    calls = []

    def send(parsed, method, path, data, headers, **kwargs):
        calls.append(path)
        if path == "/start":
            reply = {"id": "private-flow-123456"}
        elif path == "/flows/private-flow-123456":
            assert parse_qs(data.decode()) == {"code": ["private-flow-123456"], "password": [SECRET]}
            reply = {"token": "private-token-654321"}
        else:
            assert path == "/protected" and headers["Authorization"] == "Bearer private-token-654321"
            reply = {"ok": True}
        return 200, {"content-type": "application/json"}, json.dumps(reply).encode()

    monkeypatch.setattr(vault.service_access, "https_request", send)
    route = f"/api/vault/assistant/requests/{identity}"
    approved = client.post(route + "/approve", json=credentials())
    assert approved.status_code == 200 and approved.json()["state"] == "completed", approved.text
    assert len(calls) == 3 and approved.json()["result"]["steps"][2]["data"] == {"ok": True}
    for value in (SECRET, "private-flow-123456", "private-token-654321"):
        assert value not in approved.text and value not in client.get(route).text
    assert client.post(route + "/approve", json=credentials()).status_code == 409 and len(calls) == 3


def login(monkeypatch, origin=ORIGIN):
    monkeypatch.setattr(vault.service_access, "resolve", lambda parsed: "192.0.2.1")
    client, user, body, entry = setup(monkeypatch)
    entry = {**entry, "kind": "login", "origin": origin}
    body = {**body, "entries": [entry]}
    monkeypatch.setenv("LUMEN_SERVICE_ORIGINS", origin)
    client.put("/api/vault/assistant/catalogue", json=body).raise_for_status()
    return client, user, body, entry


def plan():
    return [
        dict(
            method="POST",
            path="/rpc",
            body={"method": "login", "args": [{"$vault": "username"}, {"$vault": "password"}]},
            capture_token="/result/token",
        ),
        dict(method="GET", path="/status"),
        dict(method="POST", path="/actions", body={"id": "synthetic-device", "enabled": False}),
    ]


def propose(user, entry, steps=None):
    return tools.invoke(
        task_for(user),
        "lumen_vault_http_request",
        dict(
            scope="personal",
            entry_id=entry["id"],
            requests=steps or plan(),
            reason="Use a saved login through the documented generic RPC protocol",
        ),
        uuid4(),
    )


def credentials(origin=ORIGIN, **extra):
    return dict(origin=origin, auth="login", username="synthetic-user", password=SECRET, **extra)


def test_login_plan_requires_exact_consent_and_never_leaks_credentials(monkeypatch):
    client, user, _, entry = login(monkeypatch)
    calls = []

    def send(parsed, method, path, data, headers, **kwargs):
        calls.append((method, path, json.loads(data) if data else None, headers.copy()))
        if len(calls) == 1:
            assert calls[0][2]["args"] == ["synthetic-user", SECRET]
            return 200, {"content-type": "application/json"}, b'{"result":{"token":"session-secret-987654"}}'
        assert headers["Authorization"] == "Bearer session-secret-987654"
        return 200, {"content-type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(vault.service_access, "https_request", send)
    row = propose(user, entry)
    assert row["state"] == "pending" and not calls
    route = f"/api/vault/assistant/requests/{row['id']}"
    result = client.post(route + "/approve", json=credentials())
    assert result.status_code == 200, result.text
    result = result.json()
    assert result["state"] == "completed" and len(calls) == 3
    assert result["result"]["steps"][0]["response_withheld"]
    for secret in (SECRET, "synthetic-user", "session-secret-987654"):
        assert secret not in json.dumps(result) and secret not in client.get(route).text
    assert client.post(route + "/approve", json=credentials()).status_code == 409
    assert len(calls) == 3


def test_http_requires_admin_target_and_separate_plaintext_consent(monkeypatch):
    origin = "http://vault-fixture.example:8123"
    client, user, _, entry = login(monkeypatch, origin)
    row = propose(user, entry)
    calls = []
    monkeypatch.setattr(
        vault.service_access,
        "https_request",
        lambda *a, **kw: calls.append(kw) or (200, {"content-type": "application/json"}, b'{"ok":true}'),
    )
    route = f"/api/vault/assistant/requests/{row['id']}/approve"
    assert client.post(route, json=credentials(origin)).status_code == 422
    assert not calls
    result = client.post(route, json=credentials(origin, allow_plaintext=True))
    assert result.status_code == 200 and result.json()["state"] == "uncertain"  # Missing captured token.
    assert len(calls) == 1 and calls[0]["allow_http"] is True


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [{"method": "GET", "path": "//elsewhere.example/"}],
        [{"method": "POST", "path": "/", "body": {"a": {"$vault": "unknown"}}}],
        [{"method": "POST", "path": "/", "body": {"a": {"$vault": "password", "extra": 1}}}],
        [{"method": "GET", "path": "/", "body": {}}],
        [{"method": "GET", "path": "/", "headers": {"Authorization": "raw"}}],
        [{"method": "GET", "path": "/", "capture_token": "not-a-pointer"}],
        [{"method": "POST", "path": "/", "body": {"data": "x" * 33000}}],
        [{"method": "GET", "path": "/"}] * 13,
    ],
)
def test_invalid_plan_is_rejected_before_credential_release(steps):
    with pytest.raises((ValidationError, ValueError)):
        vault_http.Plan(requests=steps)


def test_hide_between_steps_stops_without_replaying_an_uncertain_write(monkeypatch):
    client, user, _, entry = login(monkeypatch)
    row = propose(
        user,
        entry,
        [
            dict(method="POST", path="/login", body={"pw": {"$vault": "password"}}),
            dict(method="POST", path="/change", body={"enabled": False}),
        ],
    )
    calls = []

    def send(*args, **kwargs):
        calls.append(True)
        with connection(user["id"]) as db:
            db.execute("UPDATE vault_catalogues SET entries='[]'::jsonb WHERE scope='personal'")
        return 200, {"content-type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(vault.service_access, "https_request", send)
    result = client.post(f"/api/vault/assistant/requests/{row['id']}/approve", json=credentials()).json()
    assert result["state"] == "uncertain" and len(calls) == 1


def test_authentication_failure_stops_the_plan_and_withholds_reflection(monkeypatch):
    client, user, _, entry = login(monkeypatch)
    calls = []
    monkeypatch.setattr(
        vault.service_access,
        "https_request",
        lambda *a, **kw: (
            calls.append(True)
            or (401, {"content-type": "application/json"}, json.dumps({"password": SECRET}).encode())
        ),
    )
    row = propose(user, entry)
    result = client.post(f"/api/vault/assistant/requests/{row['id']}/approve", json=credentials()).json()
    assert result["state"] == "failed" and len(calls) == 1 and SECRET not in json.dumps(result)


def test_mobile_and_native_catalogues_expose_proposal_not_approval(monkeypatch):
    from server import mobile_devices, native_tools

    assert mobile_devices.tool_areas("lumen_vault_http_request") == ("vault_sync",)
    assert "lumen_vault_http_request" in native_tools.NAMES
    client, user, _, entry = login(monkeypatch)
    rows = tools.invoke(task_for(user), "lumen_vault_entries", {}, uuid4())
    assert rows["entries"][0]["http_request_supported"] is True
    assert not rows["entries"][0]["api_request_supported"]
    assert not any("approve" in r["name"] for r in tools.catalogue(task_for(user)))


def test_real_network_cookie_login_unicode_and_no_redirect_or_secret_result(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            assert body == {"username": "synthetic-user", "password": SECRET, "text": "日本語 · Grüße"}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "session=cookie-private-7654321; Path=/; HttpOnly")
            self.send_header("Set-Cookie", "second=second-private-12345; Path=/; HttpOnly")
            self.end_headers()
            self.wfile.write(json.dumps({"password": SECRET}).encode())

        def do_GET(self):
            received.append((self.path, self.headers.get("Cookie", "")))
            assert "session=cookie-private-7654321" in received[-1][1]
            assert "second=second-private-12345" in received[-1][1]
            self.send_response(302 if self.path == "/redirect" else 200)
            self.send_header("Content-Type", "application/json")
            if self.path == "/redirect":
                self.send_header("Location", "http://elsewhere.example/")
            self.end_headers()
            self.wfile.write(
                b'{"cookie":"cookie-private-7654321"}' if self.path == "/reflection" else b'{"ok":true}'
            )

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    origin = f"http://vault-fixture.example:{httpd.server_port}"
    client, user, _, entry = login(monkeypatch, origin)
    # No production DNS/loopback exception is added: only this controlled fixture resolves here.
    monkeypatch.setattr(vault.service_access, "resolve", lambda parsed: "127.0.0.1")
    first = dict(
        method="POST",
        path="/login",
        body={
            "username": {"$vault": "username"},
            "password": {"$vault": "password"},
            "text": "日本語 · Grüße",
        },
    )
    try:
        row = propose(
            user, entry, [first, dict(method="GET", path="/status"), dict(method="GET", path="/reflection")]
        )
        result = client.post(
            f"/api/vault/assistant/requests/{row['id']}/approve",
            json=credentials(origin, allow_plaintext=True),
        ).json()
        assert result["state"] == "completed", result
        assert result["result"]["steps"][1]["data"] == {"ok": True}
        assert result["result"]["steps"][2]["response_withheld"]
        assert all(
            s not in json.dumps(result) for s in (SECRET, "cookie-private-7654321", "second-private-12345")
        )
        row = propose(
            user, entry, [first, dict(method="GET", path="/redirect"), dict(method="GET", path="/never")]
        )
        result = client.post(
            f"/api/vault/assistant/requests/{row['id']}/approve",
            json=credentials(origin, allow_plaintext=True),
        ).json()
        assert result["state"] == "uncertain" and all(path != "/never" for path, _ in received)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_admin_http_approval_is_explicit_and_does_not_enable_plain_http_elsewhere(monkeypatch):
    from server import service_access

    client, user, _, _ = login(monkeypatch)
    monkeypatch.setattr(service_access, "resolve", lambda p: "192.0.2.1")
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (user["id"],))
    body = dict(origin="http://explicit-target.example:8123")
    assert client.post("/api/services/origins", json=body).status_code == 400
    assert client.post("/api/services/origins", json={**body, "allow_plaintext": True}).status_code == 200
    assert (
        client.post(
            "/api/services/origins", json={**body, "purpose": "provider", "allow_plaintext": True}
        ).status_code
        == 400
    )
    with pytest.raises(Exception):
        service_access.origin(body["origin"])


@pytest.mark.parametrize(
    "payload",
    [
        {"access_token": "new-private-token"},
        {"result": [{"client_secret": "new-private-secret"}]},
        {"result": {"private-key": "new-private-key"}},
        {"api_token": "new-private-token"},
        {"authToken": "new-private-token"},
    ],
)
def test_fresh_credentials_in_authenticated_reads_are_never_persisted(monkeypatch, payload):
    client, user, _, entry = login(monkeypatch)
    monkeypatch.setattr(
        vault.service_access,
        "https_request",
        lambda *a, **kw: (200, {"content-type": "application/json"}, json.dumps(payload).encode()),
    )
    row = propose(user, entry, [dict(method="GET", path="/account")])
    route = f"/api/vault/assistant/requests/{row['id']}"
    result = client.post(route + "/approve", json=credentials()).json()
    assert result["state"] == "completed" and result["result"]["steps"][0]["response_withheld"]
    assert "new-private-" not in json.dumps(result) and "new-private-" not in client.get(route).text


def test_model_defined_response_guard_stops_rpc_failure_before_next_write(monkeypatch):
    client, user, _, entry = login(monkeypatch)
    calls = []
    monkeypatch.setattr(
        vault.service_access,
        "https_request",
        lambda *a, **kw: (
            calls.append(True) or (200, {"content-type": "application/json"}, b'{"authenticated":false}')
        ),
    )
    row = propose(
        user,
        entry,
        [
            dict(method="GET", path="/session", expect={"pointer": "/authenticated", "equals": True}),
            dict(method="POST", path="/change", body={"enabled": False}),
        ],
    )
    result = client.post(f"/api/vault/assistant/requests/{row['id']}/approve", json=credentials()).json()
    assert (
        result["state"] == "failed"
        and result["result"]["error"] == "response_check_failed"
        and len(calls) == 1
    )


@pytest.mark.parametrize("batch", [False, True])
def test_standard_json_rpc_error_stops_even_without_an_explicit_guard(monkeypatch, batch):
    client, user, _, entry = login(monkeypatch)
    calls = []
    reply = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603}}
    monkeypatch.setattr(
        vault.service_access,
        "https_request",
        lambda *a, **kw: (
            calls.append(True)
            or (200, {"content-type": "application/json"}, json.dumps([reply] if batch else reply).encode())
        ),
    )
    row = propose(
        user,
        entry,
        [
            dict(method="POST", path="/rpc", body={"jsonrpc": "2.0", "method": "check", "id": 1}),
            dict(method="POST", path="/change", body={"enabled": False}),
        ],
    )
    result = client.post(f"/api/vault/assistant/requests/{row['id']}/approve", json=credentials()).json()
    assert result["state"] == "failed" and result["result"]["error"] == "rpc_error" and len(calls) == 1


@pytest.mark.parametrize("revoke", ["logout", "disable", "expire"])
def test_approving_browser_session_is_rechecked_between_steps(monkeypatch, revoke):
    client, user, _, entry = login(monkeypatch)
    calls = []

    def send(*args, **kwargs):
        calls.append(True)
        with connection() as db:
            if revoke == "disable":
                db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
            elif revoke == "logout":
                db.execute("DELETE FROM sessions WHERE user_id=%s", (user["id"],))
            else:
                db.execute(
                    "UPDATE sessions SET expires=now()-interval '1 second' WHERE user_id=%s", (user["id"],)
                )
        return 200, {"content-type": "application/json"}, b'{"ok":true}'

    monkeypatch.setattr(vault.service_access, "https_request", send)
    row = propose(
        user,
        entry,
        [
            dict(method="POST", path="/login", body={"pw": {"$vault": "password"}}),
            dict(method="POST", path="/change", body={"enabled": False}),
        ],
    )
    result = client.post(f"/api/vault/assistant/requests/{row['id']}/approve", json=credentials()).json()
    assert result["state"] == "uncertain" and len(calls) == 1
