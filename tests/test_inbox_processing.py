from uuid import uuid4

from server import inbox_processing
from server.db import connection
from test_inbox import setup
from test_rust_api import rust_server as rust_server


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
    monkeypatch, tmp_path, isolated_database, rust_server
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
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    # Exercise dispatch after the eight-second undo window, without sleeping.
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (draft["id"],)
        )
    inbox_processing.process()
    with connection(user["id"]) as db:
        row = db.execute("SELECT state,detail FROM mail_drafts WHERE id=%s", (draft["id"],)).fetchone()
        assert row["state"] == "pending" and "Gerätefreigabe" in row["detail"]
