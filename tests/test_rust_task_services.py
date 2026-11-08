"""Task service snapshots carry existing explicit grants, never provider credentials."""
from server import jobs
from server.data_ownership import DataOwner
from test_auth import account
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body
from test_service_access import setup_service, SECRET


def test_native_task_uses_only_persistent_owned_service_grants(rust_server,monkeypatch):
    owner,user,service=setup_service(monkeypatch,always=True)
    request=body(service_ids=[service["id"],service["id"]])
    response=rust_server.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    assert response.json()["service_refs"]==[{"id":service["id"],"revision":1}]
    assert response.json()["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))
    assert SECRET not in response.text
    other,_=account()
    assert rust_server.post("/api/tasks",headers=auth(other),json=body(service_ids=[service["id"]])).status_code==404


def test_native_task_rejects_temporary_service_and_wrong_kind(rust_server,monkeypatch):
    owner,_,service=setup_service(monkeypatch,always=False)
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(service_ids=[service["id"]])).status_code==403
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(kind="summary",service_ids=[service["id"]])).status_code==400
