"""The services of a run come from the current persisted authority of its task, without remote I/O.

A run reaches them through `lumen_service_read` and `lumen_service_propose` (`rust/src/service_tool.rs`); the
paired MCP reaches them through its own tools. Each test drives the dispatcher of a stored running task.
"""
import json
from uuid import uuid4

from fastapi import HTTPException
import pytest
from psycopg.types.json import Jsonb

from database import connection
from service_keys import service_cipher
import tool_dispatch
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer
from test_rust_service_calls import service

ENDED = "Die Werkzeugverbindung ist beendet."
pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]


def running(peer, api):
    owner, user, cfg = service(peer, api, always=True)
    response = owner.post("/api/tasks", json={"prompt": "Read the delegated service", "service_ids": [cfg["id"]], "idempotency_key": str(uuid4())})
    response.raise_for_status()
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (response.json()["id"],)).fetchone()
    return owner, user, cfg, task


def listing(task):
    return tool_dispatch.invoke(task, "lumen_service_read", {})["services"]


def refused(task, name, arguments, call_id=None):
    """The status and text of a call the dispatcher refused, or None if it ran."""
    try:
        tool_dispatch.execute(task, name, arguments, call_id)
    except HTTPException as error:
        return error.status_code, error.detail
    return None


def test_a_run_lists_the_current_service_and_nothing_secret(peer, rust_server):
    _, _, cfg, task = running(peer, rust_server)
    services = listing(task)
    assert [row["id"] for row in services] == [cfg["id"]]
    assert services[0]["always_on"] and services[0]["unlocked"]
    assert {op["id"] for op in services[0]["operations"]} == {"status", "change"}
    assert "synthetic-mcp-secret" not in str(services)
    assert not peer.get("metadata_requests") and not peer.get("service_writes")


@pytest.mark.parametrize("fault", ["generation", "lease", "cancel", "dismiss", "service_revision", "revoked", "always_off", "inactive"])
def test_the_listing_rechecks_current_task_and_service_authority(peer, rust_server, fault):
    _, user, cfg, task = running(peer, rust_server)
    with connection() as db:
        if fault == "generation":
            db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
        elif fault == "lease":
            db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        elif fault == "cancel":
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
        elif fault == "dismiss":
            db.execute("UPDATE tasks SET dismissed=true WHERE id=%s", (task["id"],))
        elif fault == "service_revision":
            db.execute("UPDATE service_access SET revision=revision+1 WHERE id=%s", (cfg["id"],))
        elif fault == "revoked":
            db.execute("UPDATE service_access SET revoked=true WHERE id=%s", (cfg["id"],))
        elif fault == "always_off":
            from service_keys import service_config as config
            row = db.execute("SELECT * FROM service_access WHERE id=%s", (cfg["id"],)).fetchone()
            value = config(row)
            value["always_on"] = False
            db.execute("UPDATE service_access SET config_cipher=%s WHERE id=%s", (service_cipher().encrypt(json.dumps(value).encode()).decode(), cfg["id"]))
        else:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    status, text = refused(task, "lumen_service_read", {})
    # A run whose own authority is gone ends its tool connection before any tool; a service that changed is refused.
    if fault in ("generation", "lease", "cancel", "inactive"):
        assert (status, text) == (503, ENDED)
    else:
        assert status in (403, 404, 409), (status, text)
    assert cfg["title"] not in text and not peer.get("metadata_requests")


@pytest.mark.parametrize("manual", [False, True])
def test_the_listing_keeps_the_manual_routine_grant_but_only_exposes_reads(peer, rust_server, manual):
    owner, _, cfg, task = running(peer, rust_server)
    routine = owner.post("/api/routines", json={"name": "Selected service check", "kind": "assistant", "service_ids": [cfg["id"]]}).json()
    with connection() as db:
        # A routine's run is one nobody watches (`tasks.watched`, written when it is created).
        db.execute("UPDATE tasks SET routine_id=%s,routine_revision=1,manual_run=%s,watched=false WHERE id=%s", (routine["id"], manual, task["id"]))
    if manual:
        assert [op["id"] for op in listing(task)[0]["operations"]] == ["status"]
    else:
        assert refused(task, "lumen_service_read", {}) == (503, ENDED)


@pytest.mark.parametrize("watched", [False, True])
def test_the_listing_exposes_only_reads_where_nobody_watches(peer, rust_server, watched):
    """The same for every run, whatever began it: no routine is needed, `tasks.watched` decides."""
    _, _, _, task = running(peer, rust_server)
    with connection() as db:
        db.execute("UPDATE tasks SET watched=%s WHERE id=%s", (watched, task["id"]))
    assert [op["id"] for op in listing(task)[0]["operations"]] == (["change", "status"] if watched else ["status"])


@pytest.mark.parametrize("name", ["lumen_service_read", "lumen_service_propose"])
def test_a_call_that_finds_the_service_locked_does_not_wait_for_it_and_stores_nothing(peer, rust_server, name):
    """Someone else changes the service access right now: the call is refused at once, no lease runs out unseen behind a lock."""
    _, _, cfg, task = running(peer, rust_server)
    arguments = {} if name == "lumen_service_read" else dict(service_id=cfg["id"], operation="change", body={"value": 1})
    with connection() as holder:
        holder.execute("SELECT id FROM service_access WHERE id=%s FOR UPDATE", (cfg["id"],))
        assert refused(task, name, arguments) == (503, "Der Dienst ist vorübergehend nicht verfügbar.")
    with connection() as db:
        assert not db.execute("SELECT 1 FROM service_calls WHERE task_id=%s", (task["id"],)).fetchone()
    assert not peer.get("metadata_requests") and not peer.get("service_writes")
    assert listing(task)


def test_a_paired_service_grant_is_rechecked_for_the_run(peer, rust_server):
    owner, _, cfg = service(peer, rust_server, always=True)
    device = owner.post("/api/devices", json={"name": "Service worker", "capabilities": ["tasks", "services"]}).json()
    response = rust_server.post("/bridge/tasks", headers={"Authorization": "Bearer " + device["token"]},
                                json={"prompt": "Read the delegated service", "service_ids": [cfg["id"]], "idempotency_key": str(uuid4())})
    assert response.status_code == 200, response.text
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (response.json()["id"],)).fetchone()
    assert listing(task)
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]}).raise_for_status()
    assert refused(task, "lumen_service_read", {}) == (503, ENDED)
    assert not peer.get("metadata_requests")


def http_mcp(native, device, name, arguments):
    """One tool call on the API's own /mcp endpoint, which holds the in-memory service unlocks."""
    response = native.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": name, "arguments": arguments}},
                           headers={"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18",
                                    "Authorization": "Bearer " + device["token"]})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False, result
    return [json.loads(block["text"]) for block in result["content"]]


def mcp_catalogue(owner, capabilities=("services",), native=None):
    import paired_mcp as mcp
    from paired_mcp import token_user
    device = owner.post("/api/devices", json={"name": "MCP service catalogue", "capabilities": list(capabilities)}).json()
    if native is not None:
        values = http_mcp(native, device, "lumen_service_catalogue", {})  # One block per service.
        return (values[0] if len(values) == 1 and isinstance(values[0], list) else values), device
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        return mcp.lumen_service_catalogue(), device
    finally:
        mcp.caller.reset(marker)


def test_mcp_catalogue_uses_native_metadata_with_only_services_permission(peer, rust_server):
    from test_rust_api import auth
    owner, _, cfg = service(peer, rust_server, always=True)
    service(peer, rust_server, always=True)
    actual, _ = mcp_catalogue(owner)
    assert [row["id"] for row in actual] == [cfg["id"]]
    assert set(actual[0]) == {"id", "title", "origin", "revision", "revoked", "always_on", "unlocked", "operations"}
    # The page's list says in addition how each token is sent; the model's catalogue does not.
    listed = rust_server.get("/api/services", headers=auth(owner)).json()
    assert actual == [{k: v for k, v in row.items() if k != "sent"} for row in listed]
    assert "synthetic-mcp-secret" not in json.dumps(actual)
    assert not peer.get("metadata_requests")


def test_mcp_catalogue_and_ui_share_the_same_explicit_unlock(peer, rust_server):
    from test_rust_api import auth
    owner, _, cfg = service(peer, rust_server)
    assert mcp_catalogue(owner, native=rust_server)[0][0]["unlocked"] is True
    rust_server.rust_restart()
    assert mcp_catalogue(owner, native=rust_server)[0][0]["unlocked"] is False
    rust_server.post("/api/services/" + cfg["id"] + "/unlock", headers=auth(owner), json={"password": "a sufficiently long test phrase"}).raise_for_status()
    assert mcp_catalogue(owner, native=rust_server)[0][0]["unlocked"] is True
    rust_server.rust_restart()
    assert mcp_catalogue(owner, native=rust_server)[0][0]["unlocked"] is False


@pytest.mark.parametrize("fault", ["revoke", "capability", "inactive"])
def test_mcp_catalogue_does_not_trust_a_cached_caller(peer, rust_server, fault):
    from fastapi import HTTPException
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner, user, cfg = service(peer, rust_server, always=True)
    _, device = mcp_catalogue(owner)
    cached = token_user(device["token"])
    if fault == "revoke":
        owner.delete("/api/devices/" + device["id"]).raise_for_status()
    elif fault == "capability":
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]}).raise_for_status()
    else:
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    marker = mcp.caller.set(cached)
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_service_catalogue()
    finally:
        mcp.caller.reset(marker)
    assert denied.value.status_code in (401, 403)
    assert cfg["title"] not in str(denied.value.detail)
    assert not peer.get("metadata_requests")


def mcp_request(owner, service_id, request_id, operation="change", body=None, native=None):
    import paired_mcp as mcp
    from paired_mcp import token_user
    device = owner.post("/api/devices", json={"name": "MCP service request", "capabilities": ["services"]}).json()
    if native is not None:
        arguments = {"service_id": service_id, "operation": operation, "request_id": request_id}
        if body is not None:
            arguments["body"] = body
        [value] = http_mcp(native, device, "lumen_service_call", arguments)
        return value, device
    marker = mcp.caller.set(token_user(device["token"]))
    try:
        return mcp.lumen_service_call(service_id, operation, request_id, body), device
    finally:
        mcp.caller.reset(marker)


def test_mcp_get_uses_native_unlock_and_current_transport_only_once(peer, rust_server):
    from test_rust_api import auth
    owner, _, cfg = service(peer, rust_server)
    peer["oauth"] = True
    cfg["operations"][1]["path"] = "/.well-known/oauth-protected-resource"
    rust_server.post("/api/services", headers=auth(owner), json={**cfg, "revision": 1}).raise_for_status()
    identity = str(uuid4())
    first, _ = mcp_request(owner, cfg["id"], identity, "status", native=rust_server)
    assert first["state"] == "completed" and first["status_code"] == 200
    assert first["result"]["resource"] == peer["origin"] + "/mcp"
    repeated, _ = mcp_request(owner, cfg["id"], identity, "status", native=rust_server)
    assert repeated == first
    assert peer["metadata_requests"] == ["/.well-known/oauth-protected-resource"]


def test_concurrent_mcp_and_ui_read_share_one_reservation(peer, rust_server):
    from concurrent.futures import ThreadPoolExecutor
    from test_rust_api import auth
    owner, _, cfg = service(peer, rust_server)
    peer["oauth"] = True
    cfg["operations"][1]["path"] = "/.well-known/oauth-protected-resource"
    rust_server.post("/api/services", headers=auth(owner), json={**cfg, "revision": 1}).raise_for_status()
    identity = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        mcp = pool.submit(mcp_request, owner, cfg["id"], identity, "status")
        ui = pool.submit(rust_server.post, "/api/services/" + cfg["id"] + "/calls", headers=auth(owner),
                         json={"id": identity, "operation": "status"})
        response = ui.result(timeout=5)
        assert response.status_code == 200, response.text
        states = [response.json()["state"], mcp.result(timeout=5)[0]["state"]]
    assert "completed" in states and set(states) <= {"pending", "executing", "completed"}
    assert mcp_request(owner, cfg["id"], identity, "status")[0]["state"] == "completed"
    assert peer["metadata_requests"] == ["/.well-known/oauth-protected-resource"]


def test_mcp_write_is_refused_and_the_browser_request_waits_for_native_confirmation_without_a_parallel_sender(peer, rust_server):
    from fastapi import HTTPException
    from test_rust_api import auth
    owner, _, cfg = service(peer, rust_server)
    identity = str(uuid4())
    # Nobody watches the access of a paired computer: a change at a service is refused there, as in a run nobody watches.
    with pytest.raises(HTTPException) as refused:
        mcp_request(owner, cfg["id"], identity, body={"value": 26})
    assert refused.value.status_code == 403 and "Gerätezugang" in refused.value.detail and "lumen_server_submit" in refused.value.detail
    with connection() as db:
        assert not db.execute("SELECT 1 FROM service_calls WHERE id=%s", (identity,)).fetchone()
    assert not peer.get("service_writes")
    # Her own request in the browser stores it, and her yes sends it once.
    pending = rust_server.post("/api/services/" + cfg["id"] + "/calls", headers=auth(owner),
                               json={"id": identity, "operation": "change", "body": {"value": 26}})
    assert pending.status_code == 200 and pending.json()["state"] == "pending" and not peer.get("service_writes")
    response = rust_server.post("/api/services/calls/" + identity + "/approve", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "completed"
    repeated = rust_server.post("/api/services/" + cfg["id"] + "/calls", headers=auth(owner),
                                json={"id": identity, "operation": "change", "body": {"value": 26}})
    assert repeated.json()["state"] == "completed" and peer["service_writes"] == [{"value": 26}]


@pytest.mark.parametrize("fault", ["revoke", "capability", "inactive"])
def test_mcp_proposal_rechecks_cached_caller_before_reservation(peer, rust_server, fault):
    from fastapi import HTTPException
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner, user, cfg = service(peer, rust_server)
    device = owner.post("/api/devices", json={"name": "MCP service request", "capabilities": ["services"]}).json()
    cached = token_user(device["token"])
    if fault == "revoke":
        owner.delete("/api/devices/" + device["id"]).raise_for_status()
    elif fault == "capability":
        owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]}).raise_for_status()
    else:
        with connection() as db:
            db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
    identity = str(uuid4())
    marker = mcp.caller.set(cached)
    try:
        with pytest.raises(HTTPException) as denied:
            mcp.lumen_service_call(cfg["id"], "change", identity, {"value": 28})
    finally:
        mcp.caller.reset(marker)
    assert denied.value.status_code in (401, 403)
    with connection() as db:
        assert not db.execute("SELECT 1 FROM service_calls WHERE id=%s", (identity,)).fetchone()
    assert not peer.get("metadata_requests") and not peer.get("service_writes")


def test_mcp_cannot_read_task_receipt_without_task_permission(peer, rust_server):
    from fastapi import HTTPException
    from test_rust_service_decisions import prepared
    owner, _, cfg, task, call, _, _ = prepared(peer, read=True)
    with connection() as db:
        db.execute("UPDATE service_calls SET state='completed',result=%s WHERE id=%s", (Jsonb({"private": "Task result"}), call["id"]))
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    with pytest.raises(HTTPException) as denied:
        mcp_request(owner, cfg["id"], str(call["id"]))
    assert denied.value.status_code == 403
    assert "Task result" not in str(denied.value.detail)
    assert not peer.get("service_writes")


@pytest.mark.parametrize("read", [False, True])
def test_a_run_reads_natively_or_stores_a_write_that_waits_and_is_not_repeated(peer, rust_server, read):
    from test_rust_api import auth
    owner, user, cfg, task = running(peer, rust_server)
    if read:
        peer["oauth"] = True
        cfg["operations"][1]["path"] = "/.well-known/oauth-protected-resource"
        rust_server.post("/api/services", headers=auth(owner), json={**cfg, "revision": 1}).raise_for_status()
        with connection() as db:
            db.execute("UPDATE tasks SET service_refs=%s WHERE id=%s", (Jsonb([{"id": cfg["id"], "revision": 2}]), task["id"]))
    identity = uuid4()
    name, arguments = (("lumen_service_read", dict(service_id=cfg["id"], operation="status")) if read
                       else ("lumen_service_propose", dict(service_id=cfg["id"], operation="change", body={"value": 29})))
    result = tool_dispatch.invoke(task, name, arguments, identity)
    assert result["state"] == ("completed" if read else "pending")
    assert not peer.get("service_writes")
    if read:
        assert result["result"]["resource"] == peer["origin"] + "/mcp"
    # The same call again answers what it answered; nothing is sent or stored twice.
    assert tool_dispatch.invoke(task, name, arguments, identity) == result
    with connection(user["id"]) as db:
        stored = db.execute("SELECT id,task_id,task_generation FROM service_calls WHERE task_id=%s", (task["id"],)).fetchall()
    assert [(str(row["id"]), row["task_id"], row["task_generation"]) for row in stored] == [(str(identity), task["id"], task["generation"])]
    assert len(peer.get("metadata_requests", [])) == int(read)


@pytest.mark.parametrize("boundary", ["six_calls", "pending", "duplicate_write", "routine_write", "unwatched_write", "other_task"])
def test_a_run_cannot_bypass_current_limits_or_receipt_binding(peer, rust_server, boundary):
    owner, user, cfg, task = running(peer, rust_server)
    identity = uuid4()
    with connection(user["id"]) as db:
        count = 6 if boundary == "six_calls" else 0 if boundary in ("routine_write", "unwatched_write") else 1
        for _ in range(count):
            db.execute("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,state,task_id,task_generation,result) VALUES(%s,%s,%s,%s,1,'change',%s,%s,%s,1,%s)",
                       (identity, cfg["id"], user["id"], user["data_owner"], Jsonb({"value": 30}),
                        "pending" if boundary == "pending" else "completed", None if boundary == "other_task" else task["id"],
                        Jsonb({"private": "Unrelated result"})))
            if boundary != "other_task":
                identity = uuid4()
    if boundary == "routine_write":
        routine = owner.post("/api/routines", json={"name": "Read-only service routine", "kind": "assistant", "service_ids": [cfg["id"]]}).json()
        with connection() as db:
            db.execute("UPDATE tasks SET routine_id=%s,routine_revision=1,manual_run=true,watched=false WHERE id=%s", (routine["id"], task["id"]))
    if boundary == "unwatched_write":
        with connection() as db:
            db.execute("UPDATE tasks SET watched=false WHERE id=%s", (task["id"],))
    status, text = refused(task, "lumen_service_propose", dict(service_id=cfg["id"], operation="change", body={"value": 31 if boundary == "pending" else 30}), identity)
    assert status == (429 if boundary == "six_calls" else 403 if boundary in ("routine_write", "unwatched_write") else 409), (status, text)
    assert "Unrelated result" not in text
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM service_calls").fetchone()["n"] == count
    assert not peer.get("metadata_requests") and not peer.get("service_writes")
