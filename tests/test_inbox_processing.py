from datetime import datetime, timedelta, timezone
from uuid import uuid4

from server import inbox_processing, mail_transport
from server.db import connection
from test_inbox import setup


def test_ordered_rules_process_oldest_batch_and_stop_after_move(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(mail_transport, "inbox", lambda *a: {"messages": [], "validity": "7", "before": None})
    rules = []
    for position, action in enumerate(("important", "move", "important")):
        body = dict(
            id=str(uuid4()),
            name=action,
            account_id=cfg["id"],
            field="subject",
            value="Invoice",
            action=action,
            position=position,
            **({"destination": "QXJjaGl2ZQ"} if action == "move" else {}),
        )
        response = owner.post("/api/inbox/rules", json=body)
        assert response.status_code == 200, response.text
        rules.append(response.json())

    def arrivals(*args):
        assert args[2] == 0 and args[3] == 7
        return {
            "messages": [
                {
                    "uid": 2,
                    "validity": "7",
                    "folder": "INBOX",
                    "subject": "Invoice",
                    "sender": "sender@example.test",
                }
            ],
            "validity": "7",
            "through": 2,
            "has_more": False,
        }

    monkeypatch.setattr(mail_transport, "arrivals", arrivals)
    effects = []

    def change(target, credentials, folder, validity, uids, action, destination):
        effects.append(action)
        return {
            "folder": destination if action == "move" else folder,
            "validity": 7,
            "uids": {2: 91 if action == "move" else 2},
        }

    monkeypatch.setattr(mail_transport, "change", change)
    inbox_processing.account_tick(cfg["id"], user)
    assert effects == ["star", "move"]
    with connection(user["id"]) as db:
        rows = db.execute("SELECT baseline_uid FROM inbox_rules WHERE account_id=%s", (cfg["id"],)).fetchall()
        assert [r["baseline_uid"] for r in rows] == [2, 2, 2]


def test_scheduled_send_runs_without_browser_once_and_account_edit_requires_review(
    monkeypatch, tmp_path, isolated_database
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *a: sent.append(a))

    def schedule():
        body = dict(
            id=str(uuid4()),
            account_id=cfg["id"],
            recipients=["to@example.test"],
            subject="Future",
            body="Exact",
        )
        assert owner.post("/api/inbox/drafts", json=body).status_code == 200
        response = owner.post(
            "/api/inbox/drafts/" + body["id"] + "/approve",
            json={"revision": 1, "send_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()},
        )
        assert response.status_code == 200, response.text
        with connection() as db:
            db.execute(
                "UPDATE mail_drafts SET scheduled_at=now()-interval '1 minute' WHERE id=%s", (body["id"],)
            )
        return body["id"]

    first = schedule()
    inbox_processing.process()
    inbox_processing.process()
    assert len(sent) == 1 and str(sent[0][2]["id"]) == first
    second = schedule()
    with connection() as db:
        db.execute("UPDATE mail_accounts SET revision=revision+1 WHERE id=%s", (cfg["id"],))
    inbox_processing.process()
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (second,)).fetchone()
        assert row["state"] == "pending" and row["approved_revision"] is None
    assert len(sent) == 1


def test_inbox_job_is_enqueued_transactionally_once(isolated_database):
    import os
    import procrastinate
    from server.inbox_processing import enqueue
    from test_auth import account

    app = procrastinate.App(
        connector=procrastinate.SyncPsycopgConnector(conninfo=os.environ["LUMEN_DATABASE_URL"])
    )
    with app.open():
        app.schema_manager.apply_schema()
        owner, user = account()
        prefs = owner.get("/api/inbox/preferences").json()
        assert owner.put("/api/inbox/preferences", json={**prefs, "notify_followup": True}).status_code == 200
        with connection() as db:
            enqueue(db, app)
            enqueue(db, app)
        with connection() as db:
            rows = db.execute(
                "SELECT task_name,queue_name FROM procrastinate_jobs WHERE task_name='lumen.inbox.process'"
            ).fetchall()
            assert len(rows) == 1 and rows[0]["queue_name"] == "inbox"


def test_queued_mail_requires_original_device_grant_and_never_sends_after_revoke(
    monkeypatch, tmp_path, isolated_database
):
    from test_desktop_inbox import connect

    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    draft = client.post(
        "/api/inbox/drafts",
        json={
            "id": str(uuid4()),
            "account_id": cfg["id"],
            "recipients": ["to@example.test"],
            "subject": "Revoked",
            "body": "Exact",
        },
    ).json()
    assert (
        client.post("/api/inbox/drafts/" + draft["id"] + "/approve", json={"revision": 1}).json()["state"]
        == "queued"
    )
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *a: sent.append(a))
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    # Exercise dispatch after the eight-second undo window, without sleeping.
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s",(draft['id'],))
    inbox_processing.process()
    assert not sent
    with connection(user["id"]) as db:
        row = db.execute("SELECT state,detail FROM mail_drafts WHERE id=%s", (draft["id"],)).fetchone()
        assert row["state"] == "pending" and "Gerätefreigabe" in row["detail"]
