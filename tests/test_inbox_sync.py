"""Background header sync never sends mail, downloads bodies or rewrites sources."""

import pytest
from fastapi import HTTPException
from server import mail_transport
from server.db import connection
from test_inbox import setup
from test_auth import account


@pytest.fixture
def mailbox(monkeypatch, tmp_path, isolated_database):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    pref = owner.get("/api/inbox/preferences").json()
    owner.put("/api/inbox/preferences", json={**pref, "poll_minutes": 0}).raise_for_status()
    data = {"INBOX": list(range(1, 36)), "U2VudA": [1, 2]}
    versions = {"INBOX": "1", "U2VudA": "1"}
    calls = []

    def remote(*args, **kwargs):
        folder = kwargs.get("folder", "INBOX")
        before = kwargs.get("before")
        calls.append((folder, before, kwargs))
        assert kwargs.get("uid") is None
        if kwargs.get("listing"):
            return {"folders": [{"id": k, "name": k} for k in data], "truncated": False}
        if kwargs.get("validity") is not None and str(kwargs["validity"]) != versions[folder]:
            raise HTTPException(409, "Mailbox reset")
        selected = sorted([i for i in data[folder] if before is None or i < before], reverse=True)[:30]
        result = {
            "messages": [
                dict(
                    uid=i,
                    validity=versions[folder],
                    folder=folder,
                    subject="Offer " + str(i),
                    sender="sender@example.test",
                    to=cfg["address"],
                    sent="2026-10-29T09:00:00Z",
                    message_id=f"<{folder}-{i}@example.test>",
                )
                for i in selected
            ],
            "validity": versions[folder],
            "before": min(selected) if len(selected) == 30 else None,
        }
        if kwargs.get("inventory"):
            result["inventory_uids"] = [str(i) for i in data[folder]]
        return result

    monkeypatch.setattr(mail_transport, "inbox", remote)
    return owner, user, cfg, data, versions, calls


def test_sync_rls_cannot_claim_another_users_account(mailbox):
    from psycopg.errors import InsufficientPrivilege

    owner, user, cfg, *_ = mailbox
    foreign, person = account()
    with pytest.raises(InsufficientPrivilege):
        with connection(person["id"]) as db:
            db.execute(
                "INSERT INTO inbox_sync_state(account_id,user_id) VALUES(%s,%s)", (cfg["id"], person["id"])
            )
    owner.post("/api/inbox/accounts/" + cfg["id"] + "/sync",json={}).raise_for_status()
    with pytest.raises(InsufficientPrivilege):
        with connection(person["id"]) as db:
            db.execute("INSERT INTO inbox_sync_folders(account_id,user_id,folder) VALUES(%s,%s,'INBOX')",(cfg["id"],person["id"]))


def test_background_sync_is_enqueued_once_in_a_separate_mail_queue(mailbox):
    import os
    import procrastinate
    from server.inbox_sync import enqueue

    owner, user, cfg, *_ = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    app = procrastinate.App(
        connector=procrastinate.SyncPsycopgConnector(conninfo=os.environ["LUMEN_DATABASE_URL"])
    )
    with app.open():
        app.schema_manager.apply_schema()
        with connection() as db:
            enqueue(db, app)
        with connection() as db:
            assert not db.execute(
                "SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync'"
            ).fetchone()
        owner.post(path, json={})
        with connection() as db:
            enqueue(db, app)
            enqueue(db, app)
            jobs = db.execute(
                "SELECT task_name,queue_name FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync'"
            ).fetchall()
            assert len(jobs) == 1 and jobs[0]["queue_name"] == "inbox-sync"
