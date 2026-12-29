"""Per-task model choice uses the current native catalogue without inference."""
from uuid import uuid4

import native_worker
import task_oracle as jobs
from database import DataOwner, connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_provider_models import runtime as runtime, configured
from test_rust_task_create import body
from test_taskexec import submit


def test_native_task_model_is_selected_explicitly_and_fingerprinted(runtime):
    client,_=runtime
    owner,user=configured()
    request=body(model="other/two")
    response=client.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    assert response.json()["model"]=="other/two"
    assert response.json()["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))


def test_native_task_unknown_or_malformed_model_is_rejected(runtime):
    client,_=runtime
    owner,_=configured()
    for model,status in [("not-a-model",422),("fixture/missing",400)]:
        result=client.post("/api/tasks",headers=auth(owner),json=body(model=model))
        assert result.status_code==status,result.text


def test_native_mobile_task_can_use_the_authorized_catalogue(runtime):
    from test_mobile_scopes import paired_mobile
    import service_keys as engine
    client,_=runtime
    _,user,mobile,_=paired_mobile()
    engine.store_provider(user["id"],dict(provider="fixture",api_key="synthetic-mobile-key",model="fixture/one"))
    result=client.post("/api/tasks",headers=auth(mobile),json=body(model="fixture/one"))
    assert result.status_code==200,result.text


def test_a_run_without_ai_carries_the_mark_the_pages_offer_the_way_for(isolated_database,rust_server):
    client, _ = account()
    identity = submit(client, "Hallo")
    assert native_worker.step("outbox")["dispatched"] == 1
    native_worker.drain("default")
    task = client.get(f"/api/tasks/{identity}").json()
    assert task["state"] == "failed", task
    assert task["error"] == "Bitte zuerst eine KI-Anbindung einrichten und ein Modell auswählen.", task
    assert task["engine_trace"]["provider"] == {"state": "setup"}, task
    # The history of a routine lists the same run with the same mark.
    routine = client.post("/api/routines", json={"name": "Ohne KI", "kind": "assistant", "prompt": "Hallo"}).json()["id"]
    with connection() as db:
        db.execute("UPDATE tasks SET routine_id=%s WHERE id=%s", (routine, identity))
    run = client.get(f"/api/routines/{routine}/history").json()[0]
    assert run["engine_trace"] == {"provider": {"state": "setup"}}, run
    # So do the task list and the run beside a chat.
    listed = next(row for row in client.get("/api/tasks").json() if row["id"] == identity)
    assert listed["engine_trace"]["provider"] == {"state": "setup"}, listed
    other = account()[1]["id"]  # A group needs a second person.
    chat = client.post("/api/chats", json={"name": "Einkauf", "icon": "house", "people": [str(other)]}).json()["id"]
    asked = client.post(f"/api/chats/{chat}/lumen", json={"key": str(uuid4()), "prompt": "Hallo"}).json()["task"]
    native_worker.step("outbox")
    native_worker.drain("default")
    beside = client.get(f"/api/chats/{chat}").json()["runs"][0]
    assert (beside["task"], beside["state"], beside["engine_trace"]["provider"]) == (asked, "failed", {"state": "setup"}), beside
