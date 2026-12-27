"""Actual TLS writes are isolated to the local peer; approval cannot duplicate them."""

from concurrent.futures import ThreadPoolExecutor
import time
from uuid import uuid4

import httpx
import pytest

import tool_dispatch
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_mcp_watch import peer as peer

pytestmark = pytest.mark.usefixtures("isolated_database")


def prepared(peer, *, read=False):
    owner, user = account()
    config = dict(
        id=str(uuid4()),
        title="Native service approval",
        origin=peer["origin"],
        token_secret="synthetic-mcp-secret",
        always_on=True,
        operations=[
            dict(id="change", title="Confirmed update", path="/api/item/1", method="GET" if read else "PATCH")
        ],
    )
    response = owner.post("/api/services", json=config)
    assert response.status_code == 200, response.text
    response = owner.post(
        "/api/tasks",
        json=dict(
            prompt="Perform the confirmed change", service_ids=[config["id"]], idempotency_key=str(uuid4())
        ),
    )
    assert response.status_code == 200, response.text
    with connection() as db:
        task = db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",
            (response.json()["id"],),
        ).fetchone()
    if read:
        # The persisted state if execution stopped between reserving a read and sending it.
        with connection() as db:
            call = db.execute(
                "INSERT INTO service_calls(id,service_id,user_id,data_owner,service_revision,operation,body,task_id,task_generation) SELECT %s,id,user_id,data_owner,revision,'change','{}',%s,%s FROM service_access WHERE id=%s RETURNING *",
                (uuid4(), task["id"], task["generation"], config["id"]),
            ).fetchone()
    else:
        # As a run proposes it: the tool stores the request and the run waits for the person's yes.
        stored = tool_dispatch.invoke(task, "lumen_service_propose", dict(service_id=config["id"], operation="change", body={"value": 7}))
        call = {"id": stored["request"]}
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval',lease_until=NULL WHERE id=%s", (task["id"],))
    # A desktop connected in the browser; the person's yes comes from it with its own key.
    from test_desktop_seat import keyed_device

    device = keyed_device(owner, "Approval receiver", ["tasks", "approvals", "services"])
    return owner, user, config, task, call, device, {"Authorization": "Bearer " + device["seat_token"]}


def path(task, call):
    return f"/bridge/tasks/{task['id']}/approvals/call/{call['id']}"


def test_native_service_failed_read_is_not_reported_as_uncertain_write(peer, rust_server):
    owner, user, config, task, call, device, headers = prepared(peer, read=True)
    result = rust_server.post(path(task, call), headers=headers, json={"allow": True})
    assert result.status_code == 200, result.text
    assert result.json()["state"] == "failed" and result.json()["status_code"] == 405
    assert peer["metadata_requests"] == ["/api/item/1"] and not peer.get("service_writes")


def test_native_service_approval_writes_once_redacts_and_resumes(peer, rust_server):
    owner, user, config, task, call, device, headers = prepared(peer)
    answer = rust_server.post(path(task, call), headers=headers, json={"allow": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["state"] == "completed" and answer.json()["result"]["secret"] == "[redacted]"
    assert answer.json()["result"]["number"] == 12
    assert "synthetic-mcp-secret" not in answer.text
    assert peer["service_writes"] == [{"value": 7}]
    assert rust_server.post(path(task, call), headers=headers, json={"allow": True}).status_code == 409
    assert len(peer["service_writes"]) == 1
    with connection() as db:
        current = db.execute("SELECT state,generation FROM tasks WHERE id=%s", (task["id"],)).fetchone()
        assert current == dict(state="queued", generation=task["generation"] + 1)
        assert (
            db.execute("SELECT queued FROM outbox WHERE task_id=%s", (task["id"],)).fetchone()["queued"]
            is False
        )


def test_native_service_decline_has_no_external_effect_and_needs_capabilities(peer, rust_server):
    owner, user, config, task, call, device, headers = prepared(peer)
    from test_desktop_seat import keyed_device

    limited = keyed_device(owner, "No service permission", ["tasks", "approvals"])
    for secret in (limited["seat_token"], limited["token"]):
        assert (
            rust_server.post(
                path(task, call), headers={"Authorization": "Bearer " + secret}, json={"allow": False}
            ).status_code
            == 403
        )
    # With the services right the device token alone still does not decide: the person's yes needs her key.
    token_only = rust_server.post(
        path(task, call), headers={"Authorization": "Bearer " + device["token"]}, json={"allow": False}
    )
    assert token_only.status_code == 403 and "Schlüssel der Person" in token_only.text, token_only.text
    assert (
        rust_server.post(path({"id": uuid4()}, call), headers=headers, json={"allow": False}).status_code
        == 404
    )
    response = rust_server.post(path(task, call), headers=headers, json={"allow": False})
    assert response.status_code == 200 and response.json() == {"ok": True}, response.text
    assert not peer.get("service_writes")
    with connection() as db:
        assert (
            db.execute("SELECT state FROM service_calls WHERE id=%s", (call["id"],)).fetchone()["state"]
            == "declined"
        )
        assert (
            db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "queued"
        )


@pytest.mark.parametrize("mutation", ["expiry", "revision", "generation", "cancel", "device"])
def test_native_service_changed_authority_never_reaches_peer(peer, rust_server, mutation):
    owner, user, config, task, call, device, headers = prepared(peer)
    with connection() as db:
        if mutation == "expiry":
            db.execute(
                "UPDATE service_calls SET expires=now()-interval '1 second' WHERE id=%s", (call["id"],)
            )
        if mutation == "revision":
            db.execute("UPDATE service_access SET revision=revision+1 WHERE id=%s", (config["id"],))
        if mutation == "generation":
            db.execute("UPDATE tasks SET generation=generation+1 WHERE id=%s", (task["id"],))
        if mutation == "cancel":
            db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s", (task["id"],))
        if mutation == "device":
            db.execute("UPDATE devices SET revoked=true WHERE id=%s", (device["id"],))
    answer = rust_server.post(path(task, call), headers=headers, json={"allow": True})
    assert answer.status_code in (401, 403, 409), answer.text
    assert not peer.get("service_writes")


@pytest.mark.parametrize("failure", ["service_drop", "service_redirect"])
def test_native_service_uncertain_write_is_not_repeated(peer, rust_server, failure):
    owner, user, config, task, call, device, headers = prepared(peer)
    peer[failure] = True
    answer = rust_server.post(path(task, call), headers=headers, json={"allow": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["state"] == "uncertain"
    assert len(peer["service_writes"]) == 1
    assert rust_server.post(path(task, call), headers=headers, json={"allow": True}).status_code == 409
    assert len(peer["service_writes"]) == 1
    assert "/must-not-follow" not in peer.get("metadata_requests", [])


def test_native_service_concurrent_approval_has_one_winner(peer, rust_server):
    owner, user, config, task, call, device, headers = prepared(peer)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(
            pool.map(
                lambda _: rust_server.post(path(task, call), headers=headers, json={"allow": True}), range(2)
            )
        )
    assert sorted(r.status_code for r in answers) == [200, 409], [(r.status_code, r.text) for r in answers]
    assert len(peer["service_writes"]) == 1


def test_a_second_answer_waiting_on_the_request_does_not_deadlock_with_the_settlement(peer, rust_server):
    """The first answer is sending: it holds its request row. A second answer for the same request queues on that
    row. When the first has sent, it settles the request and looks at the task, and the second, now holding the
    request row, looks at the task as well. Both must take the request first and the task second; with the
    task first in the settlement each waited for what the other held (PostgreSQL 40P01) and the request stayed
    `executing` although the service had written."""
    from test_desktop_seat import keyed_device

    owner, user, config, task, call, device, headers = prepared(peer)
    other = keyed_device(owner, "Second receiver", ["tasks", "approvals", "services"])
    second = {"Authorization": "Bearer " + other["seat_token"]}
    for repetition in range(6):
        if repetition:
            owner, user, config, task, call, device, headers = prepared(peer)
            other = keyed_device(owner, "Second receiver", ["tasks", "approvals", "services"])
            second = {"Authorization": "Bearer " + other["seat_token"]}
        writes = len(peer.get("service_writes", []))
        peer["call_ready"].clear(), peer["call_release"].clear()
        peer["block_call"] = True
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(rust_server.post, path(task, call), headers=headers, json={"allow": True})
            assert peer["call_ready"].wait(10)
            again = pool.submit(rust_server.post, path(task, call), headers=second, json={"allow": True})
            time.sleep(0.4)  # the second answer waits for the request row
            peer["call_release"].set()
            answers = [first.result(40), again.result(40)]
        peer["block_call"] = False
        assert [answer.status_code for answer in answers] == [200, 409], [(a.status_code, a.text) for a in answers]
        assert len(peer["service_writes"]) == writes + 1
        with connection() as db:
            state = db.execute("SELECT c.state AS call,t.state AS task,t.generation FROM service_calls c JOIN tasks t ON t.id=c.task_id WHERE c.id=%s", (call["id"],)).fetchone()
        assert state == dict(call="completed", task="queued", generation=task["generation"] + 1)


def test_native_service_finishes_after_receiving_client_disconnects(peer, rust_server):
    owner, user, config, task, call, device, headers = prepared(peer)
    peer["block_call"] = True
    try:
        with pytest.raises(httpx.ReadTimeout):
            rust_server.post(path(task, call), headers=headers, json={"allow": True}, timeout=0.2)
        assert peer["call_ready"].wait(2)
    finally:
        peer["call_release"].set()
    end = time.monotonic() + 3
    while True:
        with connection() as db:
            state = db.execute("SELECT state FROM service_calls WHERE id=%s", (call["id"],)).fetchone()[
                "state"
            ]
        if state == "completed":
            break
        assert time.monotonic() < end, state
        time.sleep(0.02)
    assert len(peer["service_writes"]) == 1


@pytest.mark.parametrize("route", ["web", "device"])
def test_a_stop_while_the_service_answers_keeps_the_answer_of_the_change_that_was_made(peer, rust_server, route):
    owner, user, config, task, call, device, headers = prepared(peer)
    peer["block_call"] = True
    url, who, sent = ((f"/api/services/calls/{call['id']}/approve", auth(owner), {}) if route == "web"
                      else (path(task, call), headers, {"json": {"allow": True}}))
    with ThreadPoolExecutor(max_workers=1) as pool:
        approving = pool.submit(rust_server.post, url, headers=who, **sent)
        assert peer["call_ready"].wait(5)
        stopped = owner.post(f"/api/tasks/{task['id']}/cancel")
        assert stopped.status_code == 200, stopped.text
        peer["call_release"].set()
        answer = approving.result()
    assert answer.status_code == 200 and (answer.json()["result"] or {}).get("number") == 12, answer.text
    with connection() as db:
        kept = db.execute("SELECT state,result->>'number' AS number FROM service_calls WHERE id=%s", (call["id"],)).fetchone()
        assert db.execute("SELECT state FROM tasks WHERE id=%s", (task["id"],)).fetchone()["state"] == "cancelled"
    assert (kept["state"], kept["number"]) == ("completed", "12"), kept
    assert peer["service_writes"] == [{"value": 7}]
