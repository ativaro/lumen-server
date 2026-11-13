from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
import pytest
from uuid import uuid4
from test_auth import account
from test_rust_api import auth
from test_rust_mcp_watch import peer as peer
from test_rust_service_calls import service
import native_worker as task_execution
from server.db import connection


@pytest.fixture
def service_fixture(peer, rust_server):
    peer["oauth"] = True
    def create(always=False):
        return service(peer, rust_server, always=always, read_path="/.well-known/oauth-protected-resource")
    return create


def test_invalid_service_choice_can_recover_to_vault_metadata_without_a_service_call(monkeypatch, tmp_path, vault_storage):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # Exercise the explicit structured fallback.
    client, user = account()
    version = str(uuid4())
    uploaded = client.post("/api/vault/personal/versions/" + version,
                content=bytes.fromhex("03d9a29a67fb4bb501000400") + b"fixture")
    assert uploaded.status_code == 200, uploaded.text
    entry = dict(id="published-login-reference", title="Synthetic login", kind="login", origin="")
    client.put("/api/vault/assistant/catalogue",
               json=dict(scope="personal", version_id=version, entries=[entry])).raise_for_status()
    # Set after the native owner started: its Vault volume check compares against the data partition.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    replies = iter([
        dict(action="call", service_id=str(uuid4()), operation="status", body={}),
        dict(action="tool", tool="lumen_vault_entries", arguments=dict(query="Synthetic login")),
        dict(action="answer", text="Der Login ist gespeichert, hat aber keinen konfigurierten API-Zugang."),
    ])
    protocols = []
    def respond(task, *args):
        protocols.append(task["_service_protocol"])
        return json.dumps(next(replies))
    monkeypatch.setattr(task_execution, "respond", respond)
    task = client.post("/api/tasks", json=dict(prompt="Ist mein Login gespeichert?", idempotency_key=str(uuid4()))).json()
    task_execution.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed" and "Login ist gespeichert" in result["result"]
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM service_calls").fetchone()
    assert "service_not_delegated" in protocols[1]
    assert [c["name"] for c in client.get("/api/tasks/" + task["id"] + "/tools").json()] == ["lumen_vault_entries"]


def test_invalid_service_recovery_is_bounded_and_never_dispatches(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # Exercise the explicit structured fallback.
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, _ = account()
    decisions = []
    def respond(*args):
        decisions.append(True)
        return json.dumps(dict(action="call", service_id=str(uuid4()), operation="status"))
    monkeypatch.setattr(task_execution, "respond", respond)
    task = client.post("/api/tasks", json=dict(prompt="Check my saved login", idempotency_key=str(uuid4()))).json()
    task_execution.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "failed" and len(decisions) == 3
    assert client.get("/api/tasks/" + task["id"] + "/tools").json() == []


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_explicit_service_task_reads_waits_and_resumes_after_exact_approval(monkeypatch, tmp_path, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    prompts = []
    replies = iter(
        [
            {"action": "call", "service_id": service["id"], "operation": "status"},
            {
                "action": "call",
                "service_id": service["id"],
                "operation": "change",
                "body": {"title": "Approved"},
            },
            {"action": "answer", "text": "Erledigt: die bestätigte Änderung wurde vom Dienst angenommen."},
        ]
    )

    def respond(task, context, *args):
        prompts.append(task["_service_protocol"] + context)
        return json.dumps(next(replies))

    monkeypatch.setattr(task_execution, "respond", respond)
    body = {
        "prompt": "Read and change the selected service",
        "service_ids": [service["id"]],
        "idempotency_key": str(uuid4()),
    }
    task = owner.post("/api/tasks", json=body).json()
    assert owner.post("/api/tasks", json=body).json()["id"] == task["id"]
    task_execution.execute(task["id"])
    status = owner.get("/api/tasks/" + task["id"]).json()
    assert status["state"] == "waiting_approval" and len(peer["metadata_requests"]) == 1 and not peer.get("service_writes")
    calls = rust_server.get("/api/services/calls", headers=auth(owner)).json()
    pending = next(c for c in calls if c["state"] == "pending")
    other, _ = account()
    assert rust_server.post("/api/services/calls/" + pending["id"] + "/approve", headers=auth(other)).status_code == 404
    approved = rust_server.post("/api/services/calls/" + pending["id"] + "/approve", headers=auth(owner))
    assert approved.status_code == 200 and approved.json()["state"] == "completed"
    status = owner.get("/api/tasks/" + task["id"]).json()
    assert status["state"] == "queued" and status["generation"] == 2
    task_execution.execute(task["id"], generation=2)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    assert len(peer["metadata_requests"]) == 1 and peer["service_writes"] == [{"title": "Approved"}]
    assert all("synthetic-mcp-secret" not in p for p in prompts)
    assert rust_server.post("/api/services/calls/" + pending["id"] + "/approve", headers=auth(owner)).status_code == 409


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_cancel_revision_and_scope_reject_service_actions(monkeypatch, tmp_path, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture()
    body = {
        "prompt": "Change",
        "service_ids": [service["id"]],
        "idempotency_key": str(uuid4()),
    }
    assert owner.post("/api/tasks", json=body).status_code == 403
    service["always_on"] = True
    assert rust_server.post("/api/services", headers=auth(owner), json={**service, "revision": 1}).status_code == 200
    monkeypatch.setattr(task_execution,
        "respond",
        lambda *a: json.dumps(
            {"action": "call", "service_id": service["id"], "operation": "change", "body": {}}
        ),
    )
    task = owner.post("/api/tasks", json=body).json()
    task_execution.execute(task["id"])
    pending = next(c for c in rust_server.get("/api/services/calls", headers=auth(owner)).json() if c["state"] == "pending")
    owner.post("/api/tasks/" + task["id"] + "/cancel")
    assert rust_server.post("/api/services/calls/" + pending["id"] + "/approve", headers=auth(owner)).status_code == 409
    assert not peer.get("service_writes")
    rust_server.post("/api/services/calls/" + pending["id"] + "/decline", headers=auth(owner))
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    newer = owner.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).json()
    rust_server.post("/api/services", headers=auth(owner), json={**service, "revision": 2}).raise_for_status()
    task_execution.execute(newer["id"])
    assert owner.get("/api/tasks/" + newer["id"]).json()["state"] == "failed" and not peer.get("service_writes")
    task = owner.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).json()
    monkeypatch.setattr(task_execution,
        "respond",
        lambda *a: json.dumps({"action": "call", "service_id": str(uuid4()), "operation": "status"}),
    )
    task_execution.execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed" and not peer.get("service_writes")


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_model_budget_and_rejected_write_are_hard_limits(monkeypatch, tmp_path, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    response = {"action": "call", "service_id": service["id"], "operation": "status"}
    monkeypatch.setattr(task_execution, "respond", lambda *a: json.dumps(response))
    body = {
        "prompt": "Bounded",
        "service_ids": [service["id"]],
        "idempotency_key": str(uuid4()),
    }
    task = owner.post("/api/tasks", json=body).json()
    task_execution.execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert len(peer["metadata_requests"]) == 6 and not peer.get("service_writes")
    response["operation"] = "change"
    task = owner.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).json()
    task_execution.execute(task["id"])
    pending = next(c for c in rust_server.get("/api/services/calls", headers=auth(owner)).json() if c["state"] == "pending")
    assert rust_server.post("/api/services/calls/" + pending["id"] + "/decline", headers=auth(owner)).status_code == 200
    resumed = owner.get("/api/tasks/" + task["id"]).json()
    assert resumed["state"] == "queued"
    task_execution.execute(task["id"], generation=1)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "queued"
    task_execution.execute(task["id"], generation=resumed["generation"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert len(peer["metadata_requests"]) == 6 and not peer.get("service_writes")


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_service_routine_keeps_findings_stable_and_cannot_write(isolated_database, monkeypatch, tmp_path, service_fixture, peer):
    from datetime import datetime, timedelta, timezone
    from server.db import connection
    from native_worker import routine_tick as tick

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    decisions = []
    monkeypatch.setattr(task_execution, "respond", lambda *a: json.dumps(decisions.pop(0)))
    body = {
        "name": "Selected service routine",
        "kind": "assistant",
        "prompt": "Check only the selected status",
        "service_ids": [service["id"]],
        "quiet_start": 0,
        "quiet_end": 0,
    }
    preview = owner.post("/api/routines/preview", json=body)
    assert preview.status_code == 200 and preview.json()["writes"] is False
    routine = owner.post("/api/routines", json=body).json()
    assert (
        owner.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": 1}).status_code
        == 200
    )
    scheduled_at = datetime.now(timezone.utc)
    for minutes in (2, 1, 3):
        decisions.extend(
            [
                {
                    "action": "call",
                    "service_id": service["id"],
                    "operation": "change" if minutes == 3 else "status",
                },
                {
                    "action": "answer",
                    "text": json.dumps(
                        {
                            "summary": "Status checked",
                            "findings": [
                                {
                                    "key": "service-high",
                                    "title": "Needs attention " + str(minutes),
                                    "detail": "value high",
                                    "due": None,
                                }
                            ],
                        }
                    ),
                },
            ]
        )
        with connection() as db:
            db.execute(
                "UPDATE routines SET next_run=%s WHERE id=%s",
                (scheduled_at - timedelta(minutes=minutes), routine["id"]),
            )
        tick(scheduled_at)
        with connection() as db:
            task = db.execute(
                "SELECT * FROM tasks WHERE routine_id=%s ORDER BY created DESC LIMIT 1", (routine["id"],)
            ).fetchone()
        assert task["service_refs"] == routine["service_refs"]
        task_execution.execute(str(task["id"]))
        state = owner.get("/api/tasks/" + str(task["id"])).json()["state"]
        assert state == ("failed" if minutes == 3 else "completed")
    assert len(peer["metadata_requests"]) == 2 and not peer.get("service_writes")
    with connection() as db:
        notices = db.execute("SELECT kind,proactive,task_id FROM notifications WHERE user_id=%s", (user['id'],)).fetchall()
        assert len(notices) == 2
        assert sum(row['proactive'] for row in notices) == 1
        assert [str(row['task_id']) for row in notices if row['kind'] == 'problem'] == [str(task['id'])]
        assert (
            db.execute(
                "SELECT count(*) AS n FROM service_calls WHERE user_id=%s AND operation=%s",
                (user["id"], "change"),
            ).fetchone()["n"]
            == 0
        )


def test_service_decision_schema_binds_operation_body_and_identity():
    from jsonschema import Draft202012Validator
    from server.service_tasks import decision_schema

    identity = str(uuid4())
    schema = decision_schema(
        [
            {
                "id": identity,
                "operations": [
                    {"id": "read", "method": "GET"},
                    {"id": "write", "method": "PATCH"},
                ],
            }
        ]
    )
    validator = Draft202012Validator(schema)
    assert schema["properties"]["action"]["enum"] == ["answer", "call"]
    assert decision_schema([])["properties"]["action"]["enum"] == ["answer"]
    assert decision_schema([], [{"name": "read", "inputSchema": {"type": "object"}}])["properties"]["action"]["enum"] == ["answer", "tool"]
    valid = {"action": "call", "service_id": identity, "operation": "read", "body": {}}
    validator.validate(valid)
    validator.validate({**valid, "operation": "write", "body": {"title": "Changed"}})
    validator.validate({"action": "answer", "text": "Done"})
    for bad in (
        {"action": "answer"},
        {**valid, "body": {"title": "Changed"}},
        {**valid, "service_id": str(uuid4())},
        {**valid, "operation": "arbitrary"},
    ):
        assert not validator.is_valid(bad)
