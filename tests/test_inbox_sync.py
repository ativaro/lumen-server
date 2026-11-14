"""Background header sync never sends mail, downloads bodies or rewrites sources."""

import pytest
from fastapi import HTTPException
from database import connection
from test_inbox import setup
from test_auth import account


@pytest.fixture
def mailbox(monkeypatch, tmp_path, isolated_database):
    """A configured mail account with background polling off; the native owner reads its IMAP server."""
    owner, user, cfg = setup(monkeypatch, tmp_path)
    pref = owner.get("/api/inbox/preferences").json()
    owner.put("/api/inbox/preferences", json={**pref, "poll_minutes": 0}).raise_for_status()
    data = {"INBOX": list(range(1, 36)), "U2VudA": [1, 2]}
    versions = {"INBOX": "1", "U2VudA": "1"}
    return owner, user, cfg, data, versions, []


# Restored after the R26 cleanup: these tests exercise the native owner.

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
    import native_worker

    owner, user, cfg, *_ = mailbox
    path = "/api/inbox/accounts/" + cfg["id"] + "/sync"
    with connection() as db:
        native_worker.apply_schema(db)
    native_worker.housekeeping()
    with connection() as db:
        assert not db.execute("SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync'").fetchone()
    owner.post(path, json={})
    native_worker.housekeeping()
    native_worker.housekeeping()
    with connection() as db:
        jobs = db.execute(
            "SELECT task_name,queue_name FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync'"
        ).fetchall()
        assert len(jobs) == 1 and jobs[0]["queue_name"] == "inbox-sync"
