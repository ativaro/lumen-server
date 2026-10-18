import json
from uuid import uuid4
from test_service_access import setup_service, SECRET
from test_auth import account
from server import worker, service_access as broker


def test_explicit_service_task_reads_waits_and_resumes_after_exact_approval(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    owner, user, service = setup_service(monkeypatch, always=True)
    sent = []
    prompts = []

    def send(cfg, op, body):
        sent.append(op["method"])
        return 200, {"status": "ok"}

    monkeypatch.setattr(broker, "send", send)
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

    monkeypatch.setattr(worker, "respond", respond)
    body = {
        "prompt": "Read and change the selected service",
        "service_ids": [service["id"]],
        "idempotency_key": str(uuid4()),
    }
    task = owner.post("/api/tasks", json=body).json()
    assert owner.post("/api/tasks", json=body).json()["id"] == task["id"]
    worker.execute(task["id"])
    status = owner.get("/api/tasks/" + task["id"]).json()
    assert status["state"] == "waiting_approval" and sent == ["GET"]
    calls = owner.get("/api/services/calls").json()
    pending = next(c for c in calls if c["state"] == "pending")
    other, _ = account()
    assert other.post("/api/services/calls/" + pending["id"] + "/approve").status_code == 404
    approved = owner.post("/api/services/calls/" + pending["id"] + "/approve")
    assert approved.status_code == 200 and approved.json()["state"] == "completed"
    status = owner.get("/api/tasks/" + task["id"]).json()
    assert status["state"] == "queued" and status["generation"] == 2
    worker.execute(task["id"], generation=2)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    assert sent == ["GET", "PATCH"] and all(SECRET not in p for p in prompts)
    assert owner.post("/api/services/calls/" + pending["id"] + "/approve").status_code == 409


def test_cancel_revision_and_scope_reject_service_actions(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    owner, user, service = setup_service(monkeypatch)
    body = {
        "prompt": "Change",
        "service_ids": [service["id"]],
        "idempotency_key": str(uuid4()),
    }
    assert owner.post("/api/tasks", json=body).status_code == 403
    service["always_on"] = True
    assert owner.post("/api/services", json={**service, "revision": 1}).status_code == 200
    sent = []
    monkeypatch.setattr(broker, "send", lambda *a: sent.append(a) or (200, {}))
    monkeypatch.setattr(
        worker,
        "respond",
        lambda *a: json.dumps(
            {"action": "call", "service_id": service["id"], "operation": "change", "body": {}}
        ),
    )
    task = owner.post("/api/tasks", json=body).json()
    worker.execute(task["id"])
    pending = next(c for c in owner.get("/api/services/calls").json() if c["state"] == "pending")
    owner.post("/api/tasks/" + task["id"] + "/cancel")
    assert owner.post("/api/services/calls/" + pending["id"] + "/approve").status_code == 409
    assert sent == []
    owner.post("/api/services/calls/" + pending["id"] + "/decline")
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    newer = owner.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).json()
    owner.post("/api/services", json={**service, "revision": 2})
    worker.execute(newer["id"])
    assert owner.get("/api/tasks/" + newer["id"]).json()["state"] == "failed" and sent == []
    task = owner.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).json()
    monkeypatch.setattr(
        worker,
        "respond",
        lambda *a: json.dumps({"action": "call", "service_id": str(uuid4()), "operation": "status"}),
    )
    worker.execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed" and sent == []


def test_model_budget_and_rejected_write_are_hard_limits(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    owner, user, service = setup_service(monkeypatch, always=True)
    sent = []
    monkeypatch.setattr(broker, "send", lambda cfg, op, body: sent.append(op["method"]) or (200, {}))
    response = {"action": "call", "service_id": service["id"], "operation": "status"}
    monkeypatch.setattr(worker, "respond", lambda *a: json.dumps(response))
    body = {
        "prompt": "Bounded",
        "service_ids": [service["id"]],
        "idempotency_key": str(uuid4()),
    }
    task = owner.post("/api/tasks", json=body).json()
    worker.execute(task["id"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert sent == ["GET"] * 6
    response["operation"] = "change"
    task = owner.post("/api/tasks", json={**body, "idempotency_key": str(uuid4())}).json()
    worker.execute(task["id"])
    pending = next(c for c in owner.get("/api/services/calls").json() if c["state"] == "pending")
    assert owner.post("/api/services/calls/" + pending["id"] + "/decline").status_code == 200
    resumed = owner.get("/api/tasks/" + task["id"]).json()
    assert resumed["state"] == "queued"
    worker.execute(task["id"], generation=1)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "queued"
    worker.execute(task["id"], generation=resumed["generation"])
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "failed"
    assert sent == ["GET"] * 6


def test_service_routine_keeps_findings_stable_and_cannot_write(isolated_database, monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    from server.db import connection
    from server.routines import tick
    from test_storage import configure

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("LUMEN_SERVICE_KEY_FILE", str(tmp_path / "key"))
    owner, user, service = setup_service(monkeypatch, always=True)
    # Explicit bounded test store: production's 10GiB reserve cannot fit a 1GiB test tmpfs.
    target = configure(owner, user, monkeypatch, tmp_path, 'filesystem')
    owner.put('/api/storage/targets/' + target + '/limits', json={
        'budget_bytes': 16 * 1024**2, 'reserve_bytes': 0, 'reserve_percent': 0,
    }).raise_for_status()
    owner.put('/api/storage/classes/app_data', json={'target_id': target}).raise_for_status()
    sent = []
    decisions = []
    monkeypatch.setattr(
        broker, "send", lambda cfg, op, body: sent.append(op["method"]) or (200, {"value": 90})
    )
    monkeypatch.setattr(worker, "respond", lambda *a: json.dumps(decisions.pop(0)))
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
        worker.execute(str(task["id"]))
        state = owner.get("/api/tasks/" + str(task["id"])).json()["state"]
        assert state == ("failed" if minutes == 3 else "completed")
    assert sent == ["GET", "GET"]
    with connection() as db:
        assert (
            db.execute("SELECT count(*) AS n FROM notifications WHERE user_id=%s", (user["id"],)).fetchone()[
                "n"
            ]
            == 1
        )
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
