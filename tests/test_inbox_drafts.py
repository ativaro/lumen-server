from datetime import datetime, timedelta, timezone
from uuid import uuid4

from test_auth import account
from test_inbox import setup


def test_edit_review_cas_cc_bcc_before_queueing(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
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
    assert owner.post(path + "/approve", json={"revision": 1}).status_code == 409
    foreign, _ = account()
    assert foreign.put(path, json={**body, "revision": 2}).status_code == 404
    assert owner.post(path + "/approve", json={"revision": 2}).json()["state"] == "queued"
    reviewed = owner.get(path).json()
    assert reviewed["cc"] == ["b@example.test"] and reviewed["bcc"] == ["c@example.test"]
    assert reviewed["subject"] == "Reviewed"
    assert owner.post(path + "/approve", json={"revision": 2}).status_code == 409
    assert owner.put(path, json={**body, "revision": 2}).status_code == 409


def test_schedule_cancel_invalidates_approval_and_empty_draft_cannot_send(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = dict(id=str(uuid4()), account_id=cfg["id"], recipients=[], subject="", body="")
    draft = owner.post("/api/inbox/drafts", json=body)
    assert draft.status_code == 200, draft.text
    path = "/api/inbox/drafts/" + body["id"]
    assert owner.post(path + "/approve", json={"revision": 1}).status_code == 422
    body.update(recipients=["a@example.test"], subject="Scheduled", body="Message")
    assert owner.put(path, json={**body, "revision": 1}).status_code == 200
    at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    response = owner.post(path + "/approve", json={"revision": 2, "send_at": at})
    assert response.status_code == 200 and response.json()["state"] == "scheduled"
    assert owner.put(path, json={**body, "revision": 3}).status_code == 409
    cancelled = owner.post(path + "/cancel", json={"revision": 3})
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "pending"
    assert cancelled.json()["revision"] == 4
    assert owner.post(path + "/approve", json={"revision": 2}).status_code == 409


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
