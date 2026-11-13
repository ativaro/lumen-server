"""Generic import admission retains the native manifest and unchanged source files."""
from server import jobs
from server.data_ownership import DataOwner
from server.task_execution import execute
from test_auth import account
import test_photo_import
from test_photo_import import scan
from test_rust_api import auth, rust_server as rust_server
from test_rust_task_create import body

import_source = test_photo_import.source


def test_native_generic_import_uses_same_manifest_and_worker(import_source,rust_server):
    owner,user,folder,_=import_source
    originals={p.name:p.read_bytes() for p in folder.iterdir() if p.is_file() and not p.is_symlink()}
    manifest=scan(import_source)
    request=body(kind="photo_import",photo_import_id=manifest["id"])
    response=rust_server.post("/api/tasks",headers=auth(owner),json=request)
    assert response.status_code==200,response.text
    task=response.json()
    assert task["photo_import_id"]==manifest["id"]
    assert task["request_hash"]==jobs.request_fingerprint(jobs.NewTask(**request,data_owner=DataOwner(user["id"],None)))
    assert rust_server.post("/api/tasks",headers=auth(owner),json=request).json()["id"]==task["id"]
    assert rust_server.post("/api/tasks",headers=auth(owner),json=body(kind="photo_import",photo_import_id=manifest["id"])).status_code==409
    other,_=account()
    assert rust_server.post("/api/tasks",headers=auth(other),json=body(kind="photo_import",photo_import_id=manifest["id"])).status_code==404
    execute(task["id"])
    result=owner.get("/api/tasks/"+task["id"]).json()
    assert result["state"]=="completed",result.get("error")
    assert {p.name:p.read_bytes() for p in folder.iterdir() if p.is_file() and not p.is_symlink()}==originals


def test_native_generic_import_rejects_replaced_root(import_source,rust_server):
    owner,_,folder,_=import_source
    manifest=scan(import_source)
    folder.rename(folder.with_name("original-source"))
    folder.mkdir()
    response=rust_server.post("/api/tasks",headers=auth(owner),json=body(kind="photo_import",photo_import_id=manifest["id"]))
    assert response.status_code==409,response.text
