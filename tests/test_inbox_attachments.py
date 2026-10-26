from email.parser import BytesParser
from email import policy
from uuid import uuid4
import hashlib
import pytest
from server import mail_outbound,storage,inbox_processing,mail_transport
from server.db import connection
from test_inbox import setup
from test_inbox_tasks import inbox_target
from test_auth import account


def test_attachment_private_store_versioned_approval_and_exact_stream(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    body=dict(id=str(uuid4()),account_id=cfg["id"],recipients=["to@example.test"],cc=["cc@example.test"],bcc=["bcc@example.test"],subject="Attachment",body="Reviewed message\n.\nEnd")
    row=owner.post("/api/inbox/drafts",json=body).json()
    attach=str(uuid4())
    path="/api/inbox/drafts/"+row["id"]+"/attachments/"+attach
    original=(b"private binary\x00=\n"*12000)+b"tail"
    response=owner.post(path,params={"revision":1,"name":"proof.bin","size":len(original)},content=original)
    assert response.status_code==200,response.text
    row=response.json()
    assert row["revision"]==2 and row["attachments"][0]["size"]==len(original)
    assert owner.post(path,params={"revision":1,"name":"proof.bin","size":len(original)},content=original).json()["revision"]==2
    assert owner.get(path).content==original
    stranger,_=account()
    assert stranger.get(path).status_code==404
    assert owner.post("/api/inbox/drafts/"+row["id"]+"/approve",json={"revision":1}).status_code==409
    from server.inbox_attachments import selected
    with connection(user["id"]) as db:
        draft=db.execute("SELECT * FROM mail_drafts WHERE id=%s",(row["id"],)).fetchone()
        assets=selected(db,draft)
        assert assets[0]["sha256"]==hashlib.sha256(original).hexdigest()
    size,chunks=mail_outbound.prepare(dict(body,_attachments=assets),"owner@example.test")
    blocks=list(chunks)
    assert max(map(len,blocks))<256*1024 and sum(map(len,blocks))==size
    parsed=BytesParser(policy=policy.default).parsebytes(b"".join(blocks))
    assert parsed["Bcc"] is None and parsed["Cc"]=="cc@example.test"
    assert next(parsed.iter_attachments()).get_payload(decode=True)==original
    sent=[]
    monkeypatch.setattr(mail_transport,"send",lambda *a:sent.append(a))
    response=owner.post("/api/inbox/drafts/"+row["id"]+"/approve",json={"revision":2})
    assert response.json()["state"]=="queued" and not sent
    inbox_processing.process()
    assert len(sent)==1 and sent[0][2]["_attachments"][0]["name"]=="proof.bin"
    assert owner.post("/api/inbox/drafts/"+row["id"]+"/approve",json={"revision":2}).status_code==409


def test_attachment_removal_cas_and_storage_gc(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    draft=owner.post("/api/inbox/drafts",json={"id":str(uuid4()),"account_id":cfg["id"]}).json()
    attach=str(uuid4())
    path="/api/inbox/drafts/"+draft["id"]+"/attachments/"+attach
    response=owner.post(path,params={"revision":1,"name":"notes.txt","size":7},content=b"Content")
    assert response.status_code==200,response.text
    assert owner.delete(path+"?revision=1").status_code==409
    removed=owner.delete(path+"?revision=2")
    assert removed.status_code==200 and not removed.json()["attachments"]
    assert owner.get(path).status_code==404
    with connection() as db:
        row=db.execute("SELECT * FROM inbox_draft_attachments WHERE id=%s",(attach,)).fetchone()
        assert db.execute("SELECT 1 FROM storage_gc WHERE key=%s",(row["object_key"],)).fetchone()
    storage.collect_deleted()
    with pytest.raises(Exception):
        with storage.Objects(storage.target(row["target_id"])).open(row["object_key"]):pass


def test_raw_upload_checks_declared_size_and_quota_before_publication(inbox_target,monkeypatch,tmp_path):
    owner,user,cfg=setup(monkeypatch,tmp_path)
    draft=owner.post("/api/inbox/drafts",json={"id":str(uuid4()),"account_id":cfg["id"]}).json()
    path="/api/inbox/drafts/"+draft["id"]+"/attachments/"+str(uuid4())
    assert owner.post(path,params={"revision":1,"name":"x.bin","size":2*1024**2},content=b"").status_code==507
    assert owner.post(path,params={"revision":1,"name":"x.bin","size":4},content=b"12345").status_code==413
    assert owner.post(path,params={"revision":1,"name":"x.bin","size":5},content=b"1234").status_code==400
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_draft_attachments").fetchone()["n"]==0


def test_provider_size_rejection_happens_before_mail_or_data(monkeypatch):
    from contextlib import contextmanager
    calls=[]
    class SMTP:
        esmtp_features={"size":"100"}
        def mail(self,*a,**kw):calls.append("MAIL");return 250,b"ok"
    @contextmanager
    def client(*a,**kw):yield SMTP()
    monkeypatch.setattr(mail_transport,"mail_client",client)
    draft=dict(id=uuid4(),recipients=["to@example.test"],subject="Size",body="Body",
               _attachments=[dict(name="large.bin",size=10000,target_id="unused",object_key="unused")])
    with pytest.raises(mail_transport.DeliveryRefused):
        mail_transport.send({},dict(username="u",password="synthetic"),draft,"owner@example.test")
    assert calls==[]
