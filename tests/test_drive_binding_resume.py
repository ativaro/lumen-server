"""Post-cut explicit resume of real pre-cut transfers; normal routing stays retired."""
import asyncio
import hashlib
from io import BytesIO
from uuid import UUID, uuid4, uuid5
import pytest
from fastapi import HTTPException, UploadFile
from psycopg.types.json import Jsonb
from server import drive_uploads, files
from server.data_ownership import DataOwner
from server.db import connection
from test_auth import account
from test_project_sync import paired

BASE = "/bridge/drive/migrations"


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def original(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path / "objects"))
    owner, user = account()
    client, device = paired(owner, ["drive"])
    source = ok(client.post("/bridge/drive/upload",
        files={"file": ("original.txt", b"original", "text/plain")},
        data={"request_id": str(uuid4()), "sha256": hashlib.sha256(b"original").hexdigest()}))
    legacy, request = uuid4(), uuid4()
    key = uuid5(UUID(device["id"]), str(legacy) + ":" + str(request))
    payload = b"original queued bytes"
    body = dict(workspace=str(legacy), name="queued.txt", size=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(), mime="text/plain",
                folder=None, replaces=None, revision=None)
    with connection() as db:
        db.execute("""INSERT INTO drive_uploads(id,user_id,device_id,data_owner,size,received,metadata)
            VALUES(%s,%s,%s,%s,%s,2,%s)""", (key,user["id"],device["id"],DataOwner(user["id"]),
                len(payload),Jsonb({**body,"request_id":str(request)})))
    drive_uploads.stage(key).write_bytes(payload[:2])
    plan = dict(binding_fingerprint="a"*64,legacy_target=str(legacy),folder=str(uuid4()),
                new_name="Converted",files=[source["id"]],folders=[],
                uploads=[dict(request_id=str(request),transfer_id=str(key),body=body)])
    return dict(owner=owner,user=user,client=client,device=device,key=key,payload=payload,
                body=body,request=request,legacy=legacy,source=source,plan=plan)


def preview(case):
    return ok(case["client"].post(BASE+"/preview",json=case["plan"]))


def resume(case, view, **changes):
    return case["client"].post(BASE+"/uploads/"+str(case["key"])+"/resume",
        json={"plan":case["plan"],"fingerprint":view["fingerprint"],**changes})


def test_existing_transfer_finishes_exact_id_then_moves_without_normal_legacy_transport(original):
    c=original; client=c["client"]; key=str(c["key"])
    view=preview(c)
    assert not view["ready"] and view["uploads"][0]["offset"]==2
    assert client.get("/bridge/drive/uploads/"+key).status_code==409
    assert client.post("/bridge/drive/uploads/"+str(c["request"]),json=c["body"]).status_code==422
    assert resume(c,view,fingerprint="b"*64).status_code==409
    assert ok(resume(c,view))["upload"]["id"]==key
    ok(client.put("/bridge/drive/uploads/"+key,params={"offset":2},content=c["payload"][2:]))
    saved=ok(client.post("/bridge/drive/uploads/"+key+"/finish"))
    assert saved["id"]==saved["family"]==key and saved["sha256"]==c["body"]["sha256"]
    assert ok(client.post("/bridge/drive/uploads/"+key+"/finish"))["id"]==key
    current=preview(c)
    assert current["ready"] and current["uploads"][0]["state"]=="completed"
    moved=ok(client.post(BASE+"/"+str(uuid4()),json={"plan":c["plan"],"fingerprint":current["fingerprint"]}))
    assert key in {row["id"] for row in moved["files"]}
    assert client.get("/bridge/drive/files/"+key+"/content").content==c["payload"]
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM files WHERE sha256=%s",(c["body"]["sha256"],)).fetchone()["n"]==1
        row=db.execute("SELECT * FROM drive_uploads WHERE id=%s",(c["key"],)).fetchone()
        assert row["completed"] and row["metadata"]["workspace"]==str(c["legacy"])
        assert row["data_owner"]==DataOwner(c["user"]["id"])
    assert client.post("/bridge/drive/uploads/"+str(c["request"]),json=c["body"]).status_code==422


def test_preview_and_concrete_transfer_are_device_and_body_bound(original):
    c=original; view=preview(c)
    other,other_device=paired(c["owner"],["drive"])
    path=BASE+"/uploads/"+str(c["key"])+"/resume"
    assert other.post(path,json={"plan":c["plan"],"fingerprint":view["fingerprint"]}).status_code==404
    changed={**c["plan"],"uploads":[{**c["plan"]["uploads"][0],"body":{**c["body"],"name":"different.txt"}}]}
    assert resume(c,view,plan=changed).status_code==409
    wrong={**c["plan"],"uploads":[{**c["plan"]["uploads"][0],"transfer_id":str(uuid4())}]}
    assert resume(c,view,plan=wrong).status_code==409
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM drive_binding_receipts").fetchone()["n"]==0
    assert drive_uploads.stage(c["key"]).read_bytes()==c["payload"][:2]


def project_source(c):
    project=uuid4(); owner=DataOwner(c["user"]["id"],project)
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Project')",(project,c["user"]["id"]))
        db.execute("UPDATE files SET data_owner=%s WHERE id=%s",(owner,c["source"]["id"]))
        db.execute("UPDATE drive_uploads SET data_owner=%s WHERE id=%s",(owner,c["key"]))
    return project,owner


def test_project_owner_and_changed_grants_never_fall_back_to_personal_root(original):
    c=original;project,owner=project_source(c);view=preview(c)
    ok(resume(c,view))
    _,reader=account()
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project,reader["id"]))
    assert c["client"].put("/bridge/drive/uploads/"+str(c["key"]),params={"offset":2},content=b"changed").status_code==409
    assert drive_uploads.stage(c["key"]).read_bytes()==c["payload"][:2]
    ok(resume(c,preview(c)))
    ok(c["client"].put("/bridge/drive/uploads/"+str(c["key"]),params={"offset":2},content=c["payload"][2:]))
    saved=ok(c["client"].post("/bridge/drive/uploads/"+str(c["key"])+"/finish"))
    with connection() as db:
        assert db.execute("SELECT data_owner FROM files WHERE id=%s",(saved["id"],)).fetchone()["data_owner"]==owner


def test_revoke_or_metadata_change_after_approval_stops_existing_transfer(original):
    c=original;ok(resume(c,preview(c)))
    with connection() as db:
        db.execute("UPDATE drive_uploads SET metadata=jsonb_set(metadata,'{name}','\"changed.txt\"') WHERE id=%s",(c["key"],))
    assert c["client"].put("/bridge/drive/uploads/"+str(c["key"]),params={"offset":2},content=b"changed").status_code==409
    with connection() as db:
        db.execute("UPDATE devices SET revoked=true WHERE id=%s",(c["device"]["id"],))
    assert c["client"].post("/bridge/drive/uploads/"+str(c["key"])+"/finish").status_code in (401,403)
    assert drive_uploads.stage(c["key"]).read_bytes()==c["payload"][:2]


def test_not_started_upload_uses_only_explicit_concrete_migration_destination(original):
    c=original
    with connection() as db:db.execute("DELETE FROM drive_uploads WHERE id=%s",(c["key"],))
    c["plan"]["uploads"][0].pop("transfer_id")
    view=preview(c)
    moved=ok(c["client"].post(BASE+"/"+str(uuid4()),json={"plan":c["plan"],"fingerprint":view["fingerprint"]}))
    item=moved["uploads"][0]
    assert not ({"workspace","workspace_id"}&set(item["next_body"]))
    assert item["next_body"]["folder"]==c["plan"]["folder"]
    started=ok(c["client"].post("/bridge/drive/uploads/"+str(c["request"]),json=item["next_body"]))
    assert started["id"]==item["id"]
    assert started["id"]==str(drive_uploads.identity({"id":c["user"]["id"],"device_id":UUID(c["device"]["id"])},DataOwner(c["user"]["id"]),c["request"]))


def test_no_resource_or_unknown_legacy_metadata_never_selects_an_owner(original):
    c=original
    empty={**c["plan"],"files":[],"uploads":[]}
    assert c["client"].post(BASE+"/preview",json=empty).status_code==409
    bad={**c["plan"],"uploads":[{**c["plan"]["uploads"][0],"body":{**c["body"],"workspace_id":str(uuid4())}}]}
    assert c["client"].post(BASE+"/preview",json=bad).status_code==409


def test_internal_identity_override_requires_concrete_owned_stage_and_guard(original):
    c=original
    file=UploadFile(BytesIO(c["payload"]),filename="queued.txt")
    with pytest.raises(ValueError):
        asyncio.run(files.accept_upload(file,DataOwner(c["user"]["id"]),None,c["user"],transfer_id=c["key"]))
    file=UploadFile(BytesIO(c["payload"]),filename="queued.txt")
    with pytest.raises(HTTPException) as error:
        asyncio.run(files.accept_upload(file,DataOwner(c["user"]["id"]),None,c["user"],
            request_id=c["request"],sha256=c["body"]["sha256"],staged=True,transfer_id=c["key"],authorize=lambda db: None))
    assert error.value.status_code==409


def test_lost_original_finish_reply_keeps_legacy_file_fingerprint(original):
    import json
    c=original;client=c["client"];key=str(c["key"])
    ok(resume(c,preview(c)))
    ok(client.put("/bridge/drive/uploads/"+key,params={"offset":2},content=c["payload"][2:]))
    ok(client.post("/bridge/drive/uploads/"+key+"/finish"))
    original_proof=hashlib.sha256(json.dumps([str(c["legacy"]),c["body"]["name"],str(None),str(None),None,c["body"]["sha256"]]).encode()).hexdigest()
    with connection() as db:
        db.execute("UPDATE files SET upload_fingerprint=%s WHERE id=%s",(original_proof,c["key"]))
        db.execute("UPDATE drive_uploads SET completed=false WHERE id=%s",(c["key"],))
    drive_uploads.stage(c["key"]).write_bytes(c["payload"])
    view=preview(c)
    assert view["uploads"][0]["state"]=="completed"
    ok(resume(c,view))
    assert ok(client.post("/bridge/drive/uploads/"+key+"/finish"))["id"]==key
    with connection() as db:
        assert db.execute("SELECT upload_fingerprint FROM files WHERE id=%s",(c["key"],)).fetchone()["upload_fingerprint"]==original_proof
        assert db.execute("SELECT completed FROM drive_uploads WHERE id=%s",(c["key"],)).fetchone()["completed"]
        assert db.execute("SELECT count(*) n FROM files WHERE sha256=%s",(c["body"]["sha256"],)).fetchone()["n"]==1


def test_project_editor_revocation_after_resume_denies_without_touching_stage(original):
    c=original;_,owner=account();project=uuid4();data_owner=DataOwner(owner["id"],project)
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,owner_id,title) VALUES(%s,%s,'Other owner project')",(project,owner["id"]))
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(project,c["user"]["id"]))
        db.execute("UPDATE files SET data_owner=%s WHERE id=%s",(data_owner,c["source"]["id"]))
        db.execute("UPDATE drive_uploads SET data_owner=%s WHERE id=%s",(data_owner,c["key"]))
    ok(resume(c,preview(c)))
    with connection() as db:db.execute("DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s",(project,c["user"]["id"]))
    assert c["client"].put("/bridge/drive/uploads/"+str(c["key"]),params={"offset":2},content=b"changed").status_code==403
    assert drive_uploads.stage(c["key"]).read_bytes()==c["payload"][:2]


def test_device_revoke_waits_for_publication_then_blocks_next_request(original,monkeypatch):
    from psycopg.errors import LockNotAvailable
    c=original;client=c["client"];key=str(c["key"])
    ok(resume(c,preview(c)))
    ok(client.put("/bridge/drive/uploads/"+key,params={"offset":2},content=c["payload"][2:]))
    put=files.Objects.put
    blocked=[]
    def revoke_after_put(store,*args,**kwargs):
        result=put(store,*args,**kwargs)
        with pytest.raises(LockNotAvailable),connection() as db:
            db.execute("SET LOCAL lock_timeout='75ms'")
            db.execute("UPDATE devices SET revoked=true WHERE id=%s",(c["device"]["id"],))
        blocked.append(True)
        return result
    monkeypatch.setattr(files.Objects,"put",revoke_after_put)
    assert ok(client.post("/bridge/drive/uploads/"+key+"/finish"))["id"]==key
    assert blocked
    with connection() as db:
        assert db.execute("SELECT 1 FROM files WHERE id=%s",(c["key"],)).fetchone()
        assert db.execute("SELECT completed FROM drive_uploads WHERE id=%s",(c["key"],)).fetchone()["completed"]
        db.execute("UPDATE devices SET revoked=true WHERE id=%s",(c["device"]["id"],))
    assert client.post("/bridge/drive/uploads/"+key+"/finish").status_code==401
    assert not drive_uploads.stage(c["key"]).exists()
