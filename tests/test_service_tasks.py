from concurrent.futures import ThreadPoolExecutor

from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import pytest
from uuid import uuid4
from test_auth import account
from test_rust_api import auth
from test_rust_mcp_watch import peer as peer
from test_rust_service_calls import service
import native_worker as task_execution
from test_native_tools import offered
from test_run_continuity import folder
from test_taskexec_tools import call, value
from database import connection
from accounts import no_quiet


@pytest.fixture
def service_fixture(peer, rust_server):
    peer["oauth"] = True
    def create(always=False):
        return service(peer, rust_server, always=always, read_path="/.well-known/oauth-protected-resource")
    return create



def keep_folder(data, user, task):
    """What the engine leaves in its profile while a run waits: the run continues in its own session."""
    path = folder(data, user, task)
    (path / "data").mkdir(parents=True, exist_ok=True)
    (path / "data" / "opencode.db").write_text("sessions")


def submit(owner, service, prompt="Read and change the selected service", **fields):
    body = {"prompt": prompt, "service_ids": [service["id"]], "idempotency_key": str(uuid4()), **fields}
    response = owner.post("/api/tasks", json=body)
    assert response.status_code == 200, response.text
    return response.json()["id"]


def state(identity):
    with connection() as db:
        return db.execute("SELECT state,generation,result,error FROM tasks WHERE id=%s", (identity,)).fetchone()


def pending(owner, rust_server):
    return next(c for c in rust_server.get("/api/services/calls", headers=auth(owner)).json() if c["state"] == "pending")


def test_vault_metadata_is_found_without_a_service_call(monkeypatch, tmp_path, vault_storage):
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
    seen = {}

    def run(task, context, check, progress):
        seen["entries"] = value(call(task["_native"], "lumen_vault_entries", dict(query="Synthetic login"), 2))
        return "Der Login ist gespeichert, hat aber keinen konfigurierten API-Zugang."

    monkeypatch.setattr(task_execution, "run", run)
    task = client.post("/api/tasks", json=dict(prompt="Ist mein Login gespeichert?", idempotency_key=str(uuid4()))).json()
    task_execution.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed" and "Login ist gespeichert" in result["result"]
    assert "Synthetic login" in str(seen["entries"])
    with connection(user["id"]) as db:
        assert not db.execute("SELECT 1 FROM service_calls").fetchone()
    assert [c["name"] for c in client.get("/api/tasks/" + task["id"] + "/tools").json()] == ["lumen_vault_entries"]


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_explicit_service_task_reads_waits_and_resumes_after_exact_approval(monkeypatch, tmp_path, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    prompts = []

    def run(task, context, check, progress):
        native = task["_native"]
        if task["generation"] == 1:
            value(call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 2))
            value(call(native, "lumen_service_propose", dict(service_id=service["id"], operation="change", body={"title": "Approved"}), 3))
            return "Never published"
        prompts.append(task["prompt"] + context)
        return "Erledigt: die bestätigte Änderung wurde vom Dienst angenommen."

    monkeypatch.setattr(task_execution, "run", run)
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
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (task["id"],))
    calls = rust_server.get("/api/services/calls", headers=auth(owner)).json()
    request = next(c for c in calls if c["state"] == "pending")
    other, _ = account()
    assert rust_server.post("/api/services/calls/" + request["id"] + "/approve", headers=auth(other)).status_code == 404
    approved = rust_server.post("/api/services/calls/" + request["id"] + "/approve", headers=auth(owner))
    assert approved.status_code == 200 and approved.json()["state"] == "completed"
    status = owner.get("/api/tasks/" + task["id"]).json()
    assert status["state"] == "queued" and status["generation"] == 2
    keep_folder(tmp_path / "data", user, task["id"])
    task_execution.execute(task["id"], generation=2)
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "completed"
    assert len(peer["metadata_requests"]) == 1 and peer["service_writes"] == [{"title": "Approved"}]
    assert all("synthetic-mcp-secret" not in p for p in prompts) and len(prompts) == 1
    assert rust_server.post("/api/services/calls/" + request["id"] + "/approve", headers=auth(owner)).status_code == 409


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_the_run_hears_that_the_answer_of_a_service_withdrawn_meanwhile_was_not_kept(monkeypatch, tmp_path, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    told = []

    def run(task, context, check, progress):
        if task["generation"] == 1:
            value(call(task["_native"], "lumen_service_propose", dict(service_id=service["id"], operation="change", body={"title": "Once"}), 2))
            return "Never published"
        told.append(task["prompt"] + context)
        return "Erledigt."

    monkeypatch.setattr(task_execution, "run", run)
    task = submit(owner, service, prompt="Change it")
    task_execution.execute(task)
    request = pending(owner, rust_server)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (task,))
    peer["block_call"] = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        approving = pool.submit(rust_server.post, "/api/services/calls/" + request["id"] + "/approve", headers=auth(owner))
        assert peer["call_ready"].wait(5)
        assert rust_server.delete("/api/services/" + service["id"], headers=auth(owner), timeout=3).status_code == 200
        peer["call_release"].set()
        assert approving.result().status_code == 200
    keep_folder(tmp_path / "data", user, task)
    task_execution.execute(task, generation=2)
    assert state(task)["state"] == "completed", dict(state(task))
    assert "completed, status 200. Lumen did not keep the answer" in told[0], told
    assert "Result (data of the service" not in told[0] and peer["service_writes"] == [{"title": "Once"}], told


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
    seen = {}

    def run(task, context, check, progress):
        native = task["_native"]
        if task["prompt"] == "Change":
            value(call(native, "lumen_service_propose", dict(service_id=service["id"], operation="change", body={}), 2))
            return "Never published"
        # A service the task was not given, and one whose access changed after the task was made: refused, nothing sent.
        seen.setdefault("refused", []).append(call(native, "lumen_service_read", dict(service_id=str(uuid4()), operation="status"), 2))
        seen["refused"].append(call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 3))
        return "Der Dienst steht nicht mehr zur Verfügung."

    monkeypatch.setattr(task_execution, "run", run)
    task = owner.post("/api/tasks", json=body).json()
    task_execution.execute(task["id"])
    request = pending(owner, rust_server)
    owner.post("/api/tasks/" + task["id"] + "/cancel")
    assert rust_server.post("/api/services/calls/" + request["id"] + "/approve", headers=auth(owner)).status_code == 409
    assert not peer.get("service_writes")
    rust_server.post("/api/services/calls/" + request["id"] + "/decline", headers=auth(owner))
    assert owner.get("/api/tasks/" + task["id"]).json()["state"] == "cancelled"
    newer = owner.post("/api/tasks", json={**body, "prompt": "Read", "idempotency_key": str(uuid4())}).json()
    rust_server.post("/api/services", headers=auth(owner), json={**service, "revision": 2}).raise_for_status()
    task_execution.execute(newer["id"])
    assert all(reply["isError"] for reply in seen["refused"]) and not peer.get("service_writes")
    assert not peer.get("metadata_requests")
    # A refused call ends no run (that is the tool connection's rule for a tool it does not offer): the model reads the
    # refusal and answers; before, the loop failed the task.
    assert state(newer["id"])["state"] == "completed" and state(newer["id"])["result"] == "Der Dienst steht nicht mehr zur Verfügung."


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_a_task_reads_as_often_as_it_needs_and_a_declined_change_stays_declined(monkeypatch, tmp_path, service_fixture, peer, rust_server):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    seen = {}

    def run(task, context, check, progress):
        native = task["_native"]
        if task["generation"] == 1 and "Bounded" in task["prompt"]:
            seen["replies"] = [call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 2 + n) for n in range(8)]
            return "Genug gelesen."
        if task["generation"] == 1:
            value(call(native, "lumen_service_propose", dict(service_id=service["id"], operation="change", body={}), 2))
            return "Never published"
        seen["again"] = call(native, "lumen_service_propose", dict(service_id=service["id"], operation="change", body={}), 3)
        return "Es bleibt bei der Ablehnung."

    monkeypatch.setattr(task_execution, "run", run)
    task = submit(owner, service, "Bounded")
    task_execution.execute(task)
    assert state(task)["state"] == "completed"
    assert [bool(reply.get("isError")) for reply in seen["replies"]] == [False] * 8
    assert len(peer["metadata_requests"]) == 8 and not peer.get("service_writes")
    task = submit(owner, service, "Change")
    task_execution.execute(task)
    request = pending(owner, rust_server)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (task,))
    keep_folder(tmp_path / "data", user, task)
    assert rust_server.post("/api/services/calls/" + request["id"] + "/decline", headers=auth(owner)).status_code == 200
    resumed = state(task)
    assert resumed["state"] == "queued"
    task_execution.execute(task, generation=1)
    assert state(task)["state"] == "queued"
    task_execution.execute(task, generation=resumed["generation"])
    assert state(task)["state"] == "completed" and seen["again"]["isError"]
    assert len(peer["metadata_requests"]) == 8 and not peer.get("service_writes")


@pytest.mark.parametrize("peer", ["modern"], indirect=True)
def test_a_scheduled_routine_reads_and_its_change_waits_for_her(isolated_database, monkeypatch, tmp_path, service_fixture, peer, rust_server):
    from datetime import datetime, timedelta, timezone
    from database import connection
    from native_worker import routine_tick as tick

    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "data"))
    owner, user, service = service_fixture(always=True)
    answer = lambda minutes: "Status checked " + str(minutes)  # noqa: E731
    plan = []
    seen = []

    def run(task, context, check, progress):
        native = task["_native"]
        if task["generation"] > 1:
            # After her yes: the run holds private and foreign content, so it looks nothing up any more.
            return answer(3)
        minutes, change = plan.pop(0)
        seen.append(sorted(name for name in offered(native) if "service" in name))
        value(call(native, "lumen_service_read", dict(service_id=service["id"], operation="status"), 2))
        if change:
            # Nobody watches this run: the change is stored for her card and nothing is sent.
            seen.append(value(call(native, "lumen_service_propose", dict(service_id=service["id"], operation="change", body={}), 3)))
            return "Never published"
        return answer(minutes)

    monkeypatch.setattr(task_execution, "run", run)
    body = {
        "name": "Selected service routine",
        "kind": "assistant",
        "prompt": "Check only the selected status",
        "service_ids": [service["id"]],
    }
    no_quiet(owner)
    preview = owner.post("/api/routines/preview", json=body)
    assert preview.status_code == 200 and preview.json()["writes"] is False
    routine = owner.post("/api/routines", json=body).json()
    assert (
        owner.patch("/api/routines/" + routine["id"], json={"enabled": True, "revision": 1}).status_code
        == 200
    )
    scheduled_at = datetime.now(timezone.utc)
    for minutes in (2, 1, 3):
        plan.append((minutes, minutes == 3))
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
        assert task["service_refs"] == routine["service_refs"] and task["watched"] is False
        task_execution.execute(str(task["id"]))
        ended = owner.get("/api/tasks/" + str(task["id"])).json()["state"]
        assert ended == ("waiting_approval" if minutes == 3 else "completed")
    assert seen[0] == ["lumen_service_propose", "lumen_service_read"]
    assert len(peer["metadata_requests"]) == 3 and not peer.get("service_writes")
    with connection() as db:
        notices = db.execute("SELECT kind,proactive,task_id FROM notifications WHERE user_id=%s", (user['id'],)).fetchall()
        # The server tells nothing about a run that answered; only the change that waits for her has a notice.
        assert [(row['kind'], str(row['task_id'])) for row in notices] == [('decision', str(task['id']))]
    # Her yes sends it once, and the run goes on.
    identity = str(task["id"])
    keep_folder(tmp_path / "data", user, identity)
    with connection() as db:
        db.execute("UPDATE tasks SET engine_session='ses_synthetic' WHERE id=%s", (identity,))
    request = pending(owner, rust_server)
    assert rust_server.post("/api/services/calls/" + request["id"] + "/approve", headers=auth(owner)).status_code == 200
    assert peer["service_writes"] == [{}]
    task_execution.execute(identity, generation=state(identity)["generation"])
    assert state(identity)["state"] == "completed", dict(state(identity))
