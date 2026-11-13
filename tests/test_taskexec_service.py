"""Delegated service operations of a native task run: read, wait for approval, resume."""
import json
from uuid import uuid4

import pytest

import native_worker
from server.db import connection
from test_auth import account
from test_rust_api import auth
from test_rust_mcp_watch import peer as peer  # noqa: F401  (fixture)
from test_service_tasks import service_fixture as service_fixture  # noqa: F401  (fixture)


def state(identity):
    with connection() as db:
        return db.execute("SELECT state,generation,result,error FROM tasks WHERE id=%s", (identity,)).fetchone()


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_service_task_reads_waits_for_approval_and_resumes(monkeypatch, isolated_database, service_fixture, peer, rust_server):
    owner, user, service = service_fixture(always=True)
    prompts = []
    replies = iter([
        {"action": "call", "service_id": service["id"], "operation": "status"},
        {"action": "call", "service_id": service["id"], "operation": "change", "body": {"title": "Approved"}},
        {"action": "answer", "text": "Erledigt: die bestätigte Änderung wurde vom Dienst angenommen."},
    ])

    def respond(task, context, check, *_):
        check()
        assert "_native" not in task and task["_service_schema"]["anyOf"]
        prompts.append(task["_service_protocol"] + context)
        return json.dumps(next(replies))

    monkeypatch.setattr(native_worker, "respond", respond)
    body = {"prompt": "Read and change the selected service", "service_ids": [service["id"]], "idempotency_key": str(uuid4())}
    task = owner.post("/api/tasks", json=body).json()
    with connection() as db:
        db.execute("UPDATE tasks SET tools_enabled=false WHERE id=%s", (task["id"],))
    assert native_worker.step(f"execute:{task['id']}:1") == {"ran": "native"}
    # The read ran, the write only exists as a pending approval.
    assert state(task["id"])["state"] == "waiting_approval"
    assert len(peer["metadata_requests"]) == 1 and not peer.get("service_writes")
    with connection() as db:
        notice = db.execute("SELECT kind,origin FROM notifications WHERE user_id=%s AND source_key=%s",
                            (user["id"], "task-approval:" + task["id"])).fetchone()
    assert notice["kind"] == "decision" and notice["origin"]["kind"] == "service_call"
    pending = next(c for c in rust_server.get("/api/services/calls", headers=auth(owner)).json() if c["state"] == "pending")
    approved = rust_server.post("/api/services/calls/" + pending["id"] + "/approve", headers=auth(owner))
    assert approved.status_code == 200 and approved.json()["state"] == "completed"
    assert state(task["id"])["generation"] == 2
    assert native_worker.step(f"execute:{task['id']}:2") == {"ran": "native"}
    done = state(task["id"])
    assert done["state"] == "completed", done["error"]
    assert done["result"].startswith("Erledigt") and peer["service_writes"] == [{"title": "Approved"}]
    assert "Service call history (data):" in prompts[-1] and all("synthetic-mcp-secret" not in prompt for prompt in prompts)


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_undelegated_choices_and_invalid_decisions_dispatch_nothing(monkeypatch, isolated_database, service_fixture, peer, rust_server):
    owner, user, service = service_fixture(always=True)
    replies = []

    def respond(task, context, check, *_):
        return replies.pop(0)

    monkeypatch.setattr(native_worker, "respond", respond)

    def run(reply):
        replies.append(reply)
        body = {"prompt": "Use the service", "service_ids": [service["id"]], "idempotency_key": str(uuid4())}
        task = owner.post("/api/tasks", json=body).json()
        with connection() as db:
            db.execute("UPDATE tasks SET tools_enabled=false WHERE id=%s", (task["id"],))
        assert native_worker.step(f"execute:{task['id']}:1") == {"ran": "native"}
        return state(task["id"])

    foreign = run(json.dumps({"action": "call", "service_id": str(uuid4()), "operation": "status"}))
    assert (foreign["state"], foreign["error"]) == ("failed", "Das Modell hat einen nicht freigegebenen Dienst gewählt.")
    invalid = run("not a decision")
    assert invalid["state"] == "failed" and invalid["error"].startswith("Das Modell hat keine gültige Dienstentscheidung")
    assert not peer.get("service_writes") and not peer.get("metadata_requests")
