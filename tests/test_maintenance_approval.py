"""D0 uses task approvals before the desktop queue, with a synthetic human, device and worker."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException
from database import connection
from native_worker import running_task, tool
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_rust_task_approvals import device


def target(browser):
    return device(browser, ["desktop", "manage", "tasks", "approvals", "device_control"])


def setup_run():
    browser, user = account()
    pc, bearer = target(browser)
    task = running_task(user)
    return browser, pc, bearer, task


def propose(task, pc, op="restart-jobs", **fields):
    return tool(task, "lumen_desktop_manage", dict(id=pc["id"], operation=op, **fields))


def waiting(task):
    with connection() as db:
        db.execute("UPDATE tasks SET state='waiting_approval' WHERE id=%s", (task["id"],))


def actions(pc, op):
    with connection() as db:
        return db.execute("SELECT * FROM desktop_actions WHERE device_id=%s AND management->>'operation'=%s",
                          (pc["id"], op)).fetchall()


def url(task, result, prefix="/api"):
    return f"{prefix}/tasks/{task['id']}/approvals/tool/{result['request_id']}"


@pytest.mark.parametrize("op", ["restart-watch", "restart-jobs"])
def test_one_person_one_queue_receipt(rust_server, op):
    browser, pc, bearer, task = setup_run()
    rust_server.get("/bridge/me", headers=bearer).raise_for_status()
    result = propose(task, pc, op)
    assert result["state"] == "waiting_approval" and actions(pc, op) == []
    waiting(task)
    listing = rust_server.get(f"/api/tasks/{task['id']}/tool-approvals", headers=auth(browser))
    assert listing.status_code == 200, listing.text
    row, = listing.json()
    assert row["id"] == result["request_id"] and row["device"] == pc["id"]
    assert row["operation"] == op and pc["name"] in row["body"]
    route = url(task, result)
    assert rust_server.post(url(task, result, "/bridge"), headers=bearer, json={"allow": True}).status_code in (401,403)
    other, _ = account()
    assert rust_server.post(route, headers=auth(other), json={"allow": True}).status_code in (403,404,409)
    assert actions(pc, op) == []
    def yes(_):
        return rust_server.post(route, headers=auth(browser), json={"allow": True})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(yes, range(2)))
    assert sorted(r.status_code for r in responses) == [200,409], [r.text for r in responses]
    assert next(r.json() for r in responses if r.is_success)["state"] == "queued"
    action, = actions(pc, op)
    assert action["management"]["request_id"] == result["request_id"]
    with connection() as db:
        assert db.execute("SELECT state FROM tasks WHERE id=%s",(task["id"],)).fetchone()["state"]=="queued"


@pytest.mark.parametrize("scenario,expected", [("no","declined"), ("offline","unreachable"), ("revoked","changed")])
def test_decisions_with_no_effect(rust_server, scenario, expected):
    browser, pc, _, task = setup_run()
    result = propose(task, pc)
    waiting(task)
    with connection() as db:
        if scenario == "offline":
            db.execute("UPDATE devices SET last_seen=now()-interval '4 hours' WHERE id=%s",(pc["id"],))
        if scenario == "revoked":
            db.execute("UPDATE devices SET capabilities=array_remove(capabilities,'manage') WHERE id=%s",(pc["id"],))
    path = url(task,result)
    response = rust_server.post(path, headers=auth(browser), json={"allow":scenario!="no"})
    assert response.status_code == 200, response.text
    assert response.json()["state"]==expected
    assert rust_server.post(path, headers=auth(browser), json={"allow":True}).status_code==409
    assert actions(pc,"restart-jobs")==[]


def check_version(rust_server, task, pc, bearer, version):
    check=tool(task, "lumen_desktop_check", dict(id=pc["id"],operation="update-check"))
    path="/bridge/actions/"+check["actions"][0]["id"]
    rust_server.post(path,headers=bearer,json={"state":"claimed","revision":1}).raise_for_status()
    rust_server.post(path,headers=bearer,json={"state":"completed","revision":2,
        "result":{"operation":"update-check","version":version}}).raise_for_status()
    return check["id"]


def test_checked_version_bound_to_task_target_and_preview(rust_server):
    browser,pc,bearer,task=setup_run()
    proof=check_version(rust_server,task,pc,bearer,"b"*40)
    pc2,_=target(browser)
    for dest,check in [(pc2,proof),(pc,str(uuid4()))]:
        with pytest.raises(HTTPException):
            propose(task,dest,"update-apply",check_id=check)
    for fields in [{},{"check_id":proof,"revision":"c"*40}]:
        with pytest.raises(HTTPException):
            propose(task,pc,"update-apply",**fields)
    result=propose(task,pc,"update-apply",check_id=proof)
    assert "b"*40 in result["preview"] and actions(pc,"update-apply")==[]
    waiting(task)
    response=rust_server.post(url(task,result),headers=auth(browser),json={"allow":True})
    assert response.status_code==200,response.text
    assert response.json()["state"]=="queued"
    action,=actions(pc,"update-apply")
    assert action["management"]["revision"]=="b"*40


def test_old_proof_or_other_tasks_check_cannot_apply(rust_server):
    browser, pc, bearer, task = setup_run()
    proof = check_version(rust_server, task, pc, bearer, "a"*40)
    with connection() as db:
        user = {"id":task["actor_id"],"data_owner":task["data_owner"]}
    other = running_task(user)
    with pytest.raises(HTTPException):
        propose(other,pc,"update-apply",check_id=proof)
    result = propose(task,pc,"update-apply",check_id=proof)
    check_version(rust_server,other,pc,bearer,"d"*40)
    waiting(task)
    changed=rust_server.post(url(task,result),headers=auth(browser),json={"allow":True})
    assert changed.status_code==200,changed.text
    assert changed.json()["state"]=="changed" and not actions(pc,"update-apply")


def test_seven_days_worker_restart_and_expiry(rust_server, monkeypatch, tmp_path):
    from datetime import timedelta
    from native_worker import step, recover_expired, execute
    from test_run_continuity import started, settle, folder, keep, submit
    monkeypatch.setenv("LUMEN_DATA",str(tmp_path))
    browser,user=account()
    pc,_=target(browser)
    identity=submit(browser,tools=True)
    keep(folder(tmp_path,user,identity))
    with connection() as db:
        task=db.execute("UPDATE tasks SET state='running',lease_until=now()+interval '1 minute' WHERE id=%s RETURNING *",(identity,)).fetchone()
    result=propose(task,pc)
    started(identity)
    recover_expired()
    gen=settle(identity)["generation"]
    assert gen>task["generation"]
    execute(identity,generation=gen)
    assert settle(identity)["state"]=="waiting_approval"
    assert not actions(pc,"restart-jobs")
    with connection() as db:
        row=db.execute("SELECT decision_generation,decision_expires-clock_timestamp() AS ttl FROM assistant_tool_calls WHERE id=%s",(result["request_id"],)).fetchone()
        assert row["decision_generation"]==gen
        assert timedelta(days=7)-timedelta(minutes=2)<row["ttl"]<=timedelta(days=7)
        notice=db.execute("SELECT body FROM notifications WHERE task_id=%s",(identity,)).fetchone()
        assert "Browser" in notice["body"] and "am iPhone unter Einstellungen → Technische Aufträge" in notice["body"]
        db.execute("UPDATE assistant_tool_calls SET decision_expires=now()-interval '1 second' WHERE id=%s",(result["request_id"],))
    assert rust_server.post(url(task,result),headers=auth(browser),json={"allow":True}).status_code==409
    assert step("requests")["declined"]==1
    assert settle(identity)["state"]=="queued" and not actions(pc,"restart-jobs")


def test_unwatched_or_cancelled_task_never_delivers(rust_server):
    browser, user=account()
    pc, _=target(browser)
    unattended=running_task(user,watched=False)
    with pytest.raises(HTTPException):
        propose(unattended,pc)
    task=running_task(user)
    result=propose(task,pc)
    with connection() as db:
        db.execute("UPDATE tasks SET state='cancelled' WHERE id=%s",(task["id"],))
    assert rust_server.post(url(task,result),headers=auth(browser),json={"allow":True}).status_code==409
    assert actions(pc,"restart-jobs")==[]


def test_delegate_grant_revision_and_distinct_receiver(rust_server):
    owner,_=account()
    delegate,user=account()
    pc,_=target(owner)
    task=running_task(user)
    with pytest.raises(HTTPException):
        propose(task,pc)
    grant_path="/api/devices/"+pc["id"]+"/managers"
    grant=dict(email=user["email"],operations=["restart-jobs"])
    owner.put(grant_path,json=grant).raise_for_status()
    result=propose(task,pc)
    waiting(task)
    owner.put(grant_path,json=grant).raise_for_status()
    response=rust_server.post(url(task,result),headers=auth(delegate),json={"allow":True})
    assert response.status_code==200,response.text
    assert response.json()["state"]=="changed" and actions(pc,"restart-jobs")==[]


def test_delivery_deadline_and_claimed_receipt(rust_server):
    browser,pc,bearer,task=setup_run()
    rust_server.get("/bridge/me",headers=bearer).raise_for_status()
    result=propose(task,pc)
    waiting(task)
    rust_server.post(url(task,result),headers=auth(browser),json={"allow":True}).raise_for_status()
    path="/api/device-management/"+result["request_id"]
    with connection() as db:
        db.execute("UPDATE desktop_actions SET expires=clock_timestamp()-interval '1 second' WHERE management->>'request_id'=%s",(result["request_id"],))
    row,=rust_server.get(path,headers=auth(browser)).raise_for_status().json()["actions"]
    assert row["expired"] and row["outcome"]=="unreachable" and "Nicht ausgeführt" in row["message"]
    assert all(item["id"]!=row["id"] for item in rust_server.get("/bridge/actions",headers=bearer).json())
    assert not rust_server.post("/bridge/actions/"+row["id"],headers=bearer,json={"state":"claimed","revision":1}).is_success


def test_second_desktop_requires_permission_to_control_the_target(rust_server):
    owner, target_pc, bearer, task = setup_run()
    rust_server.get("/bridge/me", headers=bearer).raise_for_status()
    result = propose(task, target_pc)
    waiting(task)
    path = url(task, result, "/bridge")
    for permissions, expected in [(["tasks", "approvals"], 403),
                                  (["tasks", "approvals", "device_control"], 200)]:
        other_pc, _ = device(owner, permissions)
        answer = rust_server.post(path, headers={"Authorization": "Bearer " + other_pc["seat_token"]},
                                  json={"allow": True})
        assert answer.status_code == expected, answer.text
        assert len(actions(target_pc, "restart-jobs")) == int(expected == 200)


def test_delegate_can_approve_only_the_granted_operation(rust_server):
    owner, _ = account()
    delegate, user = account()
    pc, bearer = target(owner)
    rust_server.get("/bridge/me", headers=bearer).raise_for_status()
    owner.put("/api/devices/" + pc["id"] + "/managers",
              json={"email": user["email"], "operations": ["restart-jobs"]}).raise_for_status()
    task = running_task(user)
    with pytest.raises(HTTPException):
        propose(task, pc, "restart-watch")
    result = propose(task, pc)
    waiting(task)
    answer = rust_server.post(url(task, result), headers=auth(delegate), json={"allow": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["state"] == "queued"
    assert len(actions(pc, "restart-jobs")) == 1 and not actions(pc, "restart-watch")
