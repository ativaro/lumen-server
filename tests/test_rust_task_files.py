"""Task file sources use the common native reader and release DB locks before decoding."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
from uuid import uuid4

import pytest

from database import connection
from file_fixtures import immutable_file
from test_rust_api import auth, rust_server as rust_server
from test_rust_document_read import reader as reader, ready as ready, environment as environment
from test_rust_task_create import body




def test_native_unknown_file_copy_is_explicitly_metadata_only(reader):
    native,_,_,data=reader
    owner,user=data["owner"],data["user"]
    file=immutable_file(uuid4(),user["data_owner"],user,"unknown.bin",b"\xff\x00\xfe","application/octet-stream")
    ref={"id":str(file["id"]),"kind":"file","revision":file["version"],"mode":"copy"}
    response=native.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref]),timeout=20)
    assert response.status_code==200,response.text
    copied=response.json()["attachments"][0]
    assert copied["evidence"]["metadata_only"] is True
    assert "contents have not been read or transcribed" in copied["text"]


def test_native_file_revoked_during_copy_is_not_attached(ready,monkeypatch,request,tmp_path):
    import sys
    owner,user=ready["owner"],ready["user"]
    file=immutable_file(uuid4(),user["data_owner"],user,"delayed-task.txt",b"Never attach after revoke.","text/plain")
    entered,release=tmp_path/"entered",tmp_path/"release"
    original=Path(__file__).resolve().parents[1]/"server/resource_portion_worker.py"
    barrier=tmp_path/"barrier.py"
    barrier.write_text("import os,runpy,time\nfrom pathlib import Path\n"
        "assert not any(k.startswith('LUMEN_') for k in os.environ)\n"
        +f"Path({str(entered)!r}).write_text('ready')\n"
        +f"while not Path({str(release)!r}).exists():time.sleep(.01)\n"
        +f"runpy.run_path({str(original)!r},run_name='__main__')\n")
    monkeypatch.setenv("LUMEN_READER_PYTHON",str(Path(sys.prefix)/"bin/python"))
    monkeypatch.setenv("LUMEN_READER_WORKER",str(barrier))
    native=request.getfixturevalue("rust_server")
    ref={"id":str(file["id"]),"kind":"file","revision":file["version"],"mode":"copy"}
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(native.post,"/api/tasks",headers=auth(owner),json=body(attachments=[ref]),timeout=20)
        try:
            deadline=time.monotonic()+5
            while not entered.exists() and time.monotonic()<deadline:
                time.sleep(.01)
            assert entered.exists(),"Decoder did not run"
            with connection() as db:
                db.execute("SET LOCAL statement_timeout='1000ms'")
                db.execute("UPDATE files SET trashed=true WHERE id=%s",(file["id"],))
        finally:
            release.touch()
        result=pending.result(timeout=10)
    assert result.status_code in (403,404),result.text
    assert "Never attach after revoke." not in result.text
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM tasks WHERE actor_id=%s",(user["id"],)).fetchone()["n"]==0


def test_native_personal_context_can_use_explicit_file_share(reader):
    from test_auth import account
    from test_drive_sharing import grant
    native,_,_,data=reader
    owner,user=data["owner"],data["user"]
    recipient,who=account()
    file=immutable_file(uuid4(),user["data_owner"],user,"Shared source.txt",b"Shared file only.","text/plain",purpose="user")
    grant(owner,file,who)
    ref={"id":str(file["id"]),"kind":"file","revision":file["version"],"mode":"reference"}
    response=native.post("/api/tasks",headers=auth(recipient),json=body(attachments=[ref]))
    assert response.status_code==200,response.text
    assert response.json()["attachments"][0]["title"]=="Shared source.txt"




def test_native_copy_retry_retains_original_snapshot_after_source_removal(reader):
    native,_,_,data=reader
    owner,user=data["owner"],data["user"]
    file=immutable_file(uuid4(),user["data_owner"],user,"Copied.txt",b"An explicit retained copy.","text/plain")
    ref={"id":str(file["id"]),"kind":"file","revision":file["version"],"mode":"copy"}
    request=body(attachments=[ref])
    first=native.post("/api/tasks",headers=auth(owner),json=request,timeout=20)
    assert first.status_code==200,first.text
    with connection() as db:
        db.execute("UPDATE files SET trashed=true WHERE id=%s",(file["id"],))
    retry=native.post("/api/tasks",headers=auth(owner),json=request)
    assert retry.status_code==200,retry.text
    assert retry.json()["id"]==first.json()["id"] and retry.json()["attachments"]==first.json()["attachments"]
    assert native.post("/api/tasks",headers=auth(owner),json=body(attachments=[ref])).status_code==404
