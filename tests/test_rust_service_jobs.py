"""Worker service context comes from current persisted authority, without remote I/O."""
import json
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from server.db import connection
from server.service_access import service_cipher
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
            from server.service_access import config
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
        db.execute("UPDATE tasks SET routine_id=%s,routine_revision=1,manual_run=%s WHERE id=%s", (routine["id"], manual, task["id"]))
    response = context(rust_server, task)
    if manual:
        assert response.status_code == 200, response.text
        assert [op["id"] for op in response.json()["catalogue"][0]["operations"]] == ["status"]
    else:
        assert response.status_code == 409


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


def test_catalogue_lease_expiry_while_waiting_for_service_lock_is_not_accepted(peer, rust_server):
    import time
    from concurrent.futures import ThreadPoolExecutor
    _, _, cfg, task = running(peer, rust_server)
    with connection() as db:
        db.execute("UPDATE tasks SET lease_until=clock_timestamp()+interval '500 milliseconds' WHERE id=%s", (task["id"],))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            pid = holder.execute("SELECT pg_backend_pid() pid").fetchone()["pid"]
            holder.execute("SELECT id FROM service_access WHERE id=%s FOR UPDATE", (cfg["id"],))
            answer = pool.submit(context, rust_server, task)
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


def mcp_catalogue(owner, capabilities=("services",)):
    from server import mcp
    from server.devices import token_user
    device = owner.post("/api/devices", json={"name": "MCP service catalogue", "capabilities": list(capabilities)}).json()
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
    assert mcp_catalogue(owner)[0][0]["unlocked"] is True
    rust_server.rust_restart()
    assert mcp_catalogue(owner)[0][0]["unlocked"] is False
    rust_server.post("/api/services/" + cfg["id"] + "/unlock", headers=auth(owner), json={"password": "a sufficiently long test phrase"}).raise_for_status()
    assert mcp_catalogue(owner)[0][0]["unlocked"] is True
    rust_server.rust_restart()
    assert mcp_catalogue(owner)[0][0]["unlocked"] is False


@pytest.mark.parametrize("fault", ["revoke", "capability", "inactive"])
def test_mcp_catalogue_does_not_trust_a_cached_caller(peer, rust_server, fault):
    from fastapi import HTTPException
    from server import mcp
    from server.devices import token_user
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
