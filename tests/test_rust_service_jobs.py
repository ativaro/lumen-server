"""Worker service context comes from current persisted authority, without remote I/O."""
import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from database import connection
from service_keys import service_cipher
from test_rust_api import rust_server as rust_server
from test_rust_mcp_watch import peer as peer
from test_rust_service_calls import service

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]
PATH = "/api/internal/service-job"


def running(peer, api):
    owner, user, cfg = service(peer, api, always=True)
    response = owner.post("/api/tasks", json={"prompt": "Read the delegated service", "service_ids": [cfg["id"]], "idempotency_key": str(uuid4())})
    response.raise_for_status()
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (response.json()["id"],)).fetchone()
    return owner, user, cfg, task


def context(api, task, **changes):
    value = dict(purpose="service-job", operation="catalogue", task=str(task["id"]), generation=task["generation"])
    value.update(changes)
    token = service_cipher().encrypt(json.dumps(value).encode()).decode()
    return api.post(PATH, headers={"Authorization": "Bearer " + token})


def test_native_worker_catalogue_uses_current_service_and_bounded_history(peer, rust_server):
    _, user, cfg, task = running(peer, rust_server)
    with connection(user["id"]) as db:
        db.execute("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,state,result,task_id,task_generation) VALUES(%s,%s,%s,%s,1,'status','{}','completed',%s,%s,1)",
                   (uuid4(), cfg["id"], user["id"], user["data_owner"], Jsonb({"value": "Current state"}), task["id"]))
    response = context(rust_server, task)
    assert response.status_code == 200, response.text
    value = response.json()
    assert [row["id"] for row in value["catalogue"]] == [cfg["id"]]
    assert value["catalogue"][0]["always_on"] and value["catalogue"][0]["unlocked"]
    assert {op["id"] for op in value["catalogue"][0]["operations"]} == {"status", "change"}
    assert json.loads(value["calls"][0]["result"]) == {"value": "Current state"}
    assert "synthetic-mcp-secret" not in response.text
    assert not peer.get("metadata_requests") and not peer.get("service_writes")


@pytest.mark.parametrize("fault", ["generation", "lease", "cancel", "dismiss", "service_revision", "revoked", "always_off", "inactive"])
def test_native_catalogue_rechecks_current_task_and_service_authority(peer, rust_server, fault):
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
    response = context(rust_server, task)
    expected = (401,) if fault == "inactive" else (403, 404, 409)
    assert response.status_code in expected, response.text
    assert cfg["title"] not in response.text and not peer.get("metadata_requests")


@pytest.mark.parametrize("change", [{"purpose": "routine-job"}, {"operation": "unknown"}, {"generation": True}, {"generation": 0}, {"actor_id": str(uuid4())}, {"device": str(uuid4())}])
def test_service_ticket_cannot_add_or_replace_authority(peer, rust_server, change):
    *_, task = running(peer, rust_server)
    assert context(rust_server, task, **change).status_code == 403


@pytest.mark.parametrize("manual", [False, True])
def test_catalogue_keeps_manual_routine_grant_but_only_exposes_reads(peer, rust_server, manual):
    owner, _, cfg, task = running(peer, rust_server)
    routine = owner.post("/api/routines", json={"name": "Selected service check", "kind": "assistant", "service_ids": [cfg["id"]]}).json()
    with connection() as db:
        # A routine's run is one nobody watches (`tasks.watched`, written when it is created).
        db.execute("UPDATE tasks SET routine_id=%s,routine_revision=1,manual_run=%s,watched=false WHERE id=%s", (routine["id"], manual, task["id"]))
    response = context(rust_server, task)
    if manual:
        assert response.status_code == 200, response.text
        assert [op["id"] for op in response.json()["catalogue"][0]["operations"]] == ["status"]
    else:
        assert response.status_code == 409


@pytest.mark.parametrize("watched", [False, True])
def test_catalogue_exposes_only_reads_where_nobody_watches(peer, rust_server, watched):
    """The same for every run, whatever began it: no routine is needed, `tasks.watched` decides."""
    _, _, _, task = running(peer, rust_server)
    with connection() as db:
        db.execute("UPDATE tasks SET watched=%s WHERE id=%s", (watched, task["id"]))
    operations = [op["id"] for op in context(rust_server, task).json()["catalogue"][0]["operations"]]
    assert operations == (["change", "status"] if watched else ["status"])


def test_service_history_has_seven_receipts_and_bounded_result_previews(peer, rust_server):
    _, user, cfg, task = running(peer, rust_server)
    with connection(user["id"]) as db:
        for _ in range(10):
            db.execute("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,state,result,task_id,task_generation) VALUES(%s,%s,%s,%s,1,'status','{}','completed',%s,%s,1)",
                       (uuid4(), cfg["id"], user["id"], user["data_owner"], Jsonb({"value": "Unicode 安" * 10000}), task["id"]))
    value = context(rust_server, task).json()
    assert len(value["calls"]) == 7
    assert all(len(call["result"]) == 12000 for call in value["calls"])
    assert not peer.get("metadata_requests")


def test_pending_receipt_outside_model_excerpt_still_blocks_progress(peer, rust_server):
    _, user, cfg, task = running(peer, rust_server)
    ids = [uuid4() for _ in range(10)]
    with connection(user["id"]) as db:
        for index, identity in enumerate(ids):
            db.execute("INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,state,task_id,task_generation,created) VALUES(%s,%s,%s,%s,1,'change','{}',%s,%s,1,now()+%s*interval '1 second')",
                       (identity, cfg["id"], user["id"], user["data_owner"], "pending" if index == 0 else "completed", task["id"], index))
    response = context(rust_server, task)
    assert response.status_code == 200, response.text
    assert response.json()["pending"] is True
    assert [row["id"] for row in response.json()["calls"]] == [str(value) for value in ids[-7:]]


@pytest.mark.parametrize("operation", ["catalogue", "propose"])
def test_catalogue_lease_expiry_while_waiting_for_service_lock_is_not_accepted(peer, rust_server, operation):
    import time
    from concurrent.futures import ThreadPoolExecutor
    _, _, cfg, task = running(peer, rust_server)
    with connection() as db:
        db.execute("UPDATE tasks SET lease_until=clock_timestamp()+interval '500 milliseconds' WHERE id=%s", (task["id"],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            pid = holder.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            holder.execute("SELECT id FROM service_access WHERE id=%s FOR UPDATE", (cfg["id"],))
            answer = pool.submit(context, rust_server, task) if operation == "catalogue" else pool.submit(worker_request, rust_server, task, cfg["id"], uuid4())
            deadline = time.monotonic() + 2
            with connection() as observer:
                while not observer.execute("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))) waiting", (pid,)).fetchone()["waiting"]:
                    assert time.monotonic() < deadline, "Native reader never waited for the service"
                    time.sleep(.01)
                while observer.execute("SELECT lease_until>clock_timestamp() live FROM tasks WHERE id=%s", (task["id"],)).fetchone()["live"]:
                    assert time.monotonic() < deadline
                    time.sleep(.01)
        response = answer.result(timeout=3)
    assert response.status_code == 409, response.text
    assert "catalogue" not in response.text
    with connection() as db:
        assert not db.execute("SELECT 1 FROM service_calls WHERE task_id=%s", (task["id"],)).fetchone()


@pytest.mark.parametrize("fault", ["missing", "duplicate", "expired", "future", "body"])
def test_private_service_entry_rejects_untrusted_transport(peer, rust_server, fault):
    import time
    *_, task = running(peer, rust_server)
    value = dict(purpose="service-job", operation="catalogue", task=str(task["id"]), generation=task["generation"])
    stamp = int(time.time()) + (120 if fault == "future" else -61 if fault == "expired" else 0)
    token = service_cipher().encrypt_at_time(json.dumps(value).encode(), current_time=stamp).decode()
    headers = [] if fault == "missing" else [("Authorization", "Bearer " + token)]
    if fault == "duplicate":
        headers *= 2
    response = rust_server.post(PATH, headers=headers, content=b"{}" if fault == "body" else b"")
    assert response.status_code == 403, response.text


def test_paired_service_grant_is_rechecked_for_worker_context(peer, rust_server):
    owner, _, cfg = service(peer, rust_server, always=True)
    device = owner.post("/api/devices", json={"name": "Service worker", "capabilities": ["tasks", "services"]}).json()
    response = rust_server.post("/bridge/tasks", headers={"Authorization": "Bearer " + device["token"]},
                                json={"prompt": "Read the delegated service", "service_ids": [cfg["id"]], "idempotency_key": str(uuid4())})
    assert response.status_code == 200, response.text
    with connection() as db:
        task = db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *", (response.json()["id"],)).fetchone()
    assert context(rust_server, task).status_code == 200
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["tasks"]}).raise_for_status()
    assert context(rust_server, task).status_code == 403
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
    assert actual == rust_server.get("/api/services", headers=auth(owner)).json()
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


def test_mcp_write_waits_for_native_confirmation_without_a_parallel_sender(peer, rust_server):
    from test_rust_api import auth
    owner, _, cfg = service(peer, rust_server)
    identity = str(uuid4())
    pending, _ = mcp_request(owner, cfg["id"], identity, body={"value": 26})
    assert pending["state"] == "pending" and not peer.get("service_writes")
    response = rust_server.post("/api/services/calls/" + identity + "/approve", headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "completed"
    repeated, _ = mcp_request(owner, cfg["id"], identity, body={"value": 26})
    assert repeated["state"] == "completed" and peer["service_writes"] == [{"value": 26}]


@pytest.mark.parametrize("fault", ["missing_hash", "wrong_hash", "changed_body", "mixed_authority", "payload_owner", "unknown_call_field", "oversize"])
def test_mcp_proposal_binds_exact_body_and_cannot_replace_authority(peer, rust_server, fault):
    import hashlib
    owner, user, cfg = service(peer, rust_server)
    device = owner.post("/api/devices", json={"name": "Signed service request", "capabilities": ["services"]}).json()
    identity = str(uuid4())
    payload = {"service_id": cfg["id"], "call": {"id": identity, "operation": "change", "body": {"value": 27}}}
    if fault == "payload_owner":
        payload["data_owner"] = str(user["data_owner"])
    elif fault == "unknown_call_field":
        payload["call"]["task_id"] = str(uuid4())
    body = json.dumps(payload).encode()
    if fault == "oversize":
        body += b" " * 65536
    ticket = dict(purpose="service-job", operation="mcp-propose", device=device["id"], content_sha256=hashlib.sha256(body).hexdigest())
    if fault == "missing_hash":
        ticket.pop("content_sha256")
    elif fault == "wrong_hash":
        ticket["content_sha256"] = "0" * 64
    elif fault == "changed_body":
        body += b" "
    elif fault == "mixed_authority":
        ticket.update(task=str(uuid4()), generation=1)
    token = service_cipher().encrypt(json.dumps(ticket).encode()).decode()
    response = rust_server.post(PATH, content=body, headers={"Authorization": "Bearer " + token})
    assert response.status_code == 403, response.text
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM service_calls WHERE id=%s", (identity,)).fetchone()
    assert not peer.get("metadata_requests") and not peer.get("service_writes")


@pytest.mark.parametrize("fault", ["revoke", "capability", "inactive"])
def test_mcp_proposal_rechecks_cached_caller_before_reservation(peer, rust_server, fault):
    from fastapi import HTTPException
    import paired_mcp as mcp
    from paired_mcp import token_user
    owner, user, cfg = service(peer, rust_server)
    _, device = mcp_request(owner, cfg["id"], str(uuid4()))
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
    owner, _, cfg, task, call, _, _ = prepared(peer)
    with connection() as db:
        db.execute("UPDATE service_calls SET state='completed',result=%s WHERE id=%s", (Jsonb({"private": "Task result"}), call["id"]))
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    for body in ({"value": 7}, {"value": 8}):
        with pytest.raises(HTTPException) as denied:
            mcp_request(owner, cfg["id"], str(call["id"]), body=body)
        assert denied.value.status_code == 403
        assert "Task result" not in str(denied.value.detail)
    assert not peer.get("service_writes")


def worker_request(api, task, service_id, request_id, operation="change", body=None, **changes):
    import hashlib
    payload = json.dumps({"service_id": service_id, "call": {
        "id": str(request_id), "operation": operation, "body": body or {}}}).encode()
    ticket = dict(purpose="service-job", operation="propose", task=str(task["id"]),
                  generation=task["generation"], content_sha256=hashlib.sha256(payload).hexdigest())
    ticket.update(changes)
    token = service_cipher().encrypt(json.dumps(ticket).encode()).decode()
    return api.post(PATH, content=payload, headers={"Authorization": "Bearer " + token})


@pytest.mark.parametrize("read", [False, True])
def test_worker_requests_use_native_read_or_pending_write_without_retry(peer, rust_server, read):
    from test_rust_api import auth
    owner, user, cfg, task = running(peer, rust_server)
    if read:
        peer["oauth"] = True
        cfg["operations"][1]["path"] = "/.well-known/oauth-protected-resource"
        rust_server.post("/api/services", headers=auth(owner), json={**cfg, "revision": 1}).raise_for_status()
        with connection() as db:
            db.execute("UPDATE tasks SET service_refs=%s WHERE id=%s", (Jsonb([{"id": cfg["id"], "revision": 2}]), task["id"]))
    identity = uuid4()
    operation = "status" if read else "change"
    body = {} if read else {"value": 29}
    response = worker_request(rust_server, task, cfg["id"], identity, operation, body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["state"] == ("completed" if read else "pending")
    assert result["task_id"] == str(task["id"]) and result["task_generation"] == task["generation"]
    assert not peer.get("service_writes")
    if read:
        assert result["result"]["resource"] == peer["origin"] + "/mcp"
    assert worker_request(rust_server, task, cfg["id"], identity, operation, body).json() == result
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM service_calls WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 1
    assert len(peer.get("metadata_requests", [])) == int(read)


@pytest.mark.parametrize("boundary", ["six_calls", "pending", "duplicate_write", "routine_write", "unwatched_write", "other_task"])
def test_worker_cannot_bypass_current_limits_or_receipt_binding(peer, rust_server, boundary):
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
    response = worker_request(rust_server, task, cfg["id"], identity, body={"value": 31 if boundary == "pending" else 30})
    assert response.status_code == (429 if boundary == "six_calls" else 403 if boundary in ("routine_write", "unwatched_write") else 409), response.text
    assert "Unrelated result" not in response.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM service_calls").fetchone()["n"] == count
    assert not peer.get("metadata_requests") and not peer.get("service_writes")
