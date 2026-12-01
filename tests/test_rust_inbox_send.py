"""Native approval binds the reviewed revision, account and device before delivery."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb
from database import connection
from test_auth import account
from test_desktop_inbox import connect
from test_desktop_seat import DECISION, seat
from test_inbox import setup
from test_inbox_tasks import inbox_target as inbox_target
from test_rust_api import auth, rust_server as rust_server


def prepared(request, monkeypatch, tmp_path, **changes):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    body = {
        "id": str(uuid4()),
        "account_id": cfg["id"],
        "recipients": ["to@example.test"],
        "subject": "Reviewed",
        "body": "Private body",
        **changes,
    }
    owner.post("/api/inbox/drafts", json=body).raise_for_status()
    return owner, user, cfg, body, request.getfixturevalue("rust_server")


def test_native_approval_is_revision_bound_and_cancellable(request, monkeypatch, tmp_path):
    owner, user, cfg, body, native = prepared(request, monkeypatch, tmp_path)
    device, desktop = connect(owner, user, ["inbox"])
    seat(device["id"])
    path = "/api/inbox/drafts/" + body["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: native.post(path + "/approve", headers=auth(desktop), json={"revision": 1}),
                range(2),
            )
        )
    assert sorted(r.status_code for r in results) == [200, 409]
    value = next(r.json() for r in results if r.status_code == 200)
    assert value["state"] == "queued" and value["revision"] == 2
    due = datetime.fromisoformat(value["scheduled_at"])
    assert 0 < (due - datetime.now(timezone.utc)).total_seconds() <= 8
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (body["id"],)).fetchone()
        assert row["approved_revision"] == 2 and str(row["approved_device"]) == device["id"]
        assert row["account_revision"] == 1 and row["approved_device_revision"] is not None
    cancel = native.post(path + "/cancel", headers=auth(desktop), json={"revision": 2})
    assert cancel.status_code == 200 and cancel.json()["state"] == "pending"
    when = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    again = native.post(path + "/approve", headers=auth(desktop), json={"revision": 3, "send_at": when})
    assert again.status_code == 200 and again.json()["state"] == "scheduled"


def test_a_desktop_session_releases_a_draft_only_with_the_persons_key(request, monkeypatch, tmp_path):
    """Review 01.12.2026, M1: sending is hers to release. The Inbox window's session is issued with the device token
    alone as well, which every program on the computer holds; only one issued with her own key may say yes."""
    owner, user, cfg, body, native = prepared(request, monkeypatch, tmp_path)
    device, desktop = connect(owner, user, ["inbox"])
    path = "/api/inbox/drafts/" + body["id"]
    denied = native.post(path + "/approve", headers=auth(desktop), json={"revision": 1})
    assert denied.status_code == 403 and DECISION in denied.json()["detail"], denied.text
    assert "Verbindung wiederherstellen" in denied.json()["detail"]
    with connection(user["id"]) as db:
        row = db.execute("SELECT state,approved_revision FROM mail_drafts WHERE id=%s", (body["id"],)).fetchone()
    assert row["state"] == "pending" and row["approved_revision"] is None
    # The window still reads and edits the draft, and her browser needs no key.
    assert native.get(path, headers=auth(desktop)).status_code == 200
    seat(device["id"])
    released = native.post(path + "/approve", headers=auth(desktop), json={"revision": 1})
    assert released.status_code == 200 and released.json()["state"] == "queued", released.text
    # Taking it back is no yes: it works either way.
    assert native.post(path + "/cancel", headers=auth(desktop), json={"revision": 2}).status_code == 200


def test_native_approval_rejects_expiry_invalid_fields_and_missing_attachments(
    request, monkeypatch, tmp_path
):
    owner, user, cfg, body, native = prepared(request, monkeypatch, tmp_path)
    path = "/api/inbox/drafts/" + body["id"] + "/approve"
    assert (
        native.post(path, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json={"revision": 1}).status_code
        == 403
    )
    foreign, _ = account()
    assert native.post(path, headers=auth(foreign), json={"revision": 1}).status_code == 404
    for when in [
        "2026-01-01T09:00:00",
        "2026-01-01T09:00:00Z",
        (datetime.now(timezone.utc) + timedelta(days=367)).isoformat(),
    ]:
        assert (
            native.post(path, headers=auth(owner), json={"revision": 1, "send_at": when}).status_code == 422
        )
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET details=details||%s WHERE id=%s",
            (Jsonb({"recipients_valid": False}), body["id"]),
        )
    assert native.post(path, headers=auth(owner), json={"revision": 1}).status_code == 422
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET details=details||%s WHERE id=%s",
            (
                Jsonb(
                    {
                        "recipients_valid": True,
                        "attachments": [{"id": str(uuid4()), "name": "Missing", "size": 1}],
                    }
                ),
                body["id"],
            ),
        )
    assert native.post(path, headers=auth(owner), json={"revision": 1}).status_code == 409
    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET expires=now()-interval '1 second' WHERE id=%s", (body["id"],))
    assert native.post(path, headers=auth(owner), json={"revision": 1}).status_code == 409


def test_native_approval_rechecks_calendar_event(inbox_target, request, monkeypatch, tmp_path):
    from test_calendar_invitations import calendar
    from test_calendar_sharing import event_body

    owner, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(owner)
    event = event_body(attendees=["lea@example.test"])
    saved = owner.post(path + "/events", json=event).json()
    payload = {
        "id": str(uuid4()),
        "account_id": cfg["id"],
        "revision": saved["revision"],
        "method": "REQUEST",
    }
    draft = owner.post(path + "/events/" + event["id"] + "/invitation", json=payload)
    draft.raise_for_status()
    value = draft.json()
    native = request.getfixturevalue("rust_server")
    approval = "/api/inbox/drafts/" + value["id"] + "/approve"
    approved = native.post(approval, headers=auth(owner), json={"revision": value["revision"]})
    assert approved.status_code == 200, approved.text
    cancelled = native.post(
        "/api/inbox/drafts/" + value["id"] + "/cancel",
        headers=auth(owner),
        json={"revision": approved.json()["revision"]},
    )
    cancelled.raise_for_status()
    owner.put(
        path + "/events/" + event["id"], json={**event, "revision": saved["revision"], "title": "Changed"}
    ).raise_for_status()
    assert (
        native.post(
            approval, headers=auth(owner), json={"revision": cancelled.json()["revision"]}
        ).status_code
        == 409
    )
