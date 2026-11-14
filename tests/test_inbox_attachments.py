from test_inbox_tasks import inbox_target as inbox_target
from uuid import uuid4
import pytest
from server import mail_transport  # MANUAL
import object_store as storage
from database import connection
from test_inbox import setup
import native_worker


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
    native_worker.collect_deleted()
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
