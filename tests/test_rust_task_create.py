"""Native task admission and continuation use durable intents, not model invocations."""
from concurrent.futures import ThreadPoolExecutor
import time
from uuid import uuid4

import pytest

from server import jobs
from server.data_ownership import DataOwner
from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


def body(**changes):
    return {"prompt": "Eine synthetische Aufgabe", "idempotency_key": str(uuid4()), **changes}


@pytest.mark.parametrize("kind", ["assistant", "summary", "backup_check", "text_transform"])
def test_native_basic_task_and_original_receipt(rust_server, kind):
    owner, user = account()
    request = body(kind=kind)
    response = rust_server.post("/api/tasks", headers=auth(owner), json=request)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["kind"] == kind and task["state"] == "queued"
    assert task["conversation_id"] == task["id"]
    assert task["tools_enabled"] == (kind == "assistant")
    expected = jobs.NewTask(**request, data_owner=DataOwner(user["id"], None))
    assert task["request_hash"] == jobs.request_fingerprint(expected)
    assert rust_server.get("/api/tasks/" + task["id"], headers=auth(owner)).json() == task
    assert rust_server.post("/api/tasks", headers=auth(owner), json=request).json() == task
    changed = {**request, "prompt": "Ein anderes Ziel"}
    assert rust_server.post("/api/tasks", headers=auth(owner), json=changed).status_code == 409
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s", (task["id"],)).fetchone()["n"] == 1


def test_native_concurrent_retries_create_one_task_and_one_event(rust_server):
    owner, user = account()
    request = body()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: rust_server.post("/api/tasks", headers=auth(owner), json=request), range(6)))
    assert all(r.status_code == 200 for r in results), [(r.status_code, r.text) for r in results]
    assert len({r.json()["id"] for r in results}) == 1
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s AND idempotency_key=%s", (user["id"], request["idempotency_key"])).fetchone()["n"] == 1
        assert db.execute("SELECT count(*) AS n FROM events WHERE kind='task.created' AND payload->>'id'=%s", (results[0].json()["id"],)).fetchone()["n"] == 1


def test_native_parent_continuity_and_one_successor(rust_server):
    owner, _ = account()
    first = owner.post("/api/tasks", json=body(persona_choice="challenger")).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='A synthetic answer' WHERE id=%s", (first["id"],))
    request = body(parent_id=first["id"])
    response = rust_server.post("/api/tasks", headers=auth(owner), json=request)
    assert response.status_code == 200, response.text
    child = response.json()
    assert child["parent_id"] == first["id"] and child["conversation_id"] == first["conversation_id"]
    assert child["persona_choice"] == "challenger"
    assert rust_server.post("/api/tasks", headers=auth(owner), json=request).json()["id"] == child["id"]
    assert rust_server.post("/api/tasks", headers=auth(owner), json=body(parent_id=first["id"])).status_code == 409
    other, _ = account()
    assert rust_server.post("/api/tasks", headers=auth(other), json=body(parent_id=first["id"])).status_code == 404


def test_native_running_parent_cannot_be_continued(rust_server):
    owner, _ = account()
    first = owner.post("/api/tasks", json=body()).json()
    response = rust_server.post("/api/tasks", headers=auth(owner), json=body(parent_id=first["id"]))
    assert response.status_code == 409, response.text


@pytest.mark.parametrize("changes", [{"prompt":""}, {"prompt":"x"*20001}, {"idempotency_key":""}, {"idempotency_key":"x"*129}, {"kind":"invented"}, {"persona_choice":"invented"}, {"extra":"field"}, {"data_owner":[str(uuid4()),None]}])
def test_native_task_input_rejected_without_mutation(rust_server, changes):
    owner, user = account()
    response = rust_server.post("/api/tasks", headers=auth(owner), json=body(**changes))
    assert response.status_code == 422, response.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s", (user["id"],)).fetchone()["n"] == 0


def test_native_task_admission_requires_auth_csrf_and_current_device(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_desktop_app_session import connect

    owner, _, mobile, device = paired_mobile()
    assert rust_server.post("/api/tasks", headers={"Origin":"http://testserver"}, json=body()).status_code == 401
    assert rust_server.post("/api/tasks", headers={"Cookie":auth(owner)["Cookie"]}, json=body()).status_code == 403
    response = rust_server.post("/api/tasks", headers=auth(mobile), json=body())
    assert response.status_code == 200, response.text
    assert owner.delete("/api/devices/" + str(device)).status_code == 200
    assert rust_server.post("/api/tasks", headers=auth(mobile), json=body()).status_code == 401
    *_, desktop, _, _ = connect()
    assert rust_server.post("/api/tasks", headers=auth(desktop), json=body()).status_code == 403


def test_native_competing_followups_do_not_upgrade_shared_locks_out_of_order(rust_server):
    owner, user = account()
    first = owner.post("/api/tasks", json=body()).json()
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Done' WHERE id=%s", (first["id"],))
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
            pending = [pool.submit(rust_server.post,"/api/tasks",headers=auth(owner),json=body(parent_id=first["id"]),timeout=6) for _ in range(2)]
            deadline = time.monotonic()+3
            while True:
                with connection() as db:
                    waiting = db.execute("SELECT count(*) AS n FROM pg_stat_activity WHERE datname=current_database() AND wait_event='advisory' AND query LIKE 'SELECT pg_advisory_xact_lock(hashtextextended%' ").fetchone()["n"]
                if waiting==2:
                    break
                assert time.monotonic()<deadline, "Both requests did not reach the admission lock"
                time.sleep(.02)
        results = [p.result(timeout=6) for p in pending]
    assert sorted(r.status_code for r in results)==[200,409], [(r.status_code,r.text) for r in results]
