"""Native task admission and continuation use durable intents, not model invocations."""
from concurrent.futures import ThreadPoolExecutor
import time
from uuid import uuid4

import pytest

import task_oracle as jobs
from database import DataOwner
from database import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


def body(**changes):
    return {"prompt": "Eine synthetische Aufgabe", "idempotency_key": str(uuid4()), **changes}


@pytest.mark.parametrize("kind", ["assistant", "text_transform"])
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


@pytest.mark.parametrize("kind", ["summary", "backup_check", "household_check"])
def test_the_removed_fixed_kinds_are_no_task_kinds(rust_server, kind):
    owner, _ = account()
    response = rust_server.post("/api/tasks", headers=auth(owner), json=body(kind=kind))
    assert response.status_code == 422, response.text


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


@pytest.mark.parametrize("changes", [{"prompt":""}, {"idempotency_key":""}, {"idempotency_key":"x"*129}, {"kind":"invented"}, {"persona_choice":"invented"}, {"extra":"field"}, {"data_owner":[str(uuid4()),None]}])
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


@pytest.mark.parametrize("attach",[False,True])
def test_native_competing_followups_do_not_upgrade_shared_locks_out_of_order(rust_server,attach):
    owner, user = account()
    first = owner.post("/api/tasks", json=body()).json()
    with connection() as db:
        revision=db.execute("UPDATE tasks SET state='completed',result='Done' WHERE id=%s RETURNING context_revision", (first["id"],)).fetchone()["context_revision"]
    attached={"attachments":[{"kind":"conversation","id":first["id"],"revision":revision}]} if attach else {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        with connection() as blocker:
            blocker.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("task-user:" + str(user["id"]),))
            pending = [pool.submit(rust_server.post,"/api/tasks",headers=auth(owner),json=body(parent_id=first["id"],**attached),timeout=6) for _ in range(2)]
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


@pytest.mark.parametrize("mode", ["reference", "copy"])
def test_native_note_context_is_bound_to_revision_and_original_receipt(rust_server, mode):
    owner, user = account()
    note = owner.post("/api/documents",json={"kind":"note","title":"Context note","body":"Only the selected note.","ai_allowed":True}).json()
    ref = {"kind":"note","id":note["id"],"revision":note["revision"],"mode":mode}
    request = body(attachments=[ref])
    response = rust_server.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["attachments"] == [{**ref,"title":"Context note", **({"text":"Only the selected note."} if mode=="copy" else {})}]
    expected=jobs.NewTask(**request,data_owner=DataOwner(user["id"],None))
    assert task["request_hash"]==jobs.request_fingerprint(expected)
    updated=owner.patch("/api/documents/"+note["id"],json={"revision":note["revision"],"title":"Changed","body":"Later","ai_allowed":True})
    assert updated.status_code==200,updated.text
    late=rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref]))
    if mode=="copy":
        assert late.status_code==409,late.text
    else:  # the reference names the note, whichever version it has by now
        assert late.status_code==200,late.text
        assert late.json()["attachments"]==[{**ref,"revision":updated.json()["revision"],"title":"Changed"}]


def test_native_context_selection_honors_ai_permission_and_privacy(rust_server):
    owner, user = account()
    other, _ = account()
    note = owner.post("/api/documents",json={"kind":"note","title":"Private","body":"Never disclose","ai_allowed":False}).json()
    ref = {"kind":"note","id":note["id"],"revision":note["revision"]}
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref])).status_code==403
    assert rust_server.post("/api/tasks",headers=auth(other),json=body(attachments=[ref])).status_code==404
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(context_ids=[note["id"]])).status_code==403
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s",(user["id"],)).fetchone()["n"]==0


def test_native_conversation_copy_marks_previous_ai_analysis(rust_server):
    owner,user=account()
    previous=owner.post("/api/tasks",json=body()).json()
    with connection() as db:
        revision=db.execute("UPDATE tasks SET state='completed',result='Previous generated answer' WHERE id=%s RETURNING context_revision",(previous["id"],)).fetchone()["context_revision"]
    ref={"kind":"conversation","id":previous["id"],"revision":revision,"mode":"copy"}
    response=rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref]))
    assert response.status_code==200,response.text
    item=response.json()["attachments"][0]
    assert item["evidence"]["previous_ai_analysis"] is True
    assert item["evidence"]["roles"]==["user","assistant"]
    assert "Earlier AI analysis (not independent original evidence)" in item["text"]
    assert "Previous generated answer" in item["text"]


def test_native_copy_is_whole_and_a_wrong_one_is_refused(rust_server):
    owner,_=account()
    note=owner.post("/api/documents",json={"kind":"note","title":"Long","body":"a"*60001,"ai_allowed":True}).json()
    ref={"kind":"note","id":note["id"],"revision":note["revision"],"mode":"copy"}
    response=rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref]))
    assert response.status_code==200,response.text
    assert response.json()["attachments"][0]["text"]=="a"*60001
    refs=[{**ref,"revision":0},{**ref,"kind":"folder"},{**ref,"mode":"invented"}]
    for ref in refs:
        assert rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref])).status_code==422


def test_native_selected_note_ids_keep_hash_and_live_access(rust_server):
    owner,user=account()
    note=owner.post("/api/documents",json={"kind":"note","title":"Selected","body":"Selected source","ai_allowed":True}).json()
    request=body(context_ids=[note["id"]])
    response=rust_server.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    assert response.json()["context_ids"]==[note["id"]]
    assert response.json()["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))


def test_native_copies_carry_their_text_and_references_stay_light(rust_server):
    owner,_=account()
    refs=[]
    for title in ("First","Second"):
        note=owner.post("/api/documents",json={"kind":"note","title":title,"body":"a"*40000,"ai_allowed":True}).json()
        refs.append({"kind":"note","id":note["id"],"revision":note["revision"],"mode":"copy"})
    response=rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=refs))
    assert response.status_code==200,response.text
    assert [len(r["text"]) for r in response.json()["attachments"]]==[40000,40000]
    for ref in refs:
        ref["mode"]="reference"
    response=rust_server.post("/api/tasks",headers=auth(owner),json=body(attachments=refs))
    assert response.status_code==200,response.text
    assert all("text" not in r for r in response.json()["attachments"])


def test_native_mobile_context_rechecks_specific_source_area(rust_server):
    from test_mobile_scopes import paired_mobile
    owner,_,mobile,device=paired_mobile()
    note=owner.post("/api/documents",json={"kind":"note","title":"Mobile","body":"No stale grant","ai_allowed":True}).json()
    path="/api/devices/"+str(device)+"/data-access"
    before=owner.get(path).json()
    assert owner.put(path,json={"revision":before["revision"],"areas":["tasks"]}).status_code==200
    for selected in ({"attachments":[{"kind":"note","id":note["id"],"revision":note["revision"]}]},{"context_ids":[note["id"]]}):
        response=rust_server.post("/api/tasks",headers=auth(mobile),json=body(**selected))
        assert response.status_code==403,response.text


def test_native_task_accepts_the_complete_default_wire_payload(rust_server):
    owner,user=account()
    request=jobs.TaskRequest(**body()).model_dump(mode="json")
    response=rust_server.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    assert response.json()["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))


def test_native_task_can_be_queued_for_its_own_execution_device(rust_server):
    owner,user=account()
    target=owner.post("/api/devices",json={"name":"Execution fixture","capabilities":["desktop","tasks"]}).json()
    request=body(target=target["id"])
    response=rust_server.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    task=response.json()
    assert task["state"]=="waiting_device" and task["target"]==target["id"] and not task["tools_enabled"]
    assert task["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM outbox WHERE task_id=%s",(task["id"],)).fetchone()["n"]==0
    other,_=account()
    assert rust_server.post("/api/tasks",headers=auth(other),json=body(target=target["id"])).status_code==403


def test_native_execution_target_requires_current_desktop_grant(rust_server):
    owner,_=account()
    target=owner.post("/api/devices",json={"name":"No execution","capabilities":["tasks"]}).json()
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(target=target["id"])).status_code==403
    target=owner.post("/api/devices",json={"name":"Revoked execution","capabilities":["desktop","tasks"]}).json()
    assert owner.delete("/api/devices/"+target["id"]).status_code==200
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(target=target["id"])).status_code==403
