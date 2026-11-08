"""Native service calls use a bounded TLS peer and explicit write confirmation."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
import time

import httpx
import pytest

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]


def service(peer, rust_server, always=False):
    owner, user = account()
    body = {"id": str(uuid4()), "title": "Native TLS test", "origin": peer["origin"],
            "token_secret": "synthetic-mcp-secret", "always_on": always,
            "operations": [{"id": "change", "title": "Update", "method": "PATCH", "path": "/api/item/1"},
                           {"id": "status", "title": "Status", "method": "GET", "path": "/api/item/1"}]}
    response = rust_server.post("/api/services", headers=auth(owner), json=body)
    assert response.status_code == 200, response.text
    return owner, user, body


def test_native_write_needs_confirmation_and_is_not_repeated(peer, rust_server):
    owner, _, body = service(peer, rust_server)
    path = "/api/services/" + body["id"] + "/calls"
    request = {"id": str(uuid4()), "operation": "change", "body": {"value": 7}}
    response = rust_server.post(path, headers=auth(owner), json=request)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "pending" and not peer.get("service_writes")
    approve = "/api/services/calls/" + request["id"] + "/approve"
    response = rust_server.post(approve, headers=auth(owner))
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "completed"
    assert "synthetic-mcp-secret" not in response.text
    assert peer["service_writes"] == [{"value": 7}]
    assert rust_server.post(path, headers=auth(owner), json=request).json()["state"] == "completed"
    assert rust_server.post(approve, headers=auth(owner)).status_code == 409
    assert len(peer["service_writes"]) == 1


def propose(peer, rust_server, *, always=False, operation="change"):
    owner, user, config = service(peer, rust_server, always)
    body = {"id": str(uuid4()), "operation": operation, "body": {} if operation == "status" else {"value": 8}}
    path = "/api/services/" + config["id"] + "/calls"
    response = rust_server.post(path, headers=auth(owner), json=body)
    assert response.status_code == 200, response.text
    return owner, user, config, body, response.json()


def test_concurrent_approval_only_writes_once(peer, rust_server):
    owner, _, _, body, _ = propose(peer, rust_server)
    path = "/api/services/calls/" + body["id"] + "/approve"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: rust_server.post(path, headers=auth(owner)), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
    assert peer["service_writes"] == [{"value": 8}]


@pytest.mark.parametrize("failure", ["service_drop", "service_redirect"])
def test_uncertain_write_stays_uncertain_without_retry(peer, rust_server, failure):
    owner, _, config, body, _ = propose(peer, rust_server)
    peer[failure] = True
    path = "/api/services/calls/" + body["id"] + "/approve"
    response = rust_server.post(path, headers=auth(owner))
    assert response.status_code == 200 and response.json()["state"] == "uncertain", response.text
    replay = rust_server.post("/api/services/" + config["id"] + "/calls", headers=auth(owner), json=body)
    assert replay.json()["state"] == "uncertain"
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    assert peer["service_writes"] == [{"value": 8}]
    assert "/must-not-follow" not in peer.get("metadata_requests", [])


def test_native_read_failure_has_no_write_side_effect(peer, rust_server):
    owner, _, config, body, call = propose(peer, rust_server, operation="status")
    assert call["state"] == "failed" and call["status_code"] == 405
    path = "/api/services/" + config["id"] + "/calls"
    assert rust_server.post(path, headers=auth(owner), json=body).json()["state"] == "failed"
    assert peer["metadata_requests"] == ["/api/item/1"]
    invalid = rust_server.post(path, headers=auth(owner), json={**body, "id": str(uuid4()), "body": {"unexpected": True}})
    assert invalid.status_code == 400 and not peer.get("service_writes")


def test_decline_owner_and_revision_guards(peer, rust_server):
    owner, user, config, body, _ = propose(peer, rust_server)
    other, _ = account()
    path = "/api/services/calls/" + body["id"]
    assert rust_server.post(path + "/approve", headers=auth(other)).status_code == 404
    assert rust_server.post(path + "/decline", headers=auth(other)).status_code == 404
    rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 1, "title": "Changed"}).raise_for_status()
    assert rust_server.post(path + "/approve", headers=auth(owner)).status_code == 409
    assert rust_server.post(path + "/decline", headers=auth(owner)).json() == {"ok": True}
    assert rust_server.post(path + "/decline", headers=auth(owner)).json() == {"ok": True}
    with connection(user["id"]) as db:
        assert db.execute("SELECT state FROM service_calls WHERE id=%s", (body["id"],)).fetchone()["state"] == "declined"
    assert not peer.get("service_writes")


def test_expiry_and_lost_temporary_grant_prevent_writes(peer, rust_server):
    owner, _, _, body, _ = propose(peer, rust_server)
    path = "/api/services/calls/" + body["id"] + "/approve"
    rust_server.rust_restart()
    assert rust_server.post(path, headers=auth(owner)).status_code == 423
    with connection() as db:
        db.execute("UPDATE service_calls SET expires=now()-interval '1 second' WHERE id=%s", (body["id"],))
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    assert not peer.get("service_writes")


def test_disconnected_client_does_not_lose_completion(peer, rust_server):
    owner, _, _, body, _ = propose(peer, rust_server)
    peer["block_call"] = True
    try:
        with pytest.raises(httpx.ReadTimeout):
            rust_server.post("/api/services/calls/" + body["id"] + "/approve", headers=auth(owner), timeout=.2)
        assert peer["call_ready"].wait(2)
    finally:
        peer["call_release"].set()
    end = time.monotonic() + 3
    while True:
        with connection() as db:
            state = db.execute("SELECT state FROM service_calls WHERE id=%s", (body["id"],)).fetchone()["state"]
        if state == "completed":
            break
        assert time.monotonic() < end, state
        time.sleep(.02)
    assert peer["service_writes"] == [{"value": 8}]


def test_list_is_bounded_recovers_reservations_and_enforces_quota(peer, rust_server):
    owner, user, config, body, _ = propose(peer, rust_server)
    path = "/api/services/" + config["id"] + "/calls"
    different = rust_server.post(path, headers=auth(owner), json={**body, "body": {"value": 9}})
    assert different.status_code == 409
    with connection() as db:
        db.execute("UPDATE service_calls SET state='executing',started=now()-interval '3 minutes' WHERE id=%s", (body["id"],))
    for _ in range(99):
        rust_server.post(path, headers=auth(owner), json={**body, "id": str(uuid4())}).raise_for_status()
    assert rust_server.post(path, headers=auth(owner), json={**body, "id": str(uuid4())}).status_code == 429
    result = rust_server.get("/api/services/calls", headers=auth(owner))
    assert result.status_code == 200 and len(result.json()) == 50
    with connection(user["id"]) as db:
        assert db.execute("SELECT state FROM service_calls WHERE id=%s", (body["id"],)).fetchone()["state"] == "uncertain"
    assert not peer.get("service_writes")
