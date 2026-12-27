"""Native service calls use a bounded TLS peer and explicit write confirmation."""
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
import socket
import time

import httpx
import pytest

from database import connection
import notification_fixtures as notifications
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer

pytestmark = [pytest.mark.usefixtures("isolated_database"), pytest.mark.parametrize("peer", ["modern"], indirect=True)]


def service(peer, rust_server, always=False, read_path="/api/item/1"):
    owner, user = account()
    body = {"id": str(uuid4()), "title": "Native TLS test", "origin": peer["origin"],
            "token_secret": "synthetic-mcp-secret", "always_on": always,
            "operations": [{"id": "change", "title": "Update", "method": "PATCH", "path": "/api/item/1"},
                           {"id": "status", "title": "Status", "method": "GET", "path": read_path}]}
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


def nobody_listens(peer, user):
    """An approved target at the address of the peer where nothing takes a connection."""
    host = urlsplit(peer["origin"]).hostname
    with socket.socket() as free:
        free.bind((host, 0))
        origin = f"https://{host}:{free.getsockname()[1]}"
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by) VALUES(%s,%s)", (origin, user["id"]))
    return origin


def test_a_request_that_never_went_out_has_failed_with_the_reason_and_is_not_unclear(peer, rust_server):
    owner, user = account()
    body = {"id": str(uuid4()), "title": "Unplugged", "origin": nobody_listens(peer, user), "token_secret": "synthetic-mcp-secret",
            "operations": [{"id": "change", "title": "Update", "method": "PATCH", "path": "/api/item/1"},
                           {"id": "status", "title": "Status", "method": "GET", "path": "/api/item/1"}]}
    assert rust_server.post("/api/services", headers=auth(owner), json=body).status_code == 200
    reason = {"lumen_not_sent": "Der Dienst ist nicht erreichbar oder seine Adresse nicht erlaubt."}
    for operation in ("status", "change"):
        request = {"id": str(uuid4()), "operation": operation, "body": {} if operation == "status" else {"value": 7}}
        reply = rust_server.post("/api/services/" + body["id"] + "/calls", headers=auth(owner), json=request)
        if operation == "change":
            reply = rust_server.post("/api/services/calls/" + request["id"] + "/approve", headers=auth(owner))
        assert reply.status_code == 200, reply.text
        assert (reply.json()["state"], reply.json()["status_code"], reply.json()["result"]) == ("failed", None, reason)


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


def notice(peer, rust_server):
    owner, user, config, body, call = propose(peer, rust_server)
    with connection(user["id"]) as db:
        identifier = notifications.publish(db, user["id"], user["data_owner"], "Review service action",
                                          kind="decision", origin={"kind": "service_call", "id": body["id"]})
    return owner, user, config, body, "/api/notifications/" + str(identifier) + "/decision"


@pytest.mark.parametrize("endpoint", ["history", "retry", "retry-mismatch"])
def test_task_bound_service_receipts_require_task_read_permission(peer, rust_server, endpoint):
    from test_rust_service_decisions import prepared
    from psycopg.types.json import Jsonb
    owner, user, cfg, task, call, _, _ = prepared(peer)
    marker = "Private task result 38271"
    with connection() as db:
        db.execute("UPDATE service_calls SET state='completed',result=%s WHERE id=%s", (Jsonb({"text": marker}), call["id"]))
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    from code_fixtures import credential
    mobile, _, _ = credential((owner, user), "mobile", ["services"])
    headers = auth(mobile)
    if endpoint == "history":
        response = rust_server.get("/api/services/calls", headers=headers)
        assert response.status_code == 200, response.text
        assert marker not in response.text and str(call["id"]) not in response.text
    else:
        response = rust_server.post("/api/services/" + cfg["id"] + "/calls", headers=headers,
                                    json={"id": str(call["id"]), "operation": "change", "body": {"value": 8 if endpoint == "retry-mismatch" else 7}})
        assert response.status_code == 403, response.text
        assert marker not in response.text
    assert not peer.get("service_writes")


def test_service_history_keeps_standalone_rows_and_respects_current_task_grants(peer, rust_server):
    from code_fixtures import credential, grant_native
    from test_rust_service_decisions import prepared
    from psycopg.types.json import Jsonb
    owner, user, cfg, task, call, _, _ = prepared(peer)
    marker = "Private task result 56381"
    with connection() as db:
        db.execute("UPDATE service_calls SET state='completed',result=%s WHERE id=%s", (Jsonb({"text": marker}), call["id"]))
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (task["id"],))
    standalone = rust_server.post("/api/services/" + cfg["id"] + "/calls", headers=auth(owner),
                                  json={"id": str(uuid4()), "operation": "change", "body": {"value": 8}}).json()
    mobile, profile, _ = credential((owner, user), "mobile", ["services"])
    history = rust_server.get("/api/services/calls", headers=auth(mobile))
    assert history.status_code == 200, history.text
    assert [row["id"] for row in history.json()] == [standalone["id"]]
    grant_native(owner, profile["device_id"], ["services", "tasks"])
    history = rust_server.get("/api/services/calls", headers=auth(mobile))
    assert history.status_code == 200, history.text
    assert {row["id"] for row in history.json()} == {standalone["id"], str(call["id"])}
    retry = rust_server.post("/api/services/" + cfg["id"] + "/calls", headers=auth(mobile),
                             json={"id": str(call["id"]), "operation": "change", "body": {"value": 7}})
    assert retry.status_code == 200 and retry.json()["result"] == {"text": marker}, retry.text
    grant_native(owner, profile["device_id"], ["services"])
    assert marker not in rust_server.get("/api/services/calls", headers=auth(mobile)).text
    assert not peer.get("service_writes")


def test_notification_previews_without_writing_and_confirms_once(peer, rust_server):
    owner, _, _, _, path = notice(peer, rust_server)
    result = rust_server.get(path, headers=auth(owner))
    assert result.status_code == 200, result.text
    assert result.json()["call"]["can_approve"] is True and not peer.get("service_writes")
    assert "synthetic-mcp-secret" not in result.text
    body = {"revision": result.json()["revision"], "choice": "approve"}
    first = rust_server.post(path, headers=auth(owner), json=body)
    assert first.status_code == 200 and first.json()["notification"]["resolved"], first.text
    second = rust_server.post(path, headers=auth(owner), json=body)
    assert second.status_code == 200 and second.json()["state"] == "completed", second.text
    assert peer["service_writes"] == [{"value": 8}]


def test_notification_revision_and_current_service_can_be_declined(peer, rust_server):
    owner, _, config, _, path = notice(peer, rust_server)
    response = rust_server.get(path, headers=auth(owner))
    revision = response.json()["revision"]
    assert rust_server.post(path, headers=auth(owner), json={"revision": revision, "choice": "acknowledge"}).status_code == 409
    rust_server.post("/api/services", headers=auth(owner), json={**config, "revision": 1, "title": "Changed"}).raise_for_status()
    preview = rust_server.get(path, headers=auth(owner)).json()["call"]
    assert preview["current"] is False and preview["can_approve"] is False and preview["body"] == {}
    assert rust_server.post(path, headers=auth(owner), json={"revision": revision, "choice": "approve"}).status_code == 409
    declined = rust_server.post(path, headers=auth(owner), json={"revision": revision, "choice": "decline"})
    assert declined.status_code == 200 and declined.json()["notification"]["resolved"], declined.text
    assert not peer.get("service_writes")


def test_notification_checks_owner_and_mobile_permissions(peer, rust_server):
    from test_mobile_push_reconnect import connect
    owner, _, _, _, path = notice(peer, rust_server)
    other, _ = account()
    assert rust_server.get(path, headers=auth(other)).status_code == 404
    assert rust_server.post(path, headers=auth(other), json={"revision": 1, "choice": "approve"}).status_code == 404
    phone, device = connect(owner)
    owner.put("/api/devices/" + device + "/permissions", json={"capabilities": ["notifications"]}).raise_for_status()
    assert rust_server.get(path, headers=auth(phone)).status_code == 403
    assert rust_server.post(path, headers=auth(phone), json={"revision": 1, "choice": "approve"}).status_code == 403
    assert not peer.get("service_writes")


def test_notification_stale_revision_does_not_write(peer, rust_server):
    owner, _, _, _, path = notice(peer, rust_server)
    base = path.removesuffix("/decision")
    rust_server.post(base, headers=auth(owner), json={"revision": 1, "read": True}).raise_for_status()
    assert rust_server.post(path, headers=auth(owner), json={"revision": 1, "choice": "approve"}).status_code == 409
    assert not peer.get("service_writes")


def test_notification_task_linked_action_resumes_existing_task(peer, rust_server):
    from test_rust_service_decisions import prepared
    owner, user, _, task, call, _, _ = prepared(peer)
    with connection(user["id"]) as db:
        identifier = notifications.publish(db, user["id"], user["data_owner"], "Review task action",
                                          kind="decision", origin={"kind": "service_call", "id": str(call["id"])})
    path = "/api/notifications/" + str(identifier) + "/decision"
    preview = rust_server.get(path, headers=auth(owner))
    assert preview.status_code == 200, preview.text
    result = rust_server.post(path, headers=auth(owner), json={"revision": 1, "choice": "approve"})
    assert result.status_code == 200 and result.json()["notification"]["resolved"], result.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "queued"
    assert peer["service_writes"] == [{"value": 7}]


@pytest.mark.parametrize("choice", ["approve", "acknowledge"])
def test_uncertain_notification_is_not_replayed(peer, rust_server, choice):
    owner, _, _, _, path = notice(peer, rust_server)
    peer["service_drop"] = True
    first = rust_server.post(path, headers=auth(owner), json={"revision": 1, "choice": "approve"})
    assert first.status_code == 200 and first.json()["state"] == "uncertain", first.text
    assert first.json()["notification"]["kind"] == "problem" and not first.json()["notification"]["resolved"]
    again = rust_server.post(path, headers=auth(owner), json={"revision": 1, "choice": choice})
    assert again.status_code == 200 and again.json()["state"] == "uncertain", again.text
    assert peer["service_writes"] == [{"value": 8}]




def test_a_service_withdrawn_while_it_answers_is_not_held_up_and_its_answer_is_not_kept(peer, rust_server, tmp_path):
    owner, _, config, body, _ = propose(peer, rust_server)
    peer["block_call"] = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        approving = pool.submit(rust_server.post, "/api/services/calls/" + body["id"] + "/approve", headers=auth(owner))
        assert peer["call_ready"].wait(5)
        withdrawn = rust_server.delete("/api/services/" + config["id"], headers=auth(owner), timeout=3)
        assert withdrawn.status_code == 200, withdrawn.text
        peer["call_release"].set()
        answer = approving.result()
    assert "synthetic-mcp-secret" not in answer.text and '"number"' not in answer.text, answer.text
    with connection() as db:
        kept = db.execute("SELECT state,status_code,result FROM service_calls WHERE id=%s", (body["id"],)).fetchone()
    # What is not kept says so: nothing reads it as if the service had answered nothing.
    assert (kept["state"], kept["status_code"], list(kept["result"] or {})) == ("completed", 200, ["lumen_answer_not_kept"]), kept
    assert peer["service_writes"] == [{"value": 8}]
    assert "lumen-backend held:" not in (tmp_path / "rust.log").read_text()
