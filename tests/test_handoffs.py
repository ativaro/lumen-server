import pytest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from fastapi.testclient import TestClient
from server.app import app
from server.db import connection
from server.task_execution import execute
from native_worker import recover_expired
from test_auth import account


@pytest.fixture(autouse=True)
def scripted_worker(monkeypatch):
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')


def test_checkpoint_generation_fences_replay_pause_and_expiry(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    stranger, _ = account()
    device = owner.post("/api/devices", json={"name": "Desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    monkeypatch.setattr("server.task_execution.respond", lambda *args: '{"action":"answer","text":"First result"}')
    task = owner.post(
        "/api/tasks",
        json=dict(
            prompt="Synthetic handoff", idempotency_key=str(uuid4())
        ),
    ).json()
    path = "/api/tasks/" + task["id"]
    bridge = "/bridge/tasks/" + task["id"]
    execute(task["id"])
    task = owner.get(path).json()
    artifact = task["artifact_id"]
    body = dict(
        revision=task["revision"],
        target=device["id"],
        checkpoint="Continue the synthetic report",
        idempotency_key=str(uuid4()),
    )
    assert stranger.post(path + "/handoff", json=body).status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: owner.post(path + "/handoff", json=body), range(2)))
    assert all(r.status_code == 200 for r in replies)
    assert replies[0].json()["id"] == replies[1].json()["id"]
    assert owner.post(path + "/handoff", json={**body, "checkpoint": "changed"}).status_code == 409
    waiting = native.get(bridge + "/handoff").json()
    version = dict(generation=waiting["generation"], revision=waiting["revision"])
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: native.post(bridge + "/claim", json=version), range(2)))
    assert sorted(r.status_code for r in replies) == [200, 409]
    claimed = next(r.json() for r in replies if r.status_code == 200)
    version = {k: claimed[k] for k in ("generation", "revision")}
    assert native.post(bridge + "/lease", json=version).status_code == 200
    assert (
        native.post(bridge + "/complete", json={**version, "generation": 1, "result": "Stale"}).status_code
        == 409
    )
    owner.post(path + "/pause")
    assert native.post(bridge + "/complete", json={**version, "result": "Late"}).status_code == 409
    assert native.post(bridge + "/lease", json=version).status_code == 409
    assert native.post(bridge + "/paused", json=version).status_code == 200
    paused = owner.get(path).json()
    assert paused["state"] == "paused"
    transfer = dict(
        revision=paused["revision"],
        target="server",
        checkpoint="Return to server",
        idempotency_key=str(uuid4()),
    )
    assert owner.post(path + "/handoff", json=transfer).status_code == 200
    execute(task["id"], generation=1)
    assert owner.get(path).json()["state"] == "queued"
    assert native.post(bridge + "/complete", json={**version, "result": "Late"}).status_code == 409
    execute(task["id"], generation=3)
    finished = owner.get(path).json()
    assert finished["state"] == "completed" and finished["artifact_id"] != artifact
    assert owner.get("/api/files/" + artifact + "/content").status_code == 200
    assert len(owner.get(path + "/handoffs").json()) == 2
    assert (
        owner.post(
            path + "/handoff",
            json={**body, "revision": finished["revision"], "idempotency_key": str(uuid4())},
        ).status_code
        == 200
    )
    waiting = native.get(bridge + "/handoff").json()
    claimed = native.post(bridge + "/claim", json={k: waiting[k] for k in ("generation", "revision")}).json()
    version = {k: claimed[k] for k in ("generation", "revision")}
    with connection() as db:
        db.execute("UPDATE tasks SET lease_until=now()-interval '1 second' WHERE id=%s", (task["id"],))
        recover_expired(db)
    assert native.post(bridge + "/complete", json={**version, "result": "Late"}).status_code == 409
    assert owner.get(path).json()["state"] == "interrupted"
    final = owner.get(path).json()
    assert (
        owner.post(
            path + "/handoff",
            json={**transfer, "revision": final["revision"], "idempotency_key": str(uuid4())},
        ).status_code
        == 200
    )
    execute(task["id"], generation=5)
    final = owner.get(path).json()
    assert (
        owner.post(
            path + "/handoff", json={**body, "revision": final["revision"], "idempotency_key": str(uuid4())}
        ).status_code
        == 409
    )


def test_desktop_completion_artifact_and_revoked_device(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    owner, user = account()
    device = owner.post("/api/devices", json={"name": "Desktop"}).json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    task = owner.post(
        "/api/tasks",
        json=dict(
            prompt="Selected context",
            target=device["id"],
            idempotency_key=str(uuid4()),
        ),
    ).json()
    bridge = "/bridge/tasks/" + task["id"]
    claimed = native.post(bridge + "/claim", json=dict(generation=1, revision=task["revision"])).json()
    body = {k: claimed[k] for k in ("generation", "revision")}
    body["result"] = "Native result"
    assert native.post(bridge + "/complete", json=body).status_code == 200
    assert native.post(bridge + "/complete", json=body).json()["replayed"]
    finished = owner.get("/api/tasks/" + task["id"]).json()
    assert b"Native result" in owner.get("/api/files/" + finished["artifact_id"] + "/content").content
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["backup"]})
    assert native.get(bridge + "/handoff").status_code == 403


pytestmark = pytest.mark.usefixtures("isolated_database")
