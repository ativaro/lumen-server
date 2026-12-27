"""Manual routine admission uses the actual device and immutable routine revision."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor

import pytest

from code_fixtures import case as case, credential, grant_native
from database import connection
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer


@pytest.mark.parametrize("channel", ["mobile", "desktop"])
def test_native_manual_routine_is_idempotent_and_bound(case, rust_server, channel):
    client, user, _ = credential(case, channel, ["code", "tasks"])
    row = case[0].post("/api/routines", json={"name": "Review", "kind": "assistant", "prompt": "Review selected material"}).json()
    path = "/api/routines/" + row["id"] + "/runs"
    args = {"revision": row["revision"], "idempotency_key": str(uuid4())}
    result = rust_server.post(path, headers=auth(client), json=args)
    assert result.status_code == 200, result.text
    task = result.json()
    assert rust_server.post(path, headers=auth(client), json=args).json()["id"] == task["id"]
    assert task["manual_run"] and not task["tools_enabled"]
    assert task["routine_id"] == row["id"] and task["routine_revision"] == row["revision"]
    assert task["tool_device_id"] == str(user["device_id"])
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()["n"] == 1


def setup(case, channel="mobile", areas=None, **options):
    client, user, _ = credential(case, channel, areas or ["code", "tasks"])
    row = case[0].post("/api/routines", json={"name": "Check", "kind": "assistant", "prompt": "Read current material", **options}).json()
    return client, user, row, "/api/routines/" + row["id"] + "/runs", {"revision": row["revision"], "idempotency_key": str(uuid4())}


def test_native_manual_parallel_requests_have_one_task_and_event(case, rust_server):
    client, user, row, path, args = setup(case)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: rust_server.post(path, headers=auth(client), json=args), range(4)))
    assert all(v.status_code == 200 for v in results), [v.text for v in results]
    assert len({v.json()["id"] for v in results}) == 1
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE routine_id=%s", (row["id"],)).fetchone()["n"] == 1
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s", (results[0].json()["id"],)).fetchone()["n"] == 1
        assert db.execute("SELECT count(*) AS n FROM events WHERE kind='task.created' AND payload->>'id'=%s", (results[0].json()["id"],)).fetchone()["n"] == 1


def test_native_manual_key_cannot_be_reused_for_a_different_routine(case, rust_server):
    client, _, row, path, args = setup(case)
    rust_server.post(path, headers=auth(client), json=args).raise_for_status()
    other = case[0].post("/api/routines", json={"name": "Another", "kind": "assistant"}).json()
    assert rust_server.post("/api/routines/" + other["id"] + "/runs", headers=auth(client), json=args).status_code == 409
    with connection() as db:
        db.execute("UPDATE routines SET revision=revision+1 WHERE id=%s", (row["id"],))
    assert rust_server.post(path, headers=auth(client), json=args).status_code == 409


def test_native_manual_regrant_does_not_revive_old_execution(case, rust_server):
    client, user, _, path, args = setup(case)
    task = rust_server.post(path, headers=auth(client), json=args).json()
    grant_native(case[0], user["device_id"], ["tasks"])
    assert rust_server.post(path, headers=auth(client), json=args).status_code == 403
    grant_native(case[0], user["device_id"], ["code", "tasks"])
    cancelled = rust_server.post("/api/tasks/" + task["id"] + "/cancel", headers=auth(client))
    assert cancelled.status_code == 403, cancelled.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "queued"


@pytest.mark.parametrize("channel,area", [("mobile", "notes"), ("desktop", "memory")])
def test_native_manual_sources_require_live_consent(case, rust_server, channel, area):
    note = case[0].post("/api/documents", json={"kind": "note", "title": "Input", "body": "Evidence", "ai_allowed": True}).json()
    client, user, _, path, args = setup(case, channel, areas=["code", "tasks", area], source_ids=[note["id"]])
    result = rust_server.post(path, headers=auth(client), json=args)
    assert result.status_code == 200, result.text
    assert result.json()["context_ids"] == [note["id"]]
    with connection(user["id"]) as db:
        db.execute("UPDATE documents SET ai_allowed=false WHERE id=%s", (note["id"],))
    assert rust_server.post(path, headers=auth(client), json=args).status_code == 403


def test_native_manual_requires_device_and_does_not_expand_generic_creation(case, rust_server):
    client, _, _, path, args = setup(case, "desktop")
    # A session without a device gets an ordinary run of the routine by hand, never a device's Code run.
    own = rust_server.post(path, headers=auth(case[0]), json=args)
    assert own.status_code == 200, own.text
    assert own.json()["tool_device_id"] is None and not own.json()["idempotency_key"].startswith("cr:"), own.text
    generic = rust_server.post("/api/tasks", headers=auth(client), json={"kind": "assistant", "prompt": "Not a routine", "idempotency_key": "cr:" + str(uuid4())})
    assert generic.status_code == 403, generic.text


def test_native_manual_does_not_read_another_users_routine(case, rust_server):
    _, _, _, path, args = setup(case)
    other, _, _ = credential((case[2], case[3]), "mobile", ["code", "tasks"])
    assert rust_server.post(path, headers=auth(other), json=args).status_code == 404
    with connection(case[3]["id"]) as db:
        assert not db.execute("SELECT 1 FROM tasks").fetchone()


@pytest.mark.parametrize("change", [{"revision": 0}, {"revision": True}, {"idempotency_key": "invalid"}, {"unexpected": "field"}])
def test_native_manual_invalid_request_creates_no_job(case, rust_server, change):
    client, user, _, path, args = setup(case)
    assert rust_server.post(path, headers=auth(client), json={**args, **change}).status_code == 422
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM tasks").fetchone()


def test_native_manual_legacy_worker_stops_changed_routine(case, rust_server, monkeypatch):
    import httpx
    from starlette.testclient import TestClient
    import test_mobile_code_authoring
    original = TestClient.request
    def route(client, method, url, **kwargs):
        if not (str(url).startswith("/api/routines/") and str(url).endswith("/runs")):
            return original(client, method, url, **kwargs)
        headers = httpx.Headers(client.headers)
        if cookie := client.cookies.get("lumen_session"):
            headers["Cookie"] = "lumen_session=" + cookie
        headers.update(kwargs.get("headers") or {})
        return rust_server.request(method, url, headers=headers, **{k: v for k, v in kwargs.items() if k in ("json", "params", "data", "content")})
    monkeypatch.setattr(TestClient, "request", route)
    test_mobile_code_authoring.test_mobile_routine_run_is_bound_to_exact_schedule_revision(case, monkeypatch)


def test_native_manual_mcp_keeps_exact_device_grant(peer, rust_server):
    from test_rust_mcp_watch import configured
    import service_keys as mcp_gateway
    owner, user, _, service = configured(peer)
    client, profile, _ = credential((owner, user), "mobile", ["code", "tasks", "services"])
    row = owner.post("/api/routines", json={"name": "MCP read", "kind": "assistant", "prompt": "Read selected state"}).json()
    delegated = owner.put("/api/services/mcp/" + service["id"] + "/routines", json={"revision": service["revision"], "ids": [row["id"]], "allow_tools": True})
    delegated.raise_for_status()
    task = rust_server.post("/api/routines/" + row["id"] + "/runs", headers=auth(client), json={"revision": 1, "idempotency_key": str(uuid4())}).json()
    with connection(user["id"]) as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (task["id"],)).fetchone()
    token = mcp_gateway.ticket(task, {"id": service["id"], "revision": delegated.json()["revision"]}, "remote-mcp")
    headers = {"Authorization": "Bearer " + token}
    path = "/api/internal/remote-mcp/" + service["id"]
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_state", "arguments": {"limit": 2}}}
    # A run nobody watches calls what its service listed as reading: the engine lists first, as here.
    opened = rust_server.post(path, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "synthetic", "version": "1"}}})
    if opened.status_code == 200:  # the handshake peer; the modern one answers without it
        headers = {**headers, **({"Mcp-Session-Id": opened.headers["mcp-session-id"]} if opened.headers.get("mcp-session-id") else {})}
        rust_server.post(path, headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert rust_server.post(path, headers=headers, json={"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).status_code == 200
    result = rust_server.post(path, headers=headers, json=message)
    assert result.status_code == 200, result.text
    assert result.json()["result"]["structuredContent"] == {"count": 2}
    grant_native(owner, profile["device_id"], ["tasks"])
    assert rust_server.head(path, headers=headers).status_code == 403
    grant_native(owner, profile["device_id"], ["code", "tasks", "services"])
    assert rust_server.head(path, headers=headers).status_code == 403
    assert peer["methods"].count("tools/call") == 1
