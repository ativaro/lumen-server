"""A paired computer answers one waiting, authorized read; all fixture names are synthetic."""
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from database import connection
from fastapi import HTTPException
from native_worker import running_task, tool
from test_auth import account
from test_maintenance_approval import target
from test_rust_api import rust_server as rust_server


def inventory(api, bearer, **fields):
    api.post("/bridge/inventory", headers=bearer, json={
        "connector":"test", "os":"test", "lumen":"test", "architecture":"test",
        "supported":[], **fields,
    }).raise_for_status()


def test_watched_folder_roundtrip_and_revocation(rust_server):
    api=rust_server
    ui,person=account()
    pc,bearer=target(ui)
    other,_=account()
    other_pc,other_bearer=target(other)
    api.get("/bridge/me",headers=bearer).raise_for_status()
    task=running_task(person)
    def ask(**params):
        return tool(task,"lumen_desktop_list_folder",{"id":pc["id"],**params})
    assert ask()["state"]=="unsupported"
    inventory(api,bearer,folder_listing=True)
    key=uuid4().hex
    for params in ({"grant":"invalid"},{"grant":key,"relative":".."},{"id":other_pc["id"]}):
        with pytest.raises(HTTPException):
            ask(**params)
    with pytest.raises(HTTPException):
        tool(running_task(person,watched=False),"lumen_desktop_list_folder",{"id":pc["id"]})
    cases=[({}, {"folders":{key:"Unterlagen"}}),
           ({"grant":key,"relative":"2025"}, {"entries":[{"name":"fixture-only","type":"file"}],"truncated":False}),
           ({},{"folders":{}})]
    for args,answer in cases:
        # Also exercise the normal long poll when the task is queued after it starts.
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending=pool.submit(api.get,"/bridge/actions?wait=1",headers=bearer)
            started=time.monotonic()
            reading=pool.submit(ask,**args)
            action,=pending.result(timeout=15).raise_for_status().json()
            route="/bridge/actions/"+action["id"]
            try:
                assert api.get(route,headers=other_bearer).status_code in (403,404)
                preview=api.get(route,headers=bearer).raise_for_status().json()
                assert preview["run_request"]["grant"]==args.get("grant")
                api.post(route,headers=bearer,json={"state":"claimed","revision":1}).raise_for_status()
                bad={"folders":{"x":"/a/b"}} if "folders" in answer else {"entries":[{"type":"file","name":"/a/b"}],"truncated":False}
                assert api.post(route,headers=bearer,json={"state":"completed","revision":2,"result":bad}).status_code==422
                completed={"state":"completed","revision":2,"result":answer}
                api.post(route,headers=bearer,json=completed).raise_for_status()
                assert reading.result(timeout=12)==answer
                assert api.post(route,headers=bearer,json=completed).status_code in (403,404)
            finally:
                with connection() as db:
                    db.execute("DELETE FROM desktop_actions WHERE id=%s AND app='computer'",(action["id"],))
            print(f"live directory roundtrip {time.monotonic()-started:.3f}s")
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM desktop_actions WHERE device_id=%s AND app='computer'",(pc["id"],)).fetchone()["n"]==0
        receipts=db.execute("SELECT result FROM assistant_tool_calls WHERE task_id=%s AND name='lumen_desktop_list_folder' AND state='completed'",(task["id"],)).fetchall()
        assert receipts and all(row["result"].get("state")=="read_again" for row in receipts)
        inv=db.execute("SELECT inventory FROM devices WHERE id=%s",(pc["id"],)).fetchone()["inventory"]
        assert inv["folder_listing"] and "Unterlagen" not in str(inv)


@pytest.mark.parametrize("ended", ["expired", "worker_gone", "unwatched"])
def test_late_device_answer_is_refused(rust_server, ended):
    api=rust_server
    browser,person=account()
    pc,bearer=target(browser)
    api.get("/bridge/me",headers=bearer).raise_for_status()
    inventory(api,bearer,folder_listing=True)
    task=running_task(person)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading=pool.submit(tool,task,"lumen_desktop_list_folder",{"id":pc["id"]})
        result=api.get("/bridge/actions?wait=1",headers=bearer).raise_for_status().json()
        action,=result
        route="/bridge/actions/"+action["id"]
        try:
            api.post(route,headers=bearer,json={"state":"claimed","revision":1}).raise_for_status()
            with connection() as db:
                if ended=="expired":
                    db.execute("UPDATE desktop_actions SET expires=now()-interval '1 second' WHERE id=%s",(action["id"],))
                elif ended=="worker_gone":
                    db.execute("UPDATE desktop_actions SET run_backend_start='2000-01-01' WHERE id=%s",(action["id"],))
                else:
                    db.execute("UPDATE tasks SET watched=false WHERE id=%s",(task["id"],))
            response=api.post(route,headers=bearer,json={"state":"completed","revision":2,"result":{"folders":{uuid4().hex:"retired"}}})
            assert response.status_code in (403,404,410),response.text
            try:
                value=reading.result(timeout=10)
                assert value=={"state":"unavailable"}
            except HTTPException:
                assert ended=="unwatched"
        finally:
            with connection() as db:
                db.execute("DELETE FROM desktop_actions WHERE id=%s AND app='computer'",(action["id"],))
