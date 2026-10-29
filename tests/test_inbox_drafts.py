from datetime import datetime, timedelta, timezone
from uuid import uuid4

from server import mail_transport
from test_auth import account
from test_inbox import setup


def test_edit_review_cas_cc_bcc_and_once_only_send(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *args: sent.append(args))
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["a@example.test"],
        cc=["b@example.test"],
        bcc=["c@example.test"],
        subject="First",
        body="Exact content",
    )
    draft = owner.post("/api/inbox/drafts", json=body)
    assert draft.status_code == 200, draft.text
    path = "/api/inbox/drafts/" + body["id"]
    edited = owner.put(path, json={**body, "revision": 1, "subject": "Reviewed"})
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] == 2
    assert owner.post(path + "/approve", json={"revision": 1}).status_code == 409 and not sent
    foreign, _ = account()
    assert foreign.put(path, json={**body, "revision": 2}).status_code == 404
    assert owner.post(path + "/approve", json={"revision": 2}).json()["state"] == "queued"
    from server.inbox_processing import process
    from server.db import connection

    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (body['id'],))

    process()
    assert sent[0][2]["cc"] == ["b@example.test"] and sent[0][2]["bcc"] == ["c@example.test"]
    assert sent[0][2]["subject"] == "Reviewed" and len(sent) == 1
    assert owner.post(path + "/approve", json={"revision": 2}).status_code == 409
    assert owner.put(path, json={**body, "revision": 2}).status_code == 409


def test_schedule_cancel_invalidates_approval_and_empty_draft_cannot_send(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *args: sent.append(args))
    body = dict(id=str(uuid4()), account_id=cfg["id"], recipients=[], subject="", body="")
    draft = owner.post("/api/inbox/drafts", json=body)
    assert draft.status_code == 200, draft.text
    path = "/api/inbox/drafts/" + body["id"]
    assert owner.post(path + "/approve", json={"revision": 1}).status_code == 422
    body.update(recipients=["a@example.test"], subject="Scheduled", body="Message")
    assert owner.put(path, json={**body, "revision": 1}).status_code == 200
    at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    response = owner.post(path + "/approve", json={"revision": 2, "send_at": at})
    assert response.status_code == 200 and response.json()["state"] == "scheduled" and not sent
    assert owner.put(path, json={**body, "revision": 3}).status_code == 409
    cancelled = owner.post(path + "/cancel", json={"revision": 3})
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "pending"
    assert cancelled.json()["revision"] == 4 and not sent
    assert owner.post(path + "/approve", json={"revision": 2}).status_code == 409


def test_reply_all_excludes_self_and_forward_has_no_recipient(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)

    def mailbox(*args):
        return {
            "uid": 3,
            "validity": "7",
            "folder": "INBOX",
            "subject": "Source",
            "sender": "Sender <sender@example.test>",
            "reply_to": "reply@example.test",
            "to": cfg["address"] + ", team@example.test",
            "cc": "copy@example.test",
            "message_id": "<source@example.test>",
            "body": "Original",
        }

    monkeypatch.setattr(mail_transport, "inbox", mailbox)
    message = owner.get("/api/inbox/accounts/" + cfg["id"] + "/messages/3?validity=7").json()
    path = "/api/inbox/messages/" + message["reference_id"] + "/compose?mode="
    reply = owner.get(path + "reply_all")
    assert reply.status_code == 200, reply.text
    assert reply.json()["recipients"] == ["reply@example.test"]
    assert set(reply.json()["cc"]) == {"team@example.test", "copy@example.test"}
    assert cfg["address"] not in str(reply.json()["recipients"] + reply.json()["cc"])
    assert owner.get(path + "forward").json()["recipients"] == []


def test_draft_list_is_metadata_only_and_details_remain_private(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["to@example.test"],
        subject="Large text",
        body="Exact private body",
    )
    created = owner.post("/api/inbox/drafts", json=body).json()
    rows = owner.get("/api/inbox/drafts").json()
    assert "body" not in next(row for row in rows if row["id"] == created["id"])
    assert owner.get("/api/inbox/drafts/" + created["id"]).json()["body"] == body["body"]
    foreign, _ = account()
    assert foreign.get("/api/inbox/drafts/" + created["id"]).status_code == 404
    assert owner.get("/api/inbox/drafts?before=" + created["id"]).status_code == 200
