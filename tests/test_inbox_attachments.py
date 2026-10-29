from test_inbox_tasks import inbox_target as inbox_target
from email.parser import BytesParser
from email import policy
from uuid import uuid4
import hashlib
import pytest
from server import mail_outbound, storage, inbox_processing, mail_transport
from server.db import connection
from test_inbox import setup
from test_auth import account


def test_attachment_private_store_versioned_approval_and_exact_stream(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["to@example.test"],
        cc=["cc@example.test"],
        bcc=["bcc@example.test"],
        subject="Attachment",
        body="Reviewed message\n.\nEnd",
    )
    row = owner.post("/api/inbox/drafts", json=body).json()
    attach = str(uuid4())
    path = "/api/inbox/drafts/" + row["id"] + "/attachments/" + attach
    original = (b"private binary\x00=\n" * 12000) + b"tail"
    response = owner.post(
        path, params={"revision": 1, "name": "proof.bin", "size": len(original)}, content=original
    )
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["revision"] == 2 and row["attachments"][0]["size"] == len(original)
    assert (
        owner.post(
            path, params={"revision": 1, "name": "proof.bin", "size": len(original)}, content=original
        ).json()["revision"]
        == 2
    )
    assert owner.get(path).content == original
    stranger, _ = account()
    assert stranger.get(path).status_code == 404
    assert owner.post("/api/inbox/drafts/" + row["id"] + "/approve", json={"revision": 1}).status_code == 409
    from server.inbox_attachments import selected

    with connection(user["id"]) as db:
        draft = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (row["id"],)).fetchone()
        assets = selected(db, draft)
        assert assets[0]["sha256"] == hashlib.sha256(original).hexdigest()
    size, chunks = mail_outbound.prepare(dict(body, _attachments=assets), "owner@example.test")
    blocks = list(chunks)
    assert max(map(len, blocks)) < 256 * 1024 and sum(map(len, blocks)) == size
    parsed = BytesParser(policy=policy.default).parsebytes(b"".join(blocks))
    assert parsed["Bcc"] is None and parsed["Cc"] == "cc@example.test"
    assert next(parsed.iter_attachments()).get_payload(decode=True) == original
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *a: sent.append(a))
    response = owner.post("/api/inbox/drafts/" + row["id"] + "/approve", json={"revision": 2})
    assert response.json()["state"] == "queued" and not sent
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (row["id"],))
    inbox_processing.process()
    assert len(sent) == 1 and sent[0][2]["_attachments"][0]["name"] == "proof.bin"
    assert owner.post("/api/inbox/drafts/" + row["id"] + "/approve", json={"revision": 2}).status_code == 409


def test_octet_stream_http_upload_reserves_one_slot_and_preserves_bytes(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    draft = owner.post('/api/inbox/drafts', json=dict(id=str(uuid4()), account_id=cfg['id'],
        recipients=['lea@example.test'], subject='Binary upload', body='Not sent')).json()
    for data in (b'\x00\x01first binary', b'\x02second binary'):
        path='/api/inbox/drafts/'+draft['id']+'/attachments/'+str(uuid4())
        response=owner.post(path, params=dict(revision=draft['revision'], name='Synthetic.bin', size=len(data)),
            content=data, headers={'Content-Type':'application/octet-stream'})
        assert response.status_code==200, response.text
        draft=response.json()
        assert owner.get(path).content==data
    assert draft['state']=='pending' and len(draft['attachments'])==2


def test_attachment_removal_cas_and_storage_gc(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    draft = owner.post("/api/inbox/drafts", json={"id": str(uuid4()), "account_id": cfg["id"]}).json()
    attach = str(uuid4())
    path = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + attach
    response = owner.post(path, params={"revision": 1, "name": "notes.txt", "size": 7}, content=b"Content")
    assert response.status_code == 200, response.text
    assert owner.delete(path + "?revision=1").status_code == 409
    removed = owner.delete(path + "?revision=2")
    assert removed.status_code == 200 and not removed.json()["attachments"]
    assert owner.get(path).status_code == 404
    with connection() as db:
        row = db.execute("SELECT * FROM inbox_draft_attachments WHERE id=%s", (attach,)).fetchone()
        assert db.execute("SELECT 1 FROM storage_gc WHERE key=%s", (row["object_key"],)).fetchone()
    storage.collect_deleted()
    with pytest.raises(Exception):
        with storage.Objects(storage.target(row["target_id"])).open(row["object_key"]):
            pass


def test_raw_upload_checks_declared_size_and_quota_before_publication(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    draft = owner.post("/api/inbox/drafts", json={"id": str(uuid4()), "account_id": cfg["id"]}).json()
    path = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + str(uuid4())
    assert (
        owner.post(
            path, params={"revision": 1, "name": "x.bin", "size": 2 * 1024**2}, content=b""
        ).status_code
        == 507
    )
    assert (
        owner.post(path, params={"revision": 1, "name": "x.bin", "size": 4}, content=b"12345").status_code
        == 413
    )
    assert (
        owner.post(path, params={"revision": 1, "name": "x.bin", "size": 5}, content=b"1234").status_code
        == 400
    )
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM inbox_draft_attachments").fetchone()["n"] == 0


def test_provider_size_rejection_happens_before_mail_or_data(monkeypatch):
    from contextlib import contextmanager

    calls = []

    class SMTP:
        esmtp_features = {"size": "100"}

        def mail(self, *a, **kw):
            calls.append("MAIL")
            return 250, b"ok"

    @contextmanager
    def client(*a, **kw):
        yield SMTP()

    monkeypatch.setattr(mail_transport, "mail_client", client)
    draft = dict(
        id=uuid4(),
        recipients=["to@example.test"],
        subject="Size",
        body="Body",
        _attachments=[dict(name="large.bin", size=10000, target_id="unused", object_key="unused")],
    )
    with pytest.raises(mail_transport.DeliveryRefused):
        mail_transport.send({}, dict(username="u", password="synthetic"), draft, "owner@example.test")
    assert calls == []


def incoming(owner, cfg, monkeypatch, payload=b"%PDF-1.4\nSynthetic"):
    def fetch(*args):
        if args[5] is not None:
            return dict(
                name="Offer.pdf", mime="application/pdf", size=len(payload), encoding="binary", section="2"
            )
        return dict(
            uid=23,
            validity="1",
            folder="INBOX",
            subject="Offer",
            sender="sender@example.test",
            to="owner@example.test",
            sent="",
            body="Mail",
            attachments=[dict(id=0, name="Offer.pdf", size=len(payload))],
        )

    monkeypatch.setattr(mail_transport, "inbox", fetch)

    def stream(*args):
        args[-1]()
        yield payload[:5]
        args[-1]()
        yield payload[5:]

    monkeypatch.setattr(mail_transport, "stream_attachment", stream)
    return owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/23?validity=1").json()


def test_incoming_attachment_copy_reuses_drive_private_source_and_project_link(
    inbox_target, monkeypatch, tmp_path
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection() as db:
        db.execute(
            "INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
            (inbox_target[0],),
        )
    source = incoming(owner, cfg, monkeypatch)
    path = "/api/inbox/messages/" + source["reference_id"] + "/attachments/0/copy"
    payload = dict(operation_id=str(uuid4()), target="reader")
    response = owner.post(path, json=payload)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["mode"] == "copy" and "app=reader" in row["url"]
    assert owner.post(path, json=payload).json() == row
    assert owner.get("/api/files/" + row["id"] + "/content").content == b"%PDF-1.4\nSynthetic"
    assert owner.get("/api/files/" + row["id"]).json()["inbox_source"] == source["reference_id"]
    other, _ = account()
    assert other.post(path, json=dict(payload, operation_id=str(uuid4()))).status_code == 404
    project = owner.post("/api/project-collections", json=dict(id=str(uuid4()), title="Attachments")).json()
    payload = dict(
        operation_id=str(uuid4()),
        target="project",
        project_id=project["id"],
        project_revision=project["revision"],
    )
    attached = owner.post(path, json=payload)
    assert attached.status_code == 200, attached.text
    with connection(user["id"]) as db:
        assert db.execute(
            "SELECT 1 FROM project_collection_links WHERE project_id=%s AND kind='file' AND resource_id=%s",
            (project["id"], attached.json()["id"]),
        ).fetchone()


def test_forward_source_attachment_binds_current_draft_and_source(inbox_target, monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    source = incoming(owner, cfg, monkeypatch, b"Original attachment")
    draft = owner.post(
        "/api/inbox/drafts",
        json=dict(id=str(uuid4()), account_id=cfg["id"], source_id=source["reference_id"]),
    ).json()
    path = "/api/inbox/drafts/" + draft["id"] + "/source-attachments/0"
    payload = dict(source_id=source["reference_id"], revision=1, operation_id=str(uuid4()))
    response = owner.post(path, json=payload)
    assert response.status_code == 200, response.text
    changed = response.json()
    assert changed["revision"] == 2 and changed["attachments"][0]["name"] == "Offer.pdf"
    assert owner.post(path, json=payload).json() == changed
    assert owner.post(path, json=dict(payload, source_id=str(uuid4()))).status_code == 409
    assert (
        owner.get(
            "/api/inbox/drafts/" + draft["id"] + "/attachments/" + changed["attachments"][0]["id"]
        ).content
        == b"Original attachment"
    )


def test_desktop_reader_is_limited_to_confirmed_inbox_files_and_current_drive_grant(
    inbox_target, monkeypatch, tmp_path
):
    from test_desktop_inbox import connect

    owner, user, cfg = setup(monkeypatch, tmp_path)
    with connection() as db:
        db.execute(
            "INSERT INTO storage_classes(name,target_id) VALUES('data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id",
            (inbox_target[0],),
        )
    source = incoming(owner, cfg, monkeypatch, b"Text for the Inbox Reader")
    device, client = connect(owner, user, ["inbox", "drive"])
    path = "/api/inbox/messages/" + source["reference_id"] + "/attachments/0/copy"
    copied = client.post(path, json=dict(operation_id=str(uuid4()), target="reader"))
    assert copied.status_code == 200, copied.text
    file_id = copied.json()["id"]
    link=client.get('/api/inbox/drive/'+file_id+'/link?revision=1')
    assert link.status_code==200 and link.json()['url'].endswith('/?app=reader&file='+file_id)
    foreign,_=account()
    assert foreign.get('/api/inbox/drive/'+file_id+'/link?revision=1').status_code==404
    assert client.get('/api/inbox/drive/'+file_id+'/link?revision=999').status_code==409
    assert client.get("/api/files/" + file_id).status_code == 200
    assert client.get("/api/files/" + file_id + "/content").content == b"Text for the Inbox Reader"
    assert client.get("/api/files/" + str(uuid4())).status_code == 403
    assert client.get("/api/files").status_code == 403
    other, _ = account()
    shared = owner.post(
        "/api/drive/shares/file/" + file_id,
        json=dict(email=other.get("/api/me").json()["user"]["email"], revision=1, role="reader"),
    )
    assert shared.status_code == 200, shared.text
    assert "inbox_source" not in other.get("/api/files/" + file_id).json()
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": ["inbox"]})
    assert client.get("/api/files/" + file_id + "/content").status_code == 403


def test_inline_images_are_private_cid_parts_and_cannot_reference_foreign_attachments(inbox_target,monkeypatch,tmp_path):
    import io
    from PIL import Image
    owner,user,cfg=setup(monkeypatch,tmp_path)
    original=dict(id=str(uuid4()),account_id=cfg['id'],recipients=['to@example.test'],subject='Inline image',body='Hello')
    draft=owner.post('/api/inbox/drafts',json=original).json()
    image=str(uuid4())
    image_data=io.BytesIO()
    Image.new('RGB',(1,1),'white').save(image_data,format='PNG')
    png=image_data.getvalue()
    path='/api/inbox/drafts/'+draft['id']+'/attachments/'+image
    uploaded=owner.post(path,params=dict(revision=1,name='clipboard.png',size=len(png),inline=True),content=png)
    assert uploaded.status_code==200,uploaded.text
    draft=uploaded.json()
    assert draft['attachments'][0]['content_type']=='image/png' and draft['attachments'][0]['inline']
    preview=owner.get(path+'?preview=true')
    assert preview.content==png and preview.headers['content-type']=='image/png'
    assert preview.headers['content-disposition'].startswith('inline') and preview.headers['cache-control']=='no-store'
    stranger,_=account()
    assert stranger.get(path+'?preview=true').status_code==404
    html='<p>Hello<img src="cid:'+image+'@lumen.invalid" alt="Preview"></p>'
    saved=owner.put('/api/inbox/drafts/'+draft['id'],json={**original,'revision':draft['revision'],'body_html':html})
    assert saved.status_code==200,saved.text
    draft=saved.json()
    assert '[Bild: Preview]' in draft['body']
    assert owner.delete(path+'?revision='+str(draft['revision'])).status_code==409
    wrong='<p><img src="cid:'+str(uuid4())+'@lumen.invalid" alt="Forged"></p>'
    assert owner.put('/api/inbox/drafts/'+draft['id'],json={**original,'revision':draft['revision'],'body_html':wrong}).status_code==422
    for extra in (False,True):
        with connection(user['id']) as db:
            from server.inbox_attachments import selected
            row=db.execute('SELECT * FROM mail_drafts WHERE id=%s',(draft['id'],)).fetchone()
            assets=selected(db,row)
        if extra:
            assets.append({**assets[0],'id':str(uuid4()),'inline_type':None,'name':'copy.png'})
        size,chunks=mail_outbound.prepare({**draft,'_attachments':assets},cfg['address'])
        raw=b''.join(chunks)
        parsed=BytesParser(policy=policy.default).parsebytes(raw)
        assert len(raw)==size and not parsed.defects
        embedded=[part for part in parsed.walk() if part.get('Content-ID')]
        assert len(embedded)==1 and embedded[0]['Content-ID']=='<'+image+'@lumen.invalid>'
        assert embedded[0].get_payload(decode=True)==png
        assert embedded[0].get_content_type()=='image/png' and embedded[0].get_content_disposition()=='inline'
        assert any(part.get_content_type()=='multipart/related' for part in parsed.walk())
    assert owner.post('/api/inbox/drafts/'+draft['id']+'/attachments/'+str(uuid4()),params=dict(revision=draft['revision'],name='fake.svg',size=6,inline=True),content=b'<svg/>').status_code==422
    assert owner.post('/api/inbox/drafts/'+draft['id']+'/attachments/'+str(uuid4()),params=dict(revision=draft['revision'],name='large.png',size=11*1024**2,inline=True),content=b'').status_code==413
